# Protocol specifications partition
#
# Written in our own words from the standards named in each entry's "source"
# line. Nothing here is quoted. One entry per section. Entries start with a
# line "@@ id: <id>", followed by "key: value" header lines, a blank line and
# the body. Tags: layer (L1/L2/L3), protocol, states, signals (evidence signals
# the entry explains), causes (fault types it can point to).

@@ id: spec.ospf.nsm
title: OSPF neighbour state machine
layer: L3
protocol: ospf
states: Down, Attempt, Init, 2-Way, ExStart, Exchange, Loading, Full
signals: ospf_neighbor_state, log_ospf_adjchg
source: RFC 2328 section 10.1 and 10.3 (paraphrased)

An OSPF router keeps one neighbour record per router it hears on each
interface. The record walks through a fixed sequence of states. Down means no
Hello has been heard within the dead interval. Init means a Hello arrived from
the neighbour but our own Router ID was not listed in it, so the neighbour has
not yet heard us. 2-Way means each side lists the other: two-way
communication works. On point-to-point links (and towards the DR/BDR on
broadcast links) the routers then form an adjacency: ExStart elects who leads
the database exchange, Exchange swaps Database Description packets, Loading
requests missing LSAs, and Full means the link-state databases match. Only a
Full adjacency contributes the link to the shortest-path calculation, so any
state below Full on a point-to-point link means routes over that link are
lost. Where the state stops is diagnostic: Init points at one-way loss, a
neighbour that never appears points at Hello parameters, area or addressing,
and ExStart/Exchange points at the database exchange (classically an MTU
difference).

@@ id: spec.ospf.hello-checks
title: OSPF Hello packet acceptance checks
layer: L3
protocol: ospf
states: Down, Init
signals: log_ospf_hello_mismatch, log_ospf_dead_mismatch, log_ospf_netmask_mismatch, log_ospf_area_mismatch, ospf_neighbor_state
causes: ospf_timer_mismatch, ospf_area_mismatch, ip_subnet_mismatch
source: RFC 2328 sections 8.2 and 10.5 (paraphrased)

Before a received Hello can create or refresh a neighbour, the receiver checks
that the packet's area ID equals the area of the receiving interface, that the
HelloInterval and RouterDeadInterval carried in the packet equal the values
configured on the receiving interface, and, on broadcast and NBMA networks,
that the network mask equals the interface's mask. The options bits (for
example the stub-area flag) and authentication must also agree. A Hello that
fails any check is silently discarded; implementations usually log why. The
consequence is that the neighbour is never created or times out to Down after
the dead interval, while the physical link stays up and keeps passing other
traffic. Both ends usually log the mismatch, each from its own point of view:
the router whose own value is the odd one out reports its configured value as
"expected" and the neighbour's value as "received". These checks do not
depend on lower layers, so a Hello mismatch is an L3 configuration fault, not
an L2 one.

@@ id: spec.ospf.dead-interval
title: OSPF inactivity timer and what happens when a neighbour dies
layer: L3
protocol: ospf
states: Full, Down
signals: ospf_neighbor_state, log_ospf_adjchg, route_withdrawn, route_nexthop_changed
causes: link_down, unidirectional_link, ospf_timer_mismatch, ospf_area_mismatch, acl_drop, vlan_mismatch, ip_subnet_mismatch
source: RFC 2328 sections 10.2 and 12.4 (paraphrased)

Each Hello received from a neighbour restarts that neighbour's inactivity
timer. If no acceptable Hello arrives for RouterDeadInterval seconds the
neighbour is declared Down and removed. The router then re-originates its
router-LSA without that link, the change floods through the area, and every
router reruns its shortest-path calculation. Seen from outside, one root cause
(anything that stops Hellos for longer than the dead interval) produces many
secondary signals: adjacency-change log lines at both ends, route withdrawals
or next-hop changes on routers far away from the fault, and short probe loss
during reconvergence. The secondary signals are spread widely; the primary
cause is local to the link whose adjacency went down. If the interface itself
went down, the neighbour is removed at once rather than after the dead
interval, which makes the adjacency loss start at the same moment as the link
event.

