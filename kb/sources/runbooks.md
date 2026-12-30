# Runbooks partition
#
# Our own runbooks, one entry per chunk, releasable with the dataset. Each
# entry: symptom signature, layer, candidate causes, checks, fix, rollback.
# Same header format as spec.md. "kind: fault" entries describe one fault
# type; "kind: symptom" entries start from what the operator sees.

@@ id: rb.fault.link_down
title: Runbook: link down
kind: fault
layer: L2
protocol: eth
signals: link_admin_down, link_carrier_down, of_port_event, lldp_link_lost, ospf_neighbor_state, log_ospf_adjchg
causes: link_down

Signature: an interface loses its UP flag on one end and carrier on the
other; OpenFlow reports the port down if a switch is attached; LLDP loses the
link in both directions (switch-to-switch links only); the OSPF adjacency over
the link goes down at the same moment (not after the dead interval); routes
reroute elsewhere.
Root layer L2, symptoms at L3.
Locate: the end that shows admin down is where the link was disabled. If only
carrier loss is visible, report both ends, carrier-down end's peer first.
Checks: "ip link show" on both ends; "show ip ospf neighbor"; LLDP topology.
Fix: bring the interface back up ("ip link set dev IF up"); confirm the
adjacency returns to Full and traffic takes its original path.
Rollback: none needed; if the link was shut on purpose, leave it down and
confirm the reroute.

@@ id: rb.fault.link_flap
title: Runbook: link flapping
kind: fault
layer: L2
protocol: eth
signals: link_flaps, of_port_event, ospf_neighbor_state, log_ospf_adjchg, lldp_link_lost, path_loop
causes: link_flap

Signature: the same interface goes down and up several times within a minute;
repeated port-status events; the OSPF adjacency over it cycles Down/Full and
logs many adjacency changes; route churn repeats each cycle. The neighbour
state may look Full in any single snapshot. Short routing loops can appear while
routers reconverge.
Root layer L2, symptoms at L3.
Locate: the interface with the most transitions and with admin-down events,
then its peer.
Checks: count state changes per interface; compare timing of port events and
adjacency changes.
Fix: shut the flapping port (or apply link dampening) so traffic settles on
the alternative path, then repair the link.
Rollback: re-enable the port once stable.

@@ id: rb.fault.degraded_link
title: Runbook: degraded link (loss or corruption)
kind: fault
layer: L2
protocol: eth
signals: if_errors, if_drops, sw_port_errors, sw_port_drops, probe_loss, log_ospf_area_mismatch
causes: degraded_link

Signature: interface stays up and adjacencies stay Full (or blip rarely);
probes whose paths share one link fail intermittently, different probes in
different rounds. This intermittent loss is the main sign. Receive errors or
drops may rise on the link, but the counters can also stay at zero. Corrupted
packets can make OSPF log an area mismatch with odd or changing area IDs.
Root layer L2, symptoms at L3.
Locate: the link that the failing probes share (tomography); if an interface
on it has rising errors/drops, that interface.
Checks: "ip -s link" error and drop counters; "tc qdisc show"; repeated pings
to see whether loss is random or always the same targets.
Fix: remove the impairment or replace the link; meanwhile raise its OSPF cost.
Rollback: restore the cost after repair.

@@ id: rb.fault.unidirectional_link
title: Runbook: unidirectional link
kind: fault
layer: L2
protocol: eth
states: Init
signals: lldp_unidirectional, if_rx_stopped, sw_port_rx_stopped, ospf_neighbor_state, log_ospf_adjchg, arp_unresolved
causes: unidirectional_link

Signature: OSPF sits in Init at one end: look at the other end, which is the
deaf one. The deaf end loses the neighbour after the dead interval, while the
healthy end still hears it and stays in Init (or also times out). Both ends keep
carrier and admin up; ARP across the link stays unresolved. The deaf end's
receive rate may drop to zero and LLDP may see the link one way only, but both
signs can be missing: frames dropped by a filter after the interface has
counted them still show as received.
It is one link and one direction: the far end still receives normally, and
no other link changes. If several redundant trunks between the same two
switches lose or collapse traffic at once, or MACs move between them, it is a
loop (l2_loop), not a one-way link.
Root layer L2, symptoms at L3.
Locate: the end that does not hear the neighbour while the neighbour still
hears it, that is, the end opposite the one in Init; or the end whose receive
rate stopped.
Checks: rx/tx counters on both ends; "show ip ospf neighbor" on both ends;
"tc filter show dev IF ingress"; nft tables.
Fix: remove the ingress filter or replace the cable/optic; meanwhile disable
the link or raise its cost so routing avoids it.
Rollback: re-enable once two-way traffic is confirmed.

