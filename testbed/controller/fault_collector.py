"""os-ken app: L2 forwarding plus the controller-side evidence stream.

Forwarding: a table-miss flow sends everything to OVS's NORMAL pipeline, so
OVS does MAC learning, VLAN tags/trunks and RSTP itself. The controller stays
out of the data path, which keeps the lab stable while faults are injected.

Evidence (one JSON object per line, file from $FAULTLAB_CTRL_LOG):
  switch_up / switch_down    OpenFlow connection events
  port_status                PortStatus messages (link down/up, admin down)
  port_stats                 per-port counters every POLL seconds
  flow_stats                 every non-default flow with its counters
  lldp                       links seen via LLDP between OVS bridges, every POLL s
  packet_in                  count of non-LLDP packet-ins per switch per POLL s
"""
import json
import os
import threading
import time

from os_ken.base import app_manager
from os_ken.controller import ofp_event
from os_ken.controller.handler import (CONFIG_DISPATCHER, DEAD_DISPATCHER,
                                       MAIN_DISPATCHER, set_ev_cls)
from os_ken.lib import hub
from os_ken.lib.packet import ethernet, lldp, packet
from os_ken.ofproto import ofproto_v1_3

POLL = float(os.environ.get("FAULTLAB_POLL", "5"))
LOG_PATH = os.environ.get("FAULTLAB_CTRL_LOG", "/var/tmp/faultlab/controller.jsonl")
LLDP_MAC = "01:80:c2:00:00:0e"


