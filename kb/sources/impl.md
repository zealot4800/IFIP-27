# Implementation documentation partition
#
# FRR, Open vSwitch, OpenFlow controller, iproute2, iptables and tc behaviour,
# written in our own words from the projects' documentation and observed
# behaviour. One entry per command or feature. Same header format as spec.md.

@@ id: impl.frr.ospf-neighbor
title: FRR "show ip ospf neighbor" and neighbour states in FRR
layer: L3
protocol: ospf
states: Init, 2-Way, ExStart, Exchange, Full
signals: ospf_neighbor_state
source: FRR ospfd documentation (paraphrased)

FRR lists each OSPF neighbour with its Router ID, priority, state (for example
Full/- on point-to-point links or Full/DR on broadcast links), the remaining
dead time, the neighbour's address and the local interface. The JSON form of
the command is what the collector reads. A neighbour that disappears from the
list was removed (dead timer expired, interface down, or the neighbour was
never accepted). A neighbour shown in Init, ExStart or Exchange for more than a
few hello intervals is stuck. Neighbour state is reported from each router's
own point of view, so one broken link normally produces two records, one per
end.

@@ id: impl.frr.ospf-logs
title: FRR ospfd log messages for rejected packets
layer: L3
protocol: ospf
signals: log_ospf_hello_mismatch, log_ospf_dead_mismatch, log_ospf_netmask_mismatch, log_ospf_area_mismatch, log_ospf_no_interface, log_ospf_mtu_mismatch, log_ospf_adjchg
causes: ospf_timer_mismatch, ospf_area_mismatch, ip_subnet_mismatch, mtu_mismatch
source: FRR ospfd behaviour (paraphrased, not quoted)

ospfd logs a warning each time it discards a packet for a configuration
mismatch. For Hello interval, dead interval and network mask mismatches the
message names the neighbour and gives two numbers, the value ospfd expected
(its own interface setting) and the value it received; the compiled evidence
keeps them as detail.expected and detail.received. For an area mismatch it
names the interface and the area ID found in the packet. For a packet whose
source is not in any OSPF subnet on the receiving link it says that no OSPF
interface matches. For an MTU problem during database exchange it says the
neighbour's MTU is larger than the local interface MTU and prints both
numbers; only the end with the smaller MTU prints this. Adjacency changes
(when log-adjacency-changes is on) are logged as "AdjChg" lines with the old
and new state. Mismatch messages are the most specific evidence available:
they name the parameter and usually allow the faulty end to be identified by
comparing both values with the network's standard setting.

@@ id: impl.frr.ospf-config
title: FRR interface OSPF settings: timers, area, cost
layer: L3
protocol: ospf
signals: log_ospf_hello_mismatch, log_ospf_dead_mismatch, log_ospf_area_mismatch
causes: ospf_timer_mismatch, ospf_area_mismatch
source: FRR ospfd documentation (paraphrased)

In FRR the hello and dead intervals are set per interface with "ip ospf
hello-interval N" and "ip ospf dead-interval N", the area per interface with
"ip ospf area A" (or with network statements under "router ospf"), and the
cost with "ip ospf cost N". To fix a timer mismatch, set the odd interface back
to the network's standard values; to fix an area mismatch, put the interface
back in the link's area. "clear ip ospf interface IFNAME" restarts the
interface's OSPF processing so the adjacency re-forms immediately. Verify with
"show ip ospf neighbor" that the neighbour returns to Full.

@@ id: impl.frr.static
title: FRR static routes, blackhole routes and administrative distance
layer: L3
protocol: ip
signals: route_static_added, route_blackhole, route_nexthop_changed, path_stops_at, path_loop
causes: static_route_blackhole, routing_loop
source: FRR staticd and zebra documentation (paraphrased)

"ip route PREFIX NEXTHOP" adds a static route, "ip route PREFIX blackhole"
(or "null0"/"reject") adds a discard route, and the "no" form removes either.
Static routes have administrative distance 1 by default, so zebra selects
them over OSPF (110) for the same prefix, and the routing table shows the
prefix with protocol "static" (marked as blackhole when it discards). A new
static route that replaces an OSPF route on one router is a configuration
change on that router, not a protocol failure. Two routers holding static
routes for the same prefix that point at each other form a forwarding loop.

@@ id: impl.frr.zebra-connected
title: Connected routes in FRR follow interface addresses
layer: L3
protocol: ip
signals: route_connected_changed, log_ospf_no_interface, log_ospf_netmask_mismatch
causes: ip_subnet_mismatch
source: FRR zebra documentation (paraphrased)