@@ id: rb.fault.mtu_mismatch
title: Runbook: MTU mismatch
kind: fault
layer: L2
protocol: eth
states: ExStart, Exchange
signals: mtu, log_ospf_mtu_mismatch, ospf_neighbor_state
causes: mtu_mismatch

Signature: one interface's MTU differs from its reference value and from the
far end; the OSPF adjacency on that link drops and sits in ExStart/Exchange;
the smaller-MTU end logs that the neighbour's MTU is larger than its own.
Root layer L2 (link property), symptoms at L3.
Locate: the interface whose MTU changed (the end that differs from the link's
standard value, which can be the smaller or the larger one).
Checks: "ip link show" MTU on both ends; OSPF neighbour state; the MTU log.
Fix: set the MTU back to the link's standard value, then "clear ip ospf
interface IF".
Rollback: none.

@@ id: rb.fault.vlan_mismatch
title: Runbook: VLAN mismatch on an access or trunk port
kind: fault
layer: L2
protocol: vlan
signals: mac_vlan_changed, mac_missing, arp_unresolved, probe_loss, arp_mac_changed
causes: vlan_mismatch

Signature: hosts of one VLAN behind one switch port lose reachability; their
MACs show up under another VLAN or disappear from the MAC table; the gateway's
ARP entries for them fail; other VLANs and other switches are fine. Interface
and routing state are unchanged.
Root layer L2, symptoms at L3.
Locate: the switch port where the MAC's VLAN changed (access port) or the
trunk port that no longer carries the VLAN.
Checks: "ovs-vsctl list port P" (tag, trunks); "ovs-appctl fdb/show"; ARP on
the gateway.
Fix: restore the port's tag or trunk list.
Rollback: none.

@@ id: rb.fault.l2_loop
title: Runbook: L2 loop / broadcast storm
kind: fault
layer: L2
protocol: stp
signals: sw_port_rx_stopped, sw_port_rx_collapse, mac_move, packet_in_spike, sw_port_rate_spike, if_rate_spike, probe_loss
causes: l2_loop

Signature: spanning tree stops blocking a redundant trunk; receive traffic on
the looped trunks stops or collapses, probably because the storm stalls the
switch datapath; many probes across the
affected switches fail at once. The classic signs, MAC addresses moving between
ports and spikes in broadcast and packet-in rates, may also appear but can be
missing. The anomalies sit on the redundant
trunks of one switch pair together, often in both directions; a collapse
there can look like one-way loss if read one port at a time, and LLDP may
report the trunks as one-way or lost because the storm or the stalled
datapath eats its frames.
Root layer L2, symptoms L2.
Locate: the pair of switches joined by the redundant trunks; both trunk ends.
Checks: "ovs-appctl rstp/show" on both switches; port rates; MAC move counts.
Fix: re-enable RSTP on both switches or shut one redundant trunk.
Rollback: none.

@@ id: rb.fault.bad_flow_rule
title: Runbook: bad OpenFlow rule (SDN blackhole)
kind: fault
layer: L2/L3
protocol: openflow
signals: flow_added, probe_loss, path_stops_at
causes: bad_flow_rule

Signature: a new flow entry with a high priority appears on one bridge,
matching one destination with a drop action; probes to that destination fail
from every source while everything else works; no interface or routing
change.
Root layer L2/L3 (data plane rule), symptoms at L3.
Locate: the bridge holding the new flow, and the port towards the victim host.
Checks: "ovs-ofctl dump-flows BRIDGE" priorities and counters.
Fix: delete the rule (by cookie or strict match).
Rollback: none.

@@ id: rb.fault.ip_subnet_mismatch
title: Runbook: IP address or subnet mismatch on a router interface or host
kind: fault
layer: L3
protocol: ip
signals: route_connected_changed, log_ospf_no_interface, log_ospf_netmask_mismatch, ospf_neighbor_state, probe_loss, path_stops_at
causes: ip_subnet_mismatch