class FaultCollector(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        self._out = open(LOG_PATH, "a", buffering=1)
        self._lock = threading.Lock()
        self.dps = {}          # dpid -> datapath
        self.ports = {}        # dpid -> {port_no: name}
        self.lldp_seen = {}    # (src_dpid, src_port, dst_dpid, dst_port) -> last time
        self.pktin = {}        # dpid -> count since last poll
        self.poller = hub.spawn(self._poll_loop)

    # ---- output --------------------------------------------------------------
    def emit(self, kind, **data):
        rec = {"t": round(time.time(), 3), "src": "controller", "kind": kind, **data}
        with self._lock:
            self._out.write(json.dumps(rec, separators=(",", ":")) + "\n")

    # ---- switch lifecycle -------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features(self, ev):
        dp = ev.msg.datapath
        ofp, parser = dp.ofproto, dp.ofproto_parser
        dp.send_msg(parser.OFPFlowMod(
            datapath=dp, priority=0, match=parser.OFPMatch(),
            instructions=[parser.OFPInstructionActions(
                ofp.OFPIT_APPLY_ACTIONS, [parser.OFPActionOutput(ofp.OFPP_NORMAL)])]))
        dp.send_msg(parser.OFPFlowMod(
            datapath=dp, priority=65000, match=parser.OFPMatch(eth_type=0x88cc),
            instructions=[parser.OFPInstructionActions(
                ofp.OFPIT_APPLY_ACTIONS,
                [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)])]))
        self.dps[dp.id] = dp
        dp.send_msg(parser.OFPPortDescStatsRequest(dp, 0))
        self.emit("switch_up", dpid=dp.id)

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def state_change(self, ev):
        dp = ev.datapath
        if ev.state == DEAD_DISPATCHER and dp.id in self.dps:
            del self.dps[dp.id]
            self.emit("switch_down", dpid=dp.id)

    @set_ev_cls(ofp_event.EventOFPPortDescStatsReply, MAIN_DISPATCHER)
    def port_desc(self, ev):
        dp = ev.msg.datapath
        self.ports[dp.id] = {p.port_no: p.name.decode() if isinstance(p.name, bytes)
                             else p.name for p in ev.msg.body
                             if p.port_no < dp.ofproto.OFPP_MAX}

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def port_status(self, ev):
        msg, dp = ev.msg, ev.msg.datapath
        ofp, p = dp.ofproto, ev.msg.desc
        reason = {ofp.OFPPR_ADD: "add", ofp.OFPPR_DELETE: "delete",
                  ofp.OFPPR_MODIFY: "modify"}.get(msg.reason, str(msg.reason))
        name = p.name.decode() if isinstance(p.name, bytes) else p.name
        self.ports.setdefault(dp.id, {})[p.port_no] = name
        self.emit("port_status", dpid=dp.id, port=p.port_no, name=name, reason=reason,
                  link_down=bool(p.state & ofp.OFPPS_LINK_DOWN),
                  blocked=bool(p.state & ofp.OFPPS_BLOCKED),
                  admin_down=bool(p.config & ofp.OFPPC_PORT_DOWN))

    # ---- polling -----------------------------------------------------------------
    def _poll_loop(self):
        while True:
            for dp in list(self.dps.values()):
                try:
                    parser, ofp = dp.ofproto_parser, dp.ofproto
                    dp.send_msg(parser.OFPPortStatsRequest(dp, 0, ofp.OFPP_ANY))
                    dp.send_msg(parser.OFPFlowStatsRequest(dp))
                    self._send_lldp(dp)
                except Exception as e:  # a switch that just went away
                    self.emit("error", dpid=dp.id, error=str(e))
            now = time.time()
            links = [{"src": [a, b], "dst": [c, d], "age": round(now - t, 1)}
                     for (a, b, c, d), t in self.lldp_seen.items() if now - t < 3 * POLL]
            self.emit("lldp", links=links)
            if self.pktin:
                self.emit("packet_in", counts={str(k): v for k, v in self.pktin.items()})
                self.pktin = {}
            hub.sleep(POLL)

    def _send_lldp(self, dp):
        parser, ofp = dp.ofproto_parser, dp.ofproto
        for port_no in self.ports.get(dp.id, {}):
            pkt = packet.Packet()
            pkt.add_protocol(ethernet.ethernet(dst=LLDP_MAC, src="02:00:00:00:00:01",
                                               ethertype=0x88cc))
            pkt.add_protocol(lldp.lldp([
                lldp.ChassisID(subtype=lldp.ChassisID.SUB_LOCALLY_ASSIGNED,
                               chassis_id=f"dpid:{dp.id:016x}".encode()),
                lldp.PortID(subtype=lldp.PortID.SUB_PORT_COMPONENT,
                            port_id=str(port_no).encode()),
                lldp.TTL(ttl=int(3 * POLL)), lldp.End()]))
            pkt.serialize()
            dp.send_msg(parser.OFPPacketOut(
                datapath=dp, buffer_id=ofp.OFP_NO_BUFFER, in_port=ofp.OFPP_CONTROLLER,
                actions=[parser.OFPActionOutput(port_no)], data=pkt.data))

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def packet_in(self, ev):
        msg, dp = ev.msg, ev.msg.datapath
        pkt = packet.Packet(msg.data)
        l = pkt.get_protocol(lldp.lldp)
        if l is None:
            self.pktin[dp.id] = self.pktin.get(dp.id, 0) + 1
            return
        try:
            chassis = l.tlvs[0].chassis_id.decode()
            src_dpid = int(chassis.split(":", 1)[1], 16)
            src_port = int(l.tlvs[1].port_id.decode())
        except (ValueError, IndexError, AttributeError):
            return
        self.lldp_seen[(src_dpid, src_port, dp.id, msg.match["in_port"])] = time.time()

    @set_ev_cls(ofp_event.EventOFPPortStatsReply, MAIN_DISPATCHER)
    def port_stats(self, ev):
        dp = ev.msg.datapath
        names = self.ports.get(dp.id, {})
        self.emit("port_stats", dpid=dp.id, ports=[
            {"port": s.port_no, "name": names.get(s.port_no),
             "rx_pkts": s.rx_packets, "tx_pkts": s.tx_packets,
             "rx_bytes": s.rx_bytes, "tx_bytes": s.tx_bytes,
             "rx_drop": s.rx_dropped, "tx_drop": s.tx_dropped,
             "rx_err": s.rx_errors, "tx_err": s.tx_errors}
            for s in ev.msg.body if s.port_no < dp.ofproto.OFPP_MAX])

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def flow_stats(self, ev):
        dp = ev.msg.datapath
        self.emit("flow_stats", dpid=dp.id, flows=[
            {"priority": f.priority, "cookie": f.cookie, "table": f.table_id,
             "match": dict(f.match.items()), "packets": f.packet_count,
             "bytes": f.byte_count}
            for f in ev.msg.body])