@@ id: spec.ospf.dbd-mtu
title: OSPF database exchange and the interface MTU check
layer: L3
protocol: ospf
states: ExStart, Exchange
signals: ospf_neighbor_state, log_ospf_mtu_mismatch, mtu
causes: mtu_mismatch
source: RFC 2328 sections 10.6 and 10.8 (paraphrased)

Database Description packets carry the sender's interface MTU. A receiver
must reject a DBD whose advertised MTU is larger than the largest IP datagram
it can accept on that interface, because the database exchange could later
need packets that size. The side with the smaller MTU therefore keeps
rejecting the neighbour's DBDs, and the adjacency loops in ExStart or Exchange
and never reaches Full, while Hellos (small packets) keep flowing so the
neighbour stays listed. A neighbour stuck in ExStart/Exchange with a live link
is the textbook signature of an MTU difference between the two ends of a
link. The MTU itself is an L2 (link) property, so this is an L2 root cause
with an L3 symptom. The router that logs the complaint is the one with the
smaller MTU, and the logged values name both MTUs.

@@ id: spec.ospf.area
title: OSPF areas and area ID agreement on a link
layer: L3
protocol: ospf
states: Down
signals: log_ospf_area_mismatch, ospf_neighbor_state
causes: ospf_area_mismatch
source: RFC 2328 sections 3 and 8.2 (paraphrased)

Every OSPF interface belongs to exactly one area, and both ends of a link must
be configured in the same area. Packets arriving with a different area ID are
dropped (except on virtual links), so the two routers never become neighbours.
Because area 0 is the backbone, the end that is still in area 0 sees packets
from a non-backbone area, and the end that was moved sees backbone packets
arriving on a non-backbone interface. The misconfigured end is the one whose
interface area differs from the rest of the link's area plan, which in a
single-area design means the end that is not in area 0.

@@ id: spec.ospf.p2p-broadcast
title: OSPF network types and the subnet check
layer: L3
protocol: ospf
signals: log_ospf_netmask_mismatch, log_ospf_no_interface, route_connected_changed
causes: ip_subnet_mismatch
source: RFC 2328 sections 8.2 and 9 (paraphrased)

OSPF only accepts a packet on an interface whose IP subnet contains the
packet's source address (unnumbered point-to-point links aside). If one end of
a link is renumbered into a different subnet, the other end receives OSPF
packets from a source address it has no OSPF interface for, and discards them;
implementations log that a packet arrived on a link without a matching OSPF
interface. On broadcast networks a mask difference is caught by the Hello mask
check. Either way the adjacency cannot form, and the renumbered router also
installs a new connected route for its wrong subnet. The renumbered end is the
root cause; the logs usually appear on the other end.

@@ id: spec.ospf.spf-effects
title: Shortest-path recalculation and why route churn is a secondary symptom
layer: L3
protocol: ospf
signals: route_nexthop_changed, route_withdrawn, route_added
source: RFC 2328 section 16 (paraphrased)

When any router-LSA changes, every router in the area recomputes its shortest
path tree. Routes whose best path used the failed link move to another next
hop if an alternative exists, or are withdrawn if none does. In redundant
topologies, a single link or adjacency failure therefore causes next-hop
changes on many routers at once, and those routers are not faulty. Route
churn tells you that the topology changed and when; it does not tell you where
the cause is. To localise, look for the adjacency that disappeared or the
link that changed state, and treat routers that only show next-hop changes as
bystanders.

@@ id: spec.bgp.fsm
title: BGP finite state machine
layer: L3
protocol: bgp
states: Idle, Connect, Active, OpenSent, OpenConfirm, Established
signals: bgp_peer_state, log_bgp_adjchange, log_bgp_notification, bgp_prefixes_rcvd
causes: bgp_session_failure, acl_drop
source: RFC 4271 section 8 (paraphrased)

A BGP speaker keeps one state machine per configured peer. Idle refuses
connections; Connect waits for the TCP connection to port 179 to complete;
Active keeps retrying after a failed connection attempt; OpenSent and
OpenConfirm exchange and check OPEN messages; Established exchanges routes.
A peer that cycles between Connect and Active never completes TCP, which
points at reachability or filtering of TCP port 179, or at a wrong neighbour
address. A peer that reaches OpenSent and then falls back to Idle with a
NOTIFICATION was rejected during OPEN processing, which points at
configuration (AS number, router ID, hold time, capabilities). When an
Established session drops, all routes learned from it are withdrawn and the
received-prefix count goes to zero.