Signature: a router interface gets an address in a different subnet (a new
connected route appears on that router); the adjacency times out; link state
stays up. The far end may log a netmask mismatch (broadcast networks only: the
mask is ignored on point-to-point links) or packets with no matching OSPF
interface (FRR logs this only with OSPF debugging on). Missing logs do not rule
this fault out.
Host case: a host has a wrong address or mask; probes to or from that
host fail and paths to it stop, with no OSPF, route or link change.
Root layer L3.
Locate: the router interface whose connected route changed (not the end that
logs); in the host case, the one host common to all failing probes.
Checks: "ip addr" on both ends, or on the host, against the address plan;
connected routes; OSPF logs on the far end.
Fix: restore the original address and mask.
Rollback: none.

@@ id: rb.fault.duplicate_ip
title: Runbook: duplicate IP address
kind: fault
layer: L3
protocol: arp
signals: arp_mac_changed, probe_loss
causes: duplicate_ip

Signature: hosts' or the gateway's ARP entry for one IP flips to a different
MAC (often right after a gratuitous ARP); traffic to that IP reaches the
impostor, so probes to it fail or become intermittent; no interface,
routing or VLAN change.
Root layer L3.
Locate: the impostor, the station that owns the new MAC (not the legitimate
owner of the IP), and its interface.
Checks: compare the new MAC with the inventory; "ip addr" on the suspect;
ARP tables on neighbours.
Fix: remove the duplicate address from the impostor; have the owner re-announce
(gratuitous ARP) so caches recover.
Rollback: none.

@@ id: rb.fault.wrong_arp_entry
title: Runbook: wrong static ARP / neighbour entry
kind: fault
layer: L3
protocol: arp
signals: arp_static_entry, arp_mac_changed, path_stops_at, probe_loss
causes: wrong_arp_entry

Signature: a permanent neighbour entry appears on one device with a MAC that
is not the owner's; that device can no longer reach that next hop or host,
so paths through it stop there; other devices are unaffected.
Root layer L3.
Locate: the device holding the static entry and the interface it is on.
Checks: "ip neigh show nud permanent"; compare MAC with the owner's.
Fix: delete the entry ("ip neigh del IP dev IF").
Rollback: none.

@@ id: rb.fault.ospf_timer_mismatch
title: Runbook: OSPF hello/dead timer mismatch
kind: fault
layer: L3
protocol: ospf
signals: log_ospf_hello_mismatch, log_ospf_dead_mismatch, ospf_neighbor_state, log_ospf_adjchg
causes: ospf_timer_mismatch

Signature: both ends log hello or dead interval mismatches for each other; the
adjacency times out and stays down; the link stays up.
Root layer L3.
Locate: the end whose own configured value differs from the network's
standard timers. In the logs, the faulty end reports its own odd value as
"expected"; the healthy end reports the odd value as "received".
Checks: "show ip ospf interface IF" on both ends.
Fix: set the odd end's hello and dead intervals back to the standard values.
Rollback: none.

@@ id: rb.fault.ospf_area_mismatch
title: Runbook: OSPF area mismatch
kind: fault
layer: L3
protocol: ospf
signals: log_ospf_area_mismatch, ospf_neighbor_state, log_ospf_adjchg
causes: ospf_area_mismatch

Signature: one or both ends log packets with an invalid or unexpected area ID;
the adjacency goes down and never returns; link state is fine. The logged area
is the same each time and is a plausible configured area. Odd or changing area
IDs point at corrupted packets on a degraded link instead.
Root layer L3.
Locate: the end whose interface is no longer in the link's area. In a
single-area (area 0) design, that is the end that reports receiving area 0
packets on its interface.
Checks: "show ip ospf interface IF" area on both ends.
Fix: put the interface back in the correct area.
Rollback: none.

@@ id: rb.fault.bgp_session_failure
title: Runbook: BGP session failure
kind: fault
layer: L3
protocol: bgp
signals: bgp_peer_state, bgp_peer_config, log_bgp_adjchange, log_bgp_notification, log_bgp_bad_open, bgp_prefixes_rcvd, route_withdrawn
causes: bgp_session_failure

Signature: an Established BGP session drops to Idle/Active/Connect; received
prefixes fall to zero and routes learned from the peer are withdrawn; a
NOTIFICATION with OPEN Message Error / Bad Peer AS, or a bad-OPEN log, shows a
wrong AS (the log may be missing); or the neighbour's configured address
changed. A Hold Timer Expired notification instead means the peer's messages
stopped arriving: check for a filter or a failed path as well.
Root layer L3.
Locate: the router whose BGP neighbour configuration changed (remote AS or
neighbour address), and its peer.
Checks: "show bgp summary"; "show running-config" router bgp section; logs.
Fix: restore the correct remote-as or neighbour address.
Rollback: none.

