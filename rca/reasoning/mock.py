"""A stand-in for the model (--llm mock), to test an installation without a GPU.

It names the fault that goes with the first signal it knows among the strong evidence
records. Its first answer always cites an invented record, so the grounding checker has
something to send back. Its scores mean nothing.
"""
import json
import time

from ..incident import root_layer

FAULT_OF = {  # in order of priority
    "flow_added": "bad_flow_rule", "mtu": "mtu_mismatch", "log_ospf_mtu_mismatch": "mtu_mismatch",
    "log_ospf_hello_mismatch": "ospf_timer_mismatch", "log_ospf_dead_mismatch": "ospf_timer_mismatch",
    "log_ospf_area_mismatch": "ospf_area_mismatch", "route_connected_changed": "ip_subnet_mismatch",
    "log_bgp_bad_open": "bgp_session_failure", "link_flaps": "link_flap", "link_admin_down": "link_down",
    "of_port_event": "link_down", "lldp_unidirectional": "unidirectional_link", "path_loop": "routing_loop",
    "route_blackhole": "static_route_blackhole", "route_static_added": "static_route_blackhole",
    "arp_static_entry": "wrong_arp_entry", "mac_vlan_changed": "vlan_mismatch", "arp_mac_changed": "duplicate_ip",
    "sw_port_rx_collapse": "l2_loop", "mac_move": "l2_loop", "if_errors": "degraded_link",
    "if_rx_stopped": "unidirectional_link", "path_stops_at": "acl_drop", "probe_loss": "acl_drop",
}
NORMAL = {"chain": [], "fault": "normal", "layer": "-", "locations": [], "fix": [], "checks": []}


class MockChat:
    model = "mock"

    def chat(self, messages, schema, seed=0):
        started = time.time()
        answer = self._answer(messages[1]["content"], first=len(messages) == 2)
        content = json.dumps(answer)
        return {"content": content, "prompt_tokens": sum(len(m["content"]) for m in messages) // 4,
                "completion_tokens": len(content) // 4, "latency_s": round(time.time() - started, 4)}

    @staticmethod
    def _answer(prompt, first):
        records = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"id":"E')]
        strong = [r for r in records if r.get("severity", 0) >= 0.6]
        signal = next((s for s in FAULT_OF if any(r["signal"] == s for r in strong)), None)
        if signal is None:
            return NORMAL
        cause = [r for r in strong if r["signal"] == signal]
        effects = [r for r in strong if r["signal"] != signal]
        chain = [{"step": f"{signal} on {cause[0]['device']} {cause[0].get('iface', '')}".strip(),
                  "evidence": [r["id"] for r in cause[:3]]}]
        if effects:
            chain.append({"step": f"consequence: {effects[0]['signal']} on {effects[0]['device']}",
                          "evidence": [effects[0]["id"]]})
        if first:
            chain.append({"step": "the fault also affects h99 via 10.99.99.99", "evidence": ["E999"]})
        return {"chain": chain, "fault": FAULT_OF[signal], "layer": root_layer(FAULT_OF[signal]),
                "locations": [{"device": r["device"], "iface": r.get("iface", "")} for r in cause[:3]],
                "fix": [f"revert the change on {cause[0]['device']}"], "checks": ["ping mesh 0% loss"]}