@@ id: spec.bgp.open
title: BGP OPEN message checks and NOTIFICATION codes
layer: L3
protocol: bgp
states: OpenSent, Idle
signals: log_bgp_notification, log_bgp_bad_open, bgp_peer_config
causes: bgp_session_failure
source: RFC 4271 sections 4.2, 4.5 and 6.2 (paraphrased)

An OPEN carries the sender's AS number, hold time and BGP identifier. The
receiver compares the AS number with the remote AS configured for that peer;
if they differ it sends a NOTIFICATION with error code 2 (OPEN Message Error),
subcode 2 (Bad Peer AS) and closes the session. Unacceptable hold times and
identifiers have their own subcodes. The side that detects the mismatch logs
which AS it received and which it expected. The faulty configuration is
whichever side's "remote-as" (or own AS) differs from the agreed peering
plan, usually the side whose configuration recently changed.

@@ id: spec.arp
title: ARP resolution and cache updates
layer: L3
protocol: arp
signals: arp_mac_changed, arp_unresolved, arp_static_entry
causes: duplicate_ip, wrong_arp_entry, vlan_mismatch, link_down
source: RFC 826 (paraphrased)

To send an IPv4 packet on an Ethernet segment, a host maps the next-hop IP
address to a MAC address with ARP: it broadcasts a request and caches the
reply. A receiver of any ARP packet updates an existing cache entry for the
sender's IP with the sender's MAC, even if the packet was not addressed to it.
This is what makes gratuitous ARP work, and also what makes a duplicate
address visible: when two stations claim one IP, caches on the segment flip
between the two MACs and traffic to that IP goes to whichever answered last.
An entry that never resolves (the request gets no answer) means the target is
unreachable at L2 from the asker: wrong VLAN, a dead link, or a host that is
down. ARP only works inside one broadcast domain, so its symptoms are local
to one VLAN or one router interface.

@@ id: spec.arp.static
title: Static (permanent) neighbour entries
layer: L3
protocol: arp
signals: arp_static_entry, arp_mac_changed, path_stops_at, probe_loss
causes: wrong_arp_entry
source: RFC 826 and common host implementation behaviour (paraphrased)

Most implementations let an operator pin an IP-to-MAC mapping. A pinned entry
is never refreshed or aged out by ARP traffic, so if the MAC is wrong, frames
for that next hop are sent to a MAC that nobody on the segment owns (or to
the wrong station). The result is a one-hop blackhole: the device holding the
wrong entry cannot deliver packets to that one neighbour or host, while
everything else, including the reverse direction from devices with correct
caches, keeps working. The fault lives on the device whose table holds the
wrong entry, on the interface towards that neighbour.

@@ id: spec.vlan.8021q
title: IEEE 802.1Q VLAN tagging, access and trunk ports
layer: L2
protocol: vlan
signals: mac_vlan_changed, mac_missing, arp_unresolved, probe_loss
causes: vlan_mismatch
source: IEEE 802.1Q (paraphrased)

A VLAN-aware switch assigns every frame to one VLAN. An access port carries
one VLAN untagged: frames arriving on it are put into its configured VLAN. A
trunk port carries a set of VLANs, each tagged with its VLAN ID, and drops
frames whose VLAN is not in its allowed set. If an access port is put in the
wrong VLAN, the attached host lands in a different broadcast domain: its ARP
requests reach no gateway, its MAC is learned under the new VLAN, and it can
reach nothing in its own subnet. If a VLAN is removed from a trunk's allowed
set, every host of that VLAN behind the trunk is cut off from the rest of the
VLAN, including its gateway. The fault is an L2 configuration on one switch
port, but the visible symptoms are L3: unanswered ARP, missing MACs and probe
loss confined to the hosts of one VLAN behind one port.

@@ id: spec.stp
title: Spanning tree (802.1D/802.1w RSTP) and switching loops
layer: L2
protocol: stp
signals: mac_move, packet_in_spike, sw_port_rate_spike, sw_port_rx_collapse, if_rate_spike
causes: l2_loop
source: IEEE 802.1D-2004 (RSTP, originally 802.1w) (paraphrased)