zebra installs a connected route for each address configured on an up
interface. Changing an interface address therefore withdraws the old
connected prefix and adds a new one on that router. A connected prefix that
appears during an incident and was not there in the reference window means
someone re-addressed that interface; if the new prefix does not match the
far end's subnet, OSPF on that link fails. The fix is to restore the original
address and mask with "ip addr" (or the interface's "ip address" in FRR).

@@ id: impl.frr.bgp
title: FRR BGP session states, summary and logs
layer: L3
protocol: bgp
states: Idle, Connect, Active, OpenSent, Established
signals: bgp_peer_state, bgp_peer_config, log_bgp_adjchange, log_bgp_notification, log_bgp_bad_open, bgp_prefixes_rcvd
causes: bgp_session_failure, acl_drop
source: FRR bgpd documentation (paraphrased)

"show bgp summary" lists each neighbour with its remote AS, uptime and either
the number of received prefixes (session Established) or the session state
(Idle, Connect, Active, OpenSent). bgpd logs session up/down changes
("ADJCHANGE") when log-neighbor-changes is on, and logs every NOTIFICATION
sent or received with its code and subcode. A "bad OPEN" log names the remote
AS received and the one expected. The peer is configured under "router bgp
ASN" with "neighbor ADDR remote-as ASN"; a wrong remote-as or a wrong neighbour
address are the usual configuration faults. A session stuck in Active with no
NOTIFICATION at all means TCP never completed: check the neighbour address and
any filter on TCP port 179.

@@ id: impl.iproute2.link
title: iproute2 link state: admin down, carrier and flapping
layer: L2
protocol: eth
signals: link_admin_down, link_carrier_down, link_flaps, of_port_event
causes: link_down, link_flap
source: iproute2 ip-link documentation (paraphrased)

"ip link set dev IF down" administratively disables an interface: the UP flag
is cleared on that end. The far end of a veth pair or cable then loses carrier
and shows NO-CARRIER / LOWER_UP cleared, but keeps its UP flag. So the end
with the admin flag cleared is where the action was taken, and the end with
only carrier lost is its neighbour. A link that is brought down and up
repeatedly shows a series of state transitions on both ends and on any OVS
port facing it. "ip link set dev IF up" restores it; check that routing
adjacencies over the link return to Full and that traffic reroutes back.

@@ id: impl.iproute2.mtu
title: iproute2 MTU setting
layer: L2
protocol: eth
signals: mtu
causes: mtu_mismatch
source: iproute2 ip-link documentation (paraphrased)

"ip link set dev IF mtu N" changes an interface's MTU and "ip link show"
reports it. The collector reads the MTU per interface, so an MTU that differs
from the reference window is a direct configuration difference. The fix is to
set it back to the value used by the other end of the link (1500 in the
testbed), then clear the OSPF interface so the adjacency re-forms.

@@ id: impl.iproute2.neigh
title: iproute2 neighbour table: states and permanent entries
layer: L3
protocol: arp
signals: arp_static_entry, arp_mac_changed, arp_unresolved
causes: wrong_arp_entry, duplicate_ip, vlan_mismatch
source: iproute2 ip-neighbour documentation (paraphrased)

"ip neigh" shows each IP-to-MAC mapping with a state: REACHABLE and STALE are
normal learned entries, INCOMPLETE and FAILED mean resolution got no answer,
and PERMANENT marks a static entry added by hand with "ip neigh replace IP
lladdr MAC dev IF nud permanent". A PERMANENT entry that appears during an
incident, especially one whose MAC is not the owner's real MAC, is a manual
change on that device. "ip neigh del IP dev IF" (or "flush") removes it, after
which normal resolution relearns the correct MAC. A learned entry whose MAC
flips between two values means two stations answer for the same IP.

@@ id: impl.iproute2.addr-route
title: iproute2 addresses and host default routes
layer: L3
protocol: ip
signals: route_connected_changed, probe_loss
causes: ip_subnet_mismatch, duplicate_ip, wrong_default_gateway
source: iproute2 ip-address and ip-route documentation (paraphrased)

"ip addr add/del ADDR/LEN dev IF" changes interface addresses. Adding a
second address that belongs to another station creates a duplicate IP on the
segment. On hosts, "ip route replace default via GW" sets the default
gateway; a gateway address that no router owns breaks all off-subnet traffic
from that host only. Restoring the original address or gateway is the fix.

@@ id: impl.iptables
title: iptables filters and what selective drops look like
layer: L3
protocol: ip
signals: probe_loss, path_stops_at, ospf_neighbor_state, bgp_peer_state
causes: acl_drop
source: iptables documentation (paraphrased)

iptables rules in the INPUT chain filter traffic addressed to the router
itself (OSPF is IP protocol 89, BGP is TCP port 179); rules in the FORWARD
chain filter transit traffic. A DROP rule leaves interfaces, counters and
routing tables unchanged, which makes it hard to see: the only symptoms are
the traffic it matches. Dropping OSPF on one interface makes that adjacency
time out while the link stays up; dropping TCP 179 keeps BGP sessions from
establishing (state Active, no NOTIFICATION); dropping a forwarded prefix
makes exactly the destinations in that prefix unreachable through that
router, the same ones in every probe round. "iptables -L -v -n" shows rules
and their packet counters; "iptables -D" removes the offending rule.

@@ id: impl.tc.netem
title: tc netem loss and corruption
layer: L2
protocol: eth
signals: if_errors, if_drops, probe_loss
causes: degraded_link
source: tc-netem documentation (paraphrased)

"tc qdisc add dev IF root netem loss P%" drops a random share of outgoing
packets on an interface, and "corrupt P%" flips bits so the receiver discards
them. The interface stays up and routing adjacencies mostly survive. Probes
through the link fail now and then rather than consistently. netem drops show
in the qdisc statistics of the sending interface; corrupted frames show as
receive errors on the far end. Removing the qdisc ("tc qdisc del dev IF root")
restores the link; operators usually also raise the OSPF cost to move traffic
away until the link is repaired.

@@ id: impl.tc.ingress-drop
title: Ingress drop filters that make a link one-way
layer: L2
protocol: eth
signals: lldp_unidirectional, if_rx_stopped, sw_port_rx_stopped, ospf_neighbor_state
causes: unidirectional_link
source: tc and nftables documentation (paraphrased)

An ingress filter that drops everything (tc "matchall action drop" on the
ingress qdisc, or an nftables netdev ingress chain with policy drop) makes an
interface deaf while it still transmits. Carrier and admin state stay up, so
nothing at the interface level changes; the receive packet rate on that
interface falls to zero, OSPF at the deaf end loses the neighbour and the far
end sees the neighbour stuck in Init. Removing the ingress qdisc or table
restores the link.

@@ id: impl.ovs.vlan
title: Open vSwitch access tags and trunks
layer: L2
protocol: vlan
signals: mac_vlan_changed, mac_missing, arp_unresolved, probe_loss
causes: vlan_mismatch
source: Open vSwitch ovs-vsctl documentation (paraphrased)

In OVS a port's "tag" column makes it an access port in that VLAN, and its
"trunks" column lists the VLANs it carries tagged (empty means all). "ovs-vsctl
set port P tag=V" moves an access port to VLAN V; "ovs-vsctl set port P
trunks=..." changes a trunk's allowed set. "ovs-appctl fdb/show BRIDGE" lists
learned MACs with their port and VLAN, so a host whose MAC reappears under a
different VLAN, or disappears from the table, points at a VLAN change on the
port it is learned on. Fix by restoring the original tag or trunk list.

@@ id: impl.ovs.rstp
title: Open vSwitch RSTP and loops on the userspace datapath
layer: L2
protocol: stp
signals: mac_move, packet_in_spike, sw_port_rx_collapse, sw_port_rate_spike, probe_loss
causes: l2_loop
source: Open vSwitch documentation and observed testbed behaviour (paraphrased)

OVS runs RSTP per bridge when rstp_enable=true; "ovs-appctl rstp/show" lists
port roles and states. With redundant trunks between two bridges, one port is
normally Alternate/Discarding. Setting rstp_enable=false on those bridges
unblocks it and creates a loop. On the kernel datapath this looks like a
classic broadcast storm (counters and packet-ins spike). On the userspace
(netdev) datapath the forwarding threads saturate instead, so traffic on both
trunks collapses and probes across them fail, while MAC moves may be few.
Either way, both bridges of the looped pair are involved; the fix is to
re-enable RSTP on them (or shut one redundant trunk).

@@ id: impl.ovs.flows
title: ovs-ofctl flows: adding, inspecting and removing drop rules
layer: L2
protocol: openflow
signals: flow_added, flow_removed
causes: bad_flow_rule
source: Open vSwitch ovs-ofctl documentation (paraphrased)

"ovs-ofctl -O OpenFlow13 dump-flows BRIDGE" lists flow entries with
priority, match, actions and packet counters. The normal L2 switching entry
has a low priority; an operator-added entry with a high priority (tens of
thousands) and actions=drop that matches one destination IP silently
blackholes that host on that bridge. "ovs-ofctl del-flows BRIDGE 'cookie=C/-1'"
or a strict delete of the same match removes it. A flow_added evidence record
with a high priority is a direct configuration change.

@@ id: impl.controller.oskens
title: What the os-ken controller collector reports
layer: L2
protocol: openflow
signals: of_port_event, lldp_link_lost, lldp_unidirectional, sw_port_drops, sw_port_errors, sw_port_rate_spike, sw_port_rx_stopped, sw_port_rx_collapse, packet_in_spike, flow_added, flow_removed
source: Testbed controller design (our own description)

The collector app on the os-ken controller records OpenFlow port-status
events, periodic port and flow statistics from every OVS bridge, LLDP-based
link discovery per direction, and packet-in counts. Port statistics give
per-port receive and transmit rates, drops and errors. These records only
cover switch ports: router-to-router links are invisible to the controller,
and their state comes from the routers' own snapshots and logs.

@@ id: impl.evidence.reading
title: How to read the compiled evidence records
layer: L3
protocol: meta
signals: route_nexthop_changed, route_withdrawn, if_rate_spike, log_other
source: Pipeline design (our own description)

Each evidence record states one change against the reference window: signal,
device, interface, value and baseline, first and last time seen (since_s is
seconds after the reference window), count and a severity between 0 and 1.
Records with kind config_diff, state and log are usually closest to the cause;
route and counter records are often consequences. Route next-hop changes and
rate spikes appear on many devices whenever traffic reroutes and should not be
used to locate the fault. Records with severity below 0.3 are background noise.
The earliest high-severity record often marks the onset, but a cause that
only shows in a periodic snapshot can appear a few seconds after its first
consequence.