@@ id: rb.fault.static_route_blackhole
title: Runbook: static-route blackhole
kind: fault
layer: L3
protocol: ip
signals: route_static_added, route_blackhole, path_stops_at, probe_loss
causes: static_route_blackhole

Signature: one router gains a static route (to blackhole or to a wrong next
hop) for a prefix previously learned by OSPF; traffic to that prefix that
crosses the router is dropped and traceroutes stop there; other prefixes and
other paths are fine.
Root layer L3.
Locate: the router holding the new static route.
Checks: "show ip route PREFIX" on routers along the failing paths.
Fix: remove the static route.
Rollback: none.

@@ id: rb.fault.routing_loop
title: Runbook: routing loop from conflicting static routes
kind: fault
layer: L3
protocol: ip
signals: path_loop, route_static_added, route_nexthop_changed, probe_loss
causes: routing_loop

Signature: two adjacent routers each gain a static route for the same prefix
pointing at the other; traceroutes to that prefix alternate between them; all
probes to that prefix fail with TTL exhaustion. The loop lasts; short loops with
no static route and an interface going up and down are a flapping link.
Root layer L3.
Locate: both routers; either static route is the cause, report the pair and
the link between them.
Checks: "show ip route PREFIX" on both; traceroute.
Fix: remove one (normally both) of the conflicting static routes.
Rollback: none.

@@ id: rb.fault.acl_drop
title: Runbook: ACL / firewall drop
kind: fault
layer: L3
protocol: ip
signals: probe_loss, path_stops_at, ospf_neighbor_state, log_ospf_adjchg, bgp_peer_state, log_bgp_notification
causes: acl_drop

Signature: nothing changes in interfaces, addresses or routes, but specific
traffic is dropped: the same destinations fail in every probe round through
one router (forwarding filter), or one OSPF adjacency times out while its link
is healthy and no mismatch is logged (protocol 89 blocked), or BGP sticks in
Active with no OPEN error (TCP 179 blocked); a Hold Timer Expired notification
is possible if the session was up before.
With OSPF blocked on input, one end sits in Init: the filter is at the other
end. This looks like a one-way link, but a ping across the link still works.
A forwarding filter may leave no other trace than the failing probes.
Root layer L3 (L4 filter).
Locate: the router where failing paths stop, or the end of the silent
adjacency whose input is filtered (the end opposite the one in Init).
Checks: "iptables -L -v -n" on suspect routers; ping across the link;
per-round probe outcomes.
Fix: remove the rule.
Rollback: none.

@@ id: rb.fault.wrong_default_gateway
title: Runbook: wrong host default gateway
kind: fault
layer: L3
protocol: ip
signals: probe_loss, path_stops_at, arp_unresolved
causes: wrong_default_gateway

Signature: a single host loses all off-subnet reachability; probes between
that host and its own subnet still work; no switch, router or link change.
Hosts in other subnets also lose this host, because its replies to them go to
the wrong gateway too. Loss can therefore show at many hosts, but every failing
probe has this host as its source or destination; other pairs are fine.
Root layer L3.
Locate: the one host common to all failing probes, and its NIC.
Checks: "ip route show default" on the host; its ARP entry for the gateway.
Fix: set the default route back to the subnet's real gateway.
Rollback: none.

@@ id: rb.normal
title: Runbook: benign activity that must not raise an incident
kind: fault
layer: -
protocol: meta
signals: if_rate_spike, sw_port_rate_spike, packet_in_spike, route_nexthop_changed, log_other
causes: normal

Signature: rate spikes on the ports along one host-to-host path (a bulk
transfer or ping burst), counter noise, or isolated low-severity log lines,
with no loss on probes, no adjacency change, no configuration difference and
no MAC moves. Treat as normal operation.
Checks: confirm that probes show no loss and that no state or config record
has high severity.
Fix: none.

@@ id: rb.sym.ospf-exstart
title: Symptom: OSPF neighbour stuck in ExStart or Exchange
kind: symptom
layer: L3
protocol: ospf
states: ExStart, Exchange
signals: ospf_neighbor_state
causes: mtu_mismatch