Ethernet frames carry no hop count, so a physical loop between bridges lets
broadcast and unknown-unicast frames circulate forever and multiply. Spanning
tree prevents this by blocking enough ports (Alternate/Backup roles in RSTP,
Discarding state) that the active topology is a tree. If spanning tree is
disabled on bridges joined by redundant links, the blocked port starts
forwarding: broadcasts loop, MAC learning flips the same source MAC between
ports (MAC moves), link and CPU load rise sharply, and in software switches
the datapath can saturate so that useful traffic collapses. The symptom is
on L2 and the fix is on L2: re-enable spanning tree or shut one of the
redundant links.

@@ id: spec.ethernet.mtu
title: Link MTU and what an MTU difference breaks
layer: L2
protocol: eth
signals: mtu, log_ospf_mtu_mismatch, probe_loss
causes: mtu_mismatch
source: IEEE 802.3 and RFC 791/RFC 1191 behaviour (paraphrased)

The MTU is the largest payload a link-layer frame may carry. Both ends of a
link are expected to use the same MTU. A receiver discards frames larger than
it is prepared to accept, so when one end's MTU is lowered, small packets
(pings, Hellos, ARP) keep working while large ones from the other end are
dropped, and senders using path-MTU discovery may see black-holed connections.
Routing protocols that carry the MTU in their packets (OSPF) notice the
difference directly. An MTU change is a link property and is reported per
interface; the interface whose MTU differs from the reference value is the
fault location.

@@ id: spec.ip.forwarding
title: IP forwarding, longest prefix match and route preference
layer: L3
protocol: ip
signals: route_static_added, route_blackhole, route_nexthop_changed, path_stops_at
causes: static_route_blackhole, routing_loop
source: RFC 1812 sections 5.2.4 and 5.3 (paraphrased)

A router forwards each packet by the most specific matching prefix in its
routing table. When several sources offer the same prefix, the one with the
lowest administrative distance wins (in FRR, static routes have distance 1
and OSPF intra-area routes 110), so a static route silently overrides the
dynamic route for that prefix. A static route pointing to a discard (blackhole
or null) interface drops matching traffic at that router; a more specific
static prefix overrides a broader dynamic one. Because the override is local,
only traffic that crosses the router holding the static route is affected,
and traceroutes stop at that router.

@@ id: spec.ip.ttl-loop
title: TTL and routing loops
layer: L3
protocol: icmp
signals: path_loop, probe_loss
causes: routing_loop
source: RFC 791 and RFC 1812 section 5.3.1 (paraphrased)

Every router decrements the IP time-to-live and discards a packet whose TTL
reaches zero, sending an ICMP Time Exceeded message back. If two routers each
point a prefix at the other (for example through conflicting static routes),
packets for that prefix bounce between them until the TTL runs out.
Traceroute then shows the same two hops alternating, and every destination in
that prefix becomes unreachable from every source whose path enters the loop.
Both routers take part, and removing either of the conflicting routes breaks
the loop.

@@ id: spec.icmp.traceroute
title: Reading probe and traceroute results for localisation
layer: L3
protocol: icmp
signals: probe_loss, path_stops_at, path_loop
causes: link_down, static_route_blackhole, acl_drop, wrong_arp_entry, bad_flow_rule, routing_loop
source: RFC 792 and common traceroute behaviour (paraphrased)

Traceroute sends probes with increasing TTL and lists the routers that return
Time Exceeded. The last responding hop is the last router that still forwards
the packet; the fault is usually on that router or on its link towards the
next hop. Combining many probes narrows the location further: a component
that lies on every failing path and on no working path is the most likely
location (network tomography). Loss on all paths through one link points at
that link; loss to a single destination from every source points at the
destination or its first hop; loss from a single source to every off-subnet
destination points at that source's own configuration.

@@ id: spec.host.gateway
title: Host default gateway selection
layer: L3
protocol: ip
signals: probe_loss, arp_unresolved
causes: wrong_default_gateway
source: RFC 1122 section 3.3.1 (paraphrased)

A host sends traffic for its own subnet directly (after ARP) and everything
else to its default gateway. If the configured gateway address is wrong, for
example an address in the subnet that no router owns, the host's ARP for the
gateway goes unanswered or reaches the wrong station. The host can still reach
neighbours in its own subnet, but every off-subnet destination fails, and only
that host is affected. Other hosts in the same VLAN keep working, which
separates this fault from VLAN, link and gateway-router faults.

@@ id: spec.of.flows
title: OpenFlow 1.3 flow tables, priorities and drop rules
layer: L2
protocol: openflow
signals: flow_added, flow_removed, probe_loss, path_stops_at
causes: bad_flow_rule
source: OpenFlow Switch Specification 1.3 sections 5.2 to 5.4 (paraphrased)

An OpenFlow switch matches each packet against flow entries in priority
order and applies the highest-priority match. An entry with an empty action
list (or an explicit drop) discards matching packets. A newly added
high-priority entry that matches a destination address therefore overrides
normal L2 forwarding for that destination on that switch, creating a
blackhole for exactly the matching traffic while everything else keeps
working. The entry's packet counters grow with every dropped packet. Removing
the entry (by cookie or exact match) restores forwarding.

@@ id: spec.of.portstatus
title: OpenFlow port status messages
layer: L2
protocol: openflow
signals: of_port_event, link_admin_down, link_carrier_down
causes: link_down, link_flap
source: OpenFlow Switch Specification 1.3 section 7.4.3 (paraphrased)

A switch tells its controller when a port is added, removed or modified with
a port-status message. The port's config field carries PORT_DOWN when the
port was administratively disabled, and the state field carries LINK_DOWN
when there is no physical link. An administrative shutdown on one end of a
cable makes the far end report LINK_DOWN (carrier lost) without PORT_DOWN,
which helps tell the end that was shut from the end that only lost carrier.
Many port-status messages for the same port in a short time indicate a
flapping link.

@@ id: spec.lldp
title: LLDP and controller-based link discovery
layer: L2
protocol: lldp
signals: lldp_link_lost, lldp_unidirectional, lldp_path_changed
causes: link_down, unidirectional_link, link_flap
source: IEEE 802.1AB (paraphrased)

LLDP frames are sent periodically out of each port and are never forwarded
by bridges, so receiving one tells a device which neighbour port is at the
other end of a link. An SDN controller uses this by sending LLDP frames out of
every switch port and noting where they come back in; each discovered
direction of a link is a separate observation. A link that is discovered in
one direction but not the other means frames are lost one way only: a
unidirectional link. A link that disappears in both directions means the
link is down. Links that keep disappearing and reappearing are flapping.

@@ id: spec.link.unidirectional
title: Unidirectional links and their routing symptoms
layer: L2
protocol: eth
states: Init
signals: lldp_unidirectional, ospf_neighbor_state, if_rx_stopped, sw_port_rx_stopped
causes: unidirectional_link
source: General link behaviour; RFC 2328 section 10.5 for the OSPF part (paraphrased)

A link that carries traffic in only one direction keeps carrier on both ends,
so interface state stays up and port-status messages say nothing. Protocols
with two-way handshakes notice: the side that still receives Hellos sees the
neighbour but is not listed in the neighbour's Hellos, so it is stuck in Init,
while the other side hears nothing and declares the neighbour Down. Receive
counters on the deaf end stop growing while its transmit counters continue.
The location is the end whose receive direction is dead. A one-way fault
affects one link; when several parallel links between the same two bridges
show receive loss together, look for a loop instead.

@@ id: spec.link.errors
title: Lossy and corrupting links
layer: L2
protocol: eth
signals: if_errors, if_drops, probe_loss, sw_port_errors, sw_port_drops
causes: degraded_link
source: IEEE 802.3 frame check behaviour (paraphrased)

A link that loses or corrupts a fraction of frames stays up, so routing
adjacencies usually survive (Hellos get through often enough), but traffic
crossing the link sees random, intermittent loss. Corrupted frames fail the
frame check and are counted as receive errors at the far end; frames dropped
by a degraded queue are counted as drops. The pattern that separates this
from a filter is intermittency: different probes fail at different times,
rather than the same destinations failing in every round.