The neighbour is heard (Hellos work) but the database exchange never
finishes. Look first at the MTU of both interfaces on the link: this is almost
always an MTU difference. Less common: duplicate router IDs or a filter
dropping large packets. The smaller-MTU end logs the difference, but the
faulty end is the one that differs from the link's standard value.

@@ id: rb.sym.ospf-init
title: Symptom: OSPF neighbour stuck in Init
kind: symptom
layer: L3
protocol: ospf
states: Init
signals: ospf_neighbor_state
causes: unidirectional_link, acl_drop

Init means we hear the neighbour but it does not hear us. The end in Init is
the healthy one: look at the other end. Suspect a one-way link (ingress drop at
the far end, bad optic) or a filter at the far end dropping OSPF. To tell them
apart, ping across the link: with an OSPF-only filter the ping works and ARP
resolves; with a one-way link both fail. Receive counters and one-way LLDP can
confirm a one-way link, but may show nothing.

@@ id: rb.sym.ospf-down-link-up
title: Symptom: OSPF adjacency lost while the link stays up
kind: symptom
layer: L3
protocol: ospf
states: Down
signals: ospf_neighbor_state, log_ospf_adjchg
causes: ospf_timer_mismatch, ospf_area_mismatch, ip_subnet_mismatch, acl_drop, unidirectional_link, mtu_mismatch, vlan_mismatch

The adjacency disappears but neither end reports admin or carrier loss.
Work through, in order: mismatch logs (timers, area, mask, no OSPF interface)
which name the cause directly (a mask log appears on broadcast networks only,
and a no-interface log only with OSPF debugging on, so their absence proves
nothing); an MTU change on either end; a new connected
subnet on either end; receive traffic stopping at one end (unidirectional);
and finally a silent filter on protocol 89 when nothing else is visible. If the
adjacency runs over a VLAN interface, a VLAN change on a switch in between can
also cut it.

@@ id: rb.sym.ospf-down-link-down
title: Symptom: OSPF adjacency lost together with the interface
kind: symptom
layer: L2
protocol: eth
states: Down
signals: ospf_neighbor_state, link_admin_down, link_carrier_down
causes: link_down, link_flap

When the adjacency loss coincides with an interface going down, the cause is
the link itself. One down event that stays down is a link-down fault; several
down/up cycles are a flapping link. Locate by the admin-down end first.

@@ id: rb.sym.adjacency-churn
title: Symptom: repeated adjacency up/down and route churn
kind: symptom
layer: L3
protocol: ospf
signals: log_ospf_adjchg, ospf_neighbor_state, route_nexthop_changed
causes: link_flap, degraded_link

Many adjacency-change lines for one neighbour pair within a minute mean the
adjacency keeps re-forming. If the interface also changes state, the link is
flapping. If it does not, heavy loss on the link (degraded) can drop enough
Hellos to time out repeatedly. Area-mismatch logs with odd or changing area IDs
in the same period suggest corrupted packets on that link.

@@ id: rb.sym.route-churn-only
title: Symptom: routes change on many routers but nothing else is wrong there
kind: symptom
layer: L3
protocol: ip
signals: route_nexthop_changed, route_withdrawn, route_added
causes: link_down, link_flap, unidirectional_link, mtu_mismatch, ospf_timer_mismatch, ospf_area_mismatch, ip_subnet_mismatch, acl_drop, bgp_session_failure

Next-hop changes and withdrawals on several routers are the network
reconverging around a failed adjacency or link. Do not locate the fault on a
router just because its routes changed. Find the adjacency that went away and
the link it runs over; the cause is at one end of that link. A lost BGP session
does the same to the routes learned from that peer.

@@ id: rb.sym.single-dest-loss
title: Symptom: one destination unreachable from every source
kind: symptom
layer: L3
protocol: icmp
signals: probe_loss, path_stops_at
causes: bad_flow_rule, duplicate_ip, wrong_arp_entry, vlan_mismatch, acl_drop, bgp_session_failure

If every probe to one host fails and probes to its neighbours work, look near
that host: a drop flow matching its address on its access switch, another
station answering ARP for its IP, a wrong static ARP entry for it on its
gateway, or its access port moved to the wrong VLAN. If the destination is
reached through a BGP peer, check that session: losing it removes the route.

@@ id: rb.sym.single-source-loss
title: Symptom: one host cannot reach anything off its subnet
kind: symptom
layer: L3
protocol: icmp
signals: probe_loss
causes: wrong_default_gateway, vlan_mismatch, wrong_arp_entry

If only one source host fails and only for off-subnet targets, check the
host's default gateway first. If it also cannot reach its own subnet, check
its access port VLAN. A wrong static ARP entry for the gateway on the host
gives the same picture as a wrong gateway. Hosts in other subnets then fail to
reach this host as well, so look for the one host common to all failing
probes, not only for a single failing source.

@@ id: rb.sym.prefix-loss
title: Symptom: one remote prefix unreachable through one router
kind: symptom
layer: L3
protocol: ip
signals: probe_loss, path_stops_at, path_loop, route_static_added
causes: static_route_blackhole, routing_loop, acl_drop

All destinations in one prefix fail while other prefixes work. Look at the
routing table entries for that prefix on routers along the path: a static or
blackhole override points at static_route_blackhole; two routers pointing at
each other at a routing loop; an unchanged table with drops at one router at a
forwarding filter.

@@ id: rb.sym.path-stops
title: Symptom: traceroutes stop at the same router
kind: symptom
layer: L3
protocol: icmp
signals: path_stops_at
causes: static_route_blackhole, acl_drop, wrong_arp_entry, link_down, bad_flow_rule, vlan_mismatch, wrong_default_gateway, ip_subnet_mismatch

The last responding hop forwards no further. Check that router's route for
the destination (blackhole or wrong next hop), its filters, its neighbour
entry for the next hop (static wrong MAC), and the state of its link towards
the next hop. If the router is healthy and every failing path starts or ends at
one host, check that host's address, mask and default gateway.

@@ id: rb.sym.path-loop
title: Symptom: traceroute alternates between two routers
kind: symptom
layer: L3
protocol: icmp
signals: path_loop
causes: routing_loop, link_flap

Packets bounce between two routers until TTL expiry. Compare their routes for
the destination prefix; conflicting static routes are the usual cause of a loop
that lasts. A short loop with no static route present can appear while a
flapping link makes the network reconverge.

@@ id: rb.sym.arp-unresolved
title: Symptom: ARP entries stay incomplete
kind: symptom
layer: L3
protocol: arp
signals: arp_unresolved, mac_missing
causes: vlan_mismatch, link_down, wrong_default_gateway, unidirectional_link

A device keeps asking for an address and gets no answer. The target is not
in the same broadcast domain any more (VLAN change on a port or trunk), the
path to it is down, the link passes frames one way only (the request or the
reply is lost), or the address is not owned by anyone (wrong gateway
setting on a host).

@@ id: rb.sym.arp-mac-changed
title: Symptom: an ARP entry now maps to a different MAC
kind: symptom
layer: L3
protocol: arp
signals: arp_mac_changed, arp_static_entry
causes: duplicate_ip, wrong_arp_entry

A learned entry that switched to another station's MAC, especially on several
devices at once, means two stations claim the IP: a duplicate address, with
the new MAC's owner as the impostor. A permanent entry with a MAC nobody owns,
on one device only, is a hand-made wrong static entry.

@@ id: rb.sym.mac-vlan
title: Symptom: a MAC address moved to another VLAN or vanished
kind: symptom
layer: L2
protocol: vlan
signals: mac_vlan_changed, mac_missing
causes: vlan_mismatch

The switch now learns the host under a different VLAN, or no longer learns it
at all. The port it is learned on (or should be) had its access tag or trunk
list changed. Locate on that switch port.

@@ id: rb.sym.mac-moves
title: Symptom: MAC addresses moving between ports, packet-in spike
kind: symptom
layer: L2
protocol: eth
signals: mac_move, packet_in_spike, sw_port_rate_spike, sw_port_rx_collapse
causes: l2_loop, duplicate_ip, link_down

The same MAC learned alternately on two ports of a bridge is the classic loop
signature, especially with a packet-in or broadcast spike and redundant
trunks. A single MAC moving once can also be a duplicate address or a host
that moved. After a link goes down, MACs also move to the surviving port: they
move once and stay, together with a link-down event. Many MACs moving back and
forth is a loop. A loop can also occur without any recorded MAC move.

@@ id: rb.sym.rx-stopped
title: Symptom: receive traffic stops on one interface
kind: symptom
layer: L2
protocol: eth
signals: if_rx_stopped, sw_port_rx_stopped, lldp_unidirectional
causes: unidirectional_link, link_down, ospf_timer_mismatch, acl_drop

Receive rate falling to zero on one end of one link, while that end keeps
transmitting, carrier stays up and the far end still receives, means frames
are dropped on arrival: a one-way link. Receive traffic collapsing on two or
more redundant trunks between the same pair of switches is different: that is
a loop saturating the switches (l2_loop), not a one-way link. Receive can
also stop as a consequence when the neighbour stops sending (its adjacency
died for another reason and the link carries little else), so prefer a
direct configuration or mismatch record if one exists. A one-way link does not
always show this symptom: frames dropped by a filter after the interface has
counted them still show as received.

@@ id: rb.sym.errors
title: Symptom: interface errors and drops with intermittent loss
kind: symptom
layer: L2
protocol: eth
signals: if_errors, if_drops, sw_port_errors, sw_port_drops, probe_loss
causes: degraded_link, l2_loop

Rising error or drop counters on one link with random loss on paths across
it point at a degraded link. Drops on many ports at once with rate spikes
point at a loop or congestion instead. Counters can stay at zero on a degraded
link, so random loss on paths sharing one link is enough to suspect it.

@@ id: rb.sym.redundant-trunks
title: Symptom: several redundant trunks between two switches disturbed at once
kind: symptom
layer: L2
protocol: stp
signals: sw_port_rx_collapse, sw_port_rx_stopped, sw_port_rate_spike, lldp_unidirectional, lldp_link_lost, mac_move
causes: l2_loop

Two switches joined by two or more trunks rely on spanning tree to block all
but one. When traffic stops, collapses or spikes, LLDP drops, or MACs move on
two or more of those trunks at the same time, the blocked trunk has started
forwarding: a loop. A one-way or failed link would disturb one trunk only.
Check RSTP state on both switches; locate on the pair of switches and the
trunks between them.

@@ id: rb.sym.flow-added
title: Symptom: a new high-priority flow entry
kind: symptom
layer: L2
protocol: openflow
signals: flow_added
causes: bad_flow_rule

A flow with a priority far above the normal forwarding entry, added during
the incident, overrides switching for whatever it matches. If its action is
drop and probes to the matching address fail, it is the cause.

@@ id: rb.sym.lldp-lost
title: Symptom: controller loses an LLDP link
kind: symptom
layer: L2
protocol: lldp
signals: lldp_link_lost, lldp_unidirectional, of_port_event
causes: link_down, link_flap, unidirectional_link

LLDP covers switch-to-switch links only; router and host links never show this.
Lost in both directions with a port-down event: link down. Lost and found
repeatedly: flapping. Lost in one direction only with ports still up:
unidirectional.

@@ id: rb.sym.bgp-active
title: Symptom: BGP peer stuck in Active or Connect
kind: symptom
layer: L3
protocol: bgp
states: Active, Connect
signals: bgp_peer_state
causes: bgp_session_failure, acl_drop, link_down

TCP to the peer never completes. Check the configured neighbour address,
reachability of that address, and filters on TCP port 179. No OPEN error is
logged in this case, but a session that was up and is then blocked can log a
Hold Timer Expired notification.

@@ id: rb.sym.bgp-notification
title: Symptom: BGP NOTIFICATION logged
kind: symptom
layer: L3
protocol: bgp
states: OpenSent, Idle
signals: log_bgp_notification, log_bgp_bad_open
causes: bgp_session_failure, acl_drop

An OPEN Message Error means the peers disagree on configuration. Bad Peer AS
names the AS received and expected; the router whose remote-as changed is the
location. Hold Timer Expired is different: an established session stopped
receiving messages, so check for a filter on TCP port 179 or a failed path.

@@ id: rb.meta.composite
title: Guidance: two faults at once
kind: symptom
layer: -
protocol: meta
causes: 

If the evidence contains two unrelated clusters (different devices, different
signal families, different onset times), more than one fault may be present.
Diagnose the cluster with the most specific direct evidence first and list the
other location among the candidates.

@@ id: rb.meta.transient
title: Guidance: faults that already cleared
kind: symptom
layer: -
protocol: meta
causes: link_flap, link_down, degraded_link

Evidence whose state recovered before the end of the window (for example an
adjacency that returned to Full) still marks a real fault. Diagnose from the
records at onset; a recovered state does not mean normal.
