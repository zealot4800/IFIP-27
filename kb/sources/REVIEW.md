# Review checklist: runbooks and symptom links

For a network engineer checking `runbooks.md` (43 entries) and `xlinks.json` (41 links). Both appear to have been drafted with AI and have not been reviewed entry by entry. The part 1 changes were agreed and applied on 30 December 2026; parts 2 and 3 are still to be checked.

Reviewer: ____________________  Role and experience: ____________________  Date: ____________

## How to use it

1. Part 1 is decided. It is kept as the record of what was changed and why, so it describes the text before the change.
2. Go through parts 2 and 3. Tick one box per entry, and write the correction next to it if it is wrong.
3. Judge by how networks behave, not by making the text fit the recordings. The testbed is one small emulated network.

**Seen in recordings** means the `dev` incidents with one lasting fault: 404 in all, 384 with a fault and 20 normal. No test incidents were used, so corrections made from this list do not leak test data. Explanations that say "most likely" or "probably" are guesses to check.

**Source** quotes are exact excerpts from `spec.md` and `impl.md`. "No source" means no excerpt in the knowledge base supports the claim. It may still be right.

## Part 1: agreed changes

### 1. Wrong default gateway: is it really "one host only"?

Affects: `rb.fault.wrong_default_gateway`, `rb.sym.single-source-loss`, links 21, 23, 25

The runbook says only that host fails. In the recordings, five or more hosts lost probes in every one of the 22 incidents, most likely because the host's replies to other subnets also go to the wrong gateway. The incidents always show `path_stops` and `loss_widespread` (22 of 22), and neither links to this fault. The link that does, `loss_single_source`, never occurs.

**Suggested change:** Say that hosts in other subnets also lose this host, and add the fault to links 21 and 25.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 2. IP or subnet mismatch: the host case is missing

Affects: `rb.fault.ip_subnet_mismatch`, links 21, 25

The runbook covers a router interface only. The testbed also gives hosts a wrong address or mask (9 of the 22 incidents). Those show no OSPF or route change, only lost probes and `path_stops`.

**Suggested change:** Add a host section to the runbook, and add the fault to links 21 and 25.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 3. Degraded link: error counters never rise, and area mismatches appear

Affects: `rb.fault.degraded_link`, `rb.fault.ospf_area_mismatch`, `rb.sym.errors`, `rb.sym.adjacency-churn`, links 9, 35

The runbook locates this fault by rising errors or drops. None appeared in any of the 21 incidents. Instead, 5 of the 10 corruption incidents logged an OSPF area mismatch with odd areas such as 64.0.0.0, most likely damaged packets. Link 9 sends those only to `ospf_area_mismatch`.

**Suggested change:** Describe the counters as a sign that may be missing, make intermittent probe loss the main sign, and add `degraded_link` to link 9 with odd or changing area IDs as the clue.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 4. One-way link: receive traffic never "stops"

Affects: `rb.fault.unidirectional_link`, `rb.sym.ospf-init`, `rb.sym.rx-stopped`, `rb.sym.arp-unresolved`, links 26, 32, 33

The runbook relies on receive rate falling to zero and on one-way LLDP. Receive stopped in 0 of 21 incidents and one-way LLDP appeared in 1 of 21. The testbed drops packets with a filter, which probably acts after the interface has counted them. What does appear is Init at the healthy end (19 of 21) and unresolved ARP (20 of 21). The Init end was never the faulty device.

**Suggested change:** Lead with "Init at one end: look at the other end", describe the counters as a sign that may be missing, and add the fault to link 26.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 5. L2 loop: the classic signs do not appear

Affects: `rb.fault.l2_loop`, `rb.sym.mac-moves`, `rb.sym.redundant-trunks`, links 30, 31, 32

MAC moves, packet-in spikes and rate spikes appeared in 0 of 17 incidents. What appears is receive traffic stopping (16 of 17) or collapsing (12 of 17) on the trunks. MAC moves did appear for `link_down` (5 of 22) and `link_flap` (2 of 21), which link 30 does not list.

**Suggested change:** Lead with trunk traffic stopping or collapsing, add `l2_loop` to link 32, and add `link_down` to link 30. Please also say whether the explanation given (the OVS userspace datapath stalls) is right, because it has no source.

**Correction, 30 December 2026:** The question above names the wrong datapath. The loop recordings were made with the OVS kernel datapath, not the userspace one, so the runbook no longer mentions userspace. That the storm stalls the datapath is still a guess and needs confirming.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 6. Netmask and "no OSPF interface" logs cannot help here

Affects: `rb.fault.ip_subnet_mismatch`, `rb.sym.ospf-down-link-up`, links 10, 11

Neither log appeared in any incident. RFC 2328 says of the mask: "on point-to-point networks and on virtual links, the Network Mask in the received Hello Packet should be ignored", and all router links in the testbed are point-to-point. FRR 10.2.1 writes the "no ospf_interface" message only when OSPF debugging is on.

**Suggested change:** Keep both links, with the notes "broadcast networks only" and "only with OSPF debugging on".

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 7. BGP: does a blocked session log a NOTIFICATION?

Affects: `rb.fault.bgp_session_failure`, `rb.fault.acl_drop`, `rb.sym.bgp-active`, `rb.sym.bgp-notification`, link 14

The runbooks say a TCP 179 filter gives no NOTIFICATION. RFC 4271 says a router whose hold timer expires "sends a NOTIFICATION message with the Error Code Hold Timer Expired". So an established session that is then blocked should log one. No recording in the dataset blocks BGP, so the data cannot settle it. The "bad OPEN" log in link 15 also never appeared, even with a wrong AS.

**Suggested change:** Change the text to "no OPEN error, but a Hold Timer Expired notification is possible", and add `acl_drop` to link 14.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 8. Probe-loss patterns do not match the links

Affects: `rb.sym.single-dest-loss`, `rb.sym.single-source-loss`, `rb.sym.prefix-loss`, `rb.sym.path-stops`, `rb.sym.route-churn-only`, `rb.fault.static_route_blackhole`, links 17, 21 to 25

`loss_single_source` and `loss_one_prefix` never appeared in 404 incidents. `loss_single_dest` appeared in every BGP failure (26 of 26), which it does not list. `loss_widespread` appeared for `wrong_arp_entry` and `bad_flow_rule` every time, and lists neither. `route_churn` (link 17) also omits `bgp_session_failure` (26 of 26).

**Suggested change:** Add `bgp_session_failure` to links 17 and 22, and `wrong_arp_entry` and `bad_flow_rule` to link 25. Leave links 23 and 24 until the code that detects those patterns (`symptoms.py`) has been checked.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 9. ACL drop: which end is to blame?

Affects: `rb.fault.acl_drop`, `rb.sym.ospf-init`, link 2

When OSPF was blocked (12 incidents), the healthy end always sat in Init and the filtering end was always the other one. The runbook does not say this. It also looks the same as a one-way link. In 3 of the 9 forwarding-filter incidents no symptom was found at all.

**Suggested change:** Add "Init at one end: the filter is at the other end", and say how to tell it from a one-way link (for example, a ping across the link still works).

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 10. Routing loops also appear while a link flaps

Affects: `rb.sym.path-loop`, `rb.fault.link_flap`, `rb.fault.routing_loop`, link 20

`path_loop` appeared in 8 of 21 `link_flap` incidents. Link 20 lists only `routing_loop`.

**Suggested change:** Add `link_flap` to link 20, noting that these loops are short and no static route is present.

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 11. LLDP loss was never seen

Affects: `rb.fault.link_down`, `rb.sym.lldp-lost`, link 34

`lldp_lost` appeared in 0 of 404 incidents, including all 22 link-down ones. LLDP covers switch-to-switch links only, so router links never show it.

**Suggested change:** Keep it, with the note "switch-to-switch links only".

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

### 12. MTU: is the faulty end always the smaller one?

Affects: `rb.fault.mtu_mismatch`, `rb.sym.ospf-exstart`, link 1

This is true in the testbed only because it always lowers the MTU. In a real network someone can also raise one end by mistake.

**Suggested change:** Change it to "the end that differs from the link's standard value".

- [x] Agree
- [ ] Keep the current text
- [ ] Something else: ____________________

## Part 2: runbooks

These entries describe the text after the part 1 changes.

### Fault runbooks

#### `rb.fault.link_down`: link down

See part 1, item 11.

- An administrator can take a link down; the other end then loses carrier. Source: "Interface is unable to transfer data on L1, f.e. ethernet is not plugged or interface is ADMIN down." (`impl.linux.link`, Linux 6.8 kernel documentation, Operational States, section 1)
- Routes move to another path. Source: "the router MUST choose the best alternate, and add it to its forwarding database" (`spec.ip.interface-down`, RFC 1812 (Requirements for IP Version 4 Routers), section 5.3.12.3)
- **No source:** The adjacency drops at the same moment, not after the dead interval.
- **No source:** LLDP loses the link in both directions (switch-to-switch links only).
- **No source:** If only carrier loss is visible, blame the peer of the carrier-down end first.
- Listed signals seen in 22 recordings: `link_admin_down` 17, `link_carrier_down` 17, `of_port_event` 5, `lldp_link_lost` 0, `ospf_neighbor_state` 17, `log_ospf_adjchg` 17.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.link_flap`: link flapping

See part 1, item 10.

- Each down event removes the routes over that link. Source: "the router MUST choose the best alternate, and add it to its forwarding database" (`spec.ip.interface-down`, RFC 1812 (Requirements for IP Version 4 Routers), section 5.3.12.3)
- **No source:** "Several times within a minute" as the threshold.
- **No source:** Fix by link dampening.
- **No source:** The neighbour can look Full in a single snapshot.
- Listed signals seen in 21 recordings: `link_flaps` 19, `of_port_event` 2, `ospf_neighbor_state` 19, `log_ospf_adjchg` 19, `lldp_link_lost` 0, `path_loop` 8.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.degraded_link`: degraded link (loss or corruption)

See part 1, item 3.

- Loss is random and per packet. Source: "adds an independent loss probability to the packets outgoing from the chosen network interface" (`impl.tc.netem`, iproute2 6.1.0 manual, tc-netem(8), loss random)
- Damaged frames are counted as receive errors on hardware. Source: "Number of packets received with a CRC error." (`impl.linux.counters`, Linux 6.8 if_link.h, struct rtnl_link_stats64, field descriptions)
- **No source:** Receive errors or drops may rise on the link, but can stay at zero.
- **No source:** Locate by the link that the failing probes share.
- **No source:** Corrupted packets can log an area mismatch with odd or changing area IDs.
- **No source:** Adjacencies stay Full or blip rarely.
- Listed signals seen in 21 recordings: `if_errors` 0, `if_drops` 0, `sw_port_errors` 0, `sw_port_drops` 0, `probe_loss` 21, `log_ospf_area_mismatch` 5.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.unidirectional_link`: unidirectional link

See part 1, item 4.

- One direction can fail alone. Source: "a bidirectional link that stops passing traffic in one direction" (`spec.link.unidirectional`, RFC 5171 (Cisco UDLD), section 1)
- The deaf end times the neighbour out. Source: "Event: InactivityTimer New state: Down" (`spec.ospf.dead-interval`, RFC 2328 (OSPF Version 2), section 10.3)
- The other end falls back to Init. Source: "the neighbor state machine should be executed with the event 1-WayReceived" (`spec.ospf.one-way`, RFC 2328 (OSPF Version 2), section 10.5)
- **No source:** One end's receive rate may drop to zero, but a filter can hide this.
- **No source:** ARP across the link stays unresolved.
- **No source:** LLDP may see the link one way only.
- Listed signals seen in 21 recordings: `lldp_unidirectional` 1, `if_rx_stopped` 0, `sw_port_rx_stopped` 0, `ospf_neighbor_state` 19, `log_ospf_adjchg` 19, `arp_unresolved` 20.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.mtu_mismatch`: MTU mismatch

See part 1, item 12.

- The end with the smaller MTU rejects the database packet. Source: "larger than the router can accept on the receiving interface without fragmentation, the Database Description packet is rejected" (`spec.ospf.dbd-mtu`, RFC 2328 (OSPF Version 2), section 10.6)
- That end logs that the neighbour's MTU is larger. Source: "MTU %u is larger than [%s]'s MTU %u" (`impl.frr.ospf-log-mtu`, FRR 10.2.1 source code, ospfd/ospf_packet.c)
- The adjacency sits in ExStart/Exchange. Source: "The adjacency starts to form when the neighbor is in state ExStart." (`spec.ospf.nsm`, RFC 2328 (OSPF Version 2), section 10.1)
- **No source:** The faulty interface is the one that differs from the link's standard value.
- **No source:** Fix needs "clear ip ospf interface".
- Listed signals seen in 21 recordings: `mtu` 21, `log_ospf_mtu_mismatch` 21, `ospf_neighbor_state` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.vlan_mismatch`: VLAN mismatch on an access or trunk port

- An access port serves one VLAN only. Source: "An access port carries packets on exactly one VLAN" (`impl.ovs.vlan`, Open vSwitch 3.3.9 database manual, ovs-vswitchd.conf.db(5), Port table, VLAN configuration)
- A trunk drops VLANs it does not carry. Source: "Any packet that ingresses on a trunk port tagged with a VLAN that the port does not trunk is dropped." (`impl.ovs.vlan`, Open vSwitch 3.3.9 database manual, ovs-vswitchd.conf.db(5), Port table, VLAN configuration)
- ARP for the hosts then fails. Source: "max number of probes exceeded without success, neighbor validation has ultimately failed" (`impl.iproute2.neigh`, iproute2 6.1.0 manual, ip-neighbour(8), nud STATE)
- **No source:** Other VLANs and other switches are unaffected.
- Listed signals seen in 21 recordings: `mac_vlan_changed` 20, `mac_missing` 0, `arp_unresolved` 21, `probe_loss` 21, `arp_mac_changed` 2.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.l2_loop`: L2 loop / broadcast storm

See part 1, item 5.

- Without a loop-free topology, broadcasts circulate forever. Source: "OVS receives a broadcast packet on eth0 and sends it out on eth1, then the physical switch connected to eth1 sends the packet back on eth0, and so on forever" (`impl.ovs.loop`, Open vSwitch 3.3.9 FAQ, Configuration problems)
- RSTP is what prevents this. Source: "is a network protocol that ensures loop-free topologies" (`impl.ovs.rstp`, Open vSwitch 3.3.9 database manual, ovs-vswitchd.conf.db(5), Bridge table, Rapid Spanning Tree)
- **No source:** Receive traffic on the looped trunks stops or collapses. This is now the main sign.
- **No source:** MAC moves and broadcast or packet-in spikes may appear, but can be missing.
- **No source:** The cause of the collapse is probably a stalled switch datapath. Please confirm this one.
- **No source:** LLDP may report the trunks as one-way or lost.
- Listed signals seen in 17 recordings: `sw_port_rx_stopped` 16, `sw_port_rx_collapse` 12, `mac_move` 0, `packet_in_spike` 0, `sw_port_rate_spike` 0, `if_rate_spike` 0, `probe_loss` 17.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.bad_flow_rule`: bad OpenFlow rule (SDN blackhole)

- A high-priority flow wins. Source: "A higher value will match before a lower one." (`impl.ovs.flows`, Open vSwitch 3.3.9 manual, ovs-ofctl(8), priority=value)
- A flow with no action drops the packet. Source: "If no action is specified, then packets matching the flow are dropped." (`impl.ovs.flows`, Open vSwitch 3.3.9 manual, ovs-ofctl(8), priority=value)
- **No source:** Locate at the bridge holding the flow, on the port towards the victim.
- Listed signals seen in 21 recordings: `flow_added` 21, `probe_loss` 21, `path_stops_at` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.ip_subnet_mismatch`: IP address or subnet mismatch on a router interface or host

See part 1, item 2, 6.

- **No source:** The far end may log "no matching OSPF interface" (only with OSPF debugging on) or a netmask mismatch (broadcast networks only).
- **No source:** A host with a wrong address or mask loses probes, with no OSPF, route or link change.
- **No source:** The interface to blame is the one whose connected route changed, not the end that logs.
- Listed signals seen in 22 recordings: `route_connected_changed` 13, `log_ospf_no_interface` 0, `log_ospf_netmask_mismatch` 0, `ospf_neighbor_state` 13, `probe_loss` 9, `path_stops_at` 9.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.duplicate_ip`: duplicate IP address

- A newer ARP answer replaces the old MAC. Source: "the new hardware address supersedes the old one" (`spec.arp`, RFC 826 (ARP), Packet Reception)
- Two hosts then claim one address. Source: "indicating some other host also thinks it is validly using this address" (`spec.arp.conflict`, RFC 5227 (IPv4 Address Conflict Detection), section 2.4)
- **No source:** The impostor is the station that owns the new MAC.
- **No source:** The owner should re-announce its address after the fix.
- Listed signals seen in 21 recordings: `arp_mac_changed` 21, `probe_loss` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.wrong_arp_entry`: wrong static ARP / neighbour entry

- A permanent entry stays until someone removes it. Source: "the neighbour entry is valid forever and can be only be removed administratively" (`impl.iproute2.neigh`, iproute2 6.1.0 manual, ip-neighbour(8), nud STATE)
- **No source:** Other devices are unaffected.
- Listed signals seen in 21 recordings: `arp_static_entry` 0, `arp_mac_changed` 21, `path_stops_at` 21, `probe_loss` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.ospf_timer_mismatch`: OSPF hello/dead timer mismatch

- Different timers make the router drop the Hello. Source: "Any mismatch causes processing to stop and the packet to be dropped." (`spec.ospf.hello-checks`, RFC 2328 (OSPF Version 2), section 10.5)
- The log shows "expected" and "received". Source: "HelloInterval mismatch on %s (expected %u, but received %u)" (`impl.frr.ospf-log-timers`, FRR 10.2.1 source code, ospfd/ospf_packet.c)
- Timers must match on a link. Source: "This value must be the same for all routers attached to a common network." (`impl.frr.ospf-config`, FRR 10.2.1 user guide, OSPFv2, ip ospf dead-interval)
- **No source:** The faulty end is the one whose own value differs from the network standard.
- Listed signals seen in 21 recordings: `log_ospf_hello_mismatch` 21, `log_ospf_dead_mismatch` 21, `ospf_neighbor_state` 21, `log_ospf_adjchg` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.ospf_area_mismatch`: OSPF area mismatch

See part 1, item 3.

- The area must match the receiving interface. Source: "Match the Area ID of the receiving interface." (`spec.ospf.area`, RFC 2328 (OSPF Version 2), section 8.2)
- FRR logs an invalid area. Source: "ospf_read invalid Area ID" (`impl.frr.ospf-log-area`, FRR 10.2.1 source code, ospfd/ospf_packet.c)
- **No source:** In an all-area-0 network, the faulty end is the one that reports receiving area 0 packets.
- Listed signals seen in 21 recordings: `log_ospf_area_mismatch` 21, `ospf_neighbor_state` 21, `log_ospf_adjchg` 21.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.bgp_session_failure`: BGP session failure

See part 1, item 7.

- A wrong AS gives Bad Peer AS. Source: "then the Error Subcode MUST be set to Bad Peer AS" (`spec.bgp.open`, RFC 4271 (BGP-4), section 6.2)
- OPEN errors send a NOTIFICATION. Source: "MUST be indicated by sending the NOTIFICATION message" (`spec.bgp.open`, RFC 4271 (BGP-4), section 6.2)
- **No source:** A wrong neighbour address leaves the session in Active or Connect.
- **No source:** Routes learned from the peer are withdrawn.
- Listed signals seen in 26 recordings: `bgp_peer_state` 26, `bgp_peer_config` 14, `log_bgp_adjchange` 26, `log_bgp_notification` 12, `log_bgp_bad_open` 0, `bgp_prefixes_rcvd` 0, `route_withdrawn` 26.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.static_route_blackhole`: static-route blackhole

See part 1, item 8.

- A blackhole route drops all traffic. Source: "blackhole route that drops all traffic" (`impl.frr.static`, FRR 10.2.1 user guide, STATIC, ip route)
- Static beats OSPF because its distance is lower (1 against 110). Source: "The lowest Admin Distance is the route selected." (`impl.frr.distance`, FRR 10.2.1 user guide, Zebra, Administrative Distance)
- **No source:** Other prefixes and paths are fine.
- Listed signals seen in 22 recordings: `route_static_added` 0, `route_blackhole` 22, `path_stops_at` 13, `probe_loss` 18.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.routing_loop`: routing loop from conflicting static routes

See part 1, item 10.

- Packets loop until the TTL runs out. Source: "If the TTL is reduced to zero (or less), the packet MUST be discarded" (`spec.ip.ttl-loop`, RFC 1812 (Requirements for IP Version 4 Routers), section 5.3.1)
- Static routes override OSPF. Source: "The lowest Admin Distance is the route selected." (`impl.frr.distance`, FRR 10.2.1 user guide, Zebra, Administrative Distance)
- **No source:** Report both routers and the link between them.
- Listed signals seen in 22 recordings: `path_loop` 18, `route_static_added` 22, `route_nexthop_changed` 0, `probe_loss` 18.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.acl_drop`: ACL / firewall drop

See part 1, item 7, 9.

- A DROP rule discards packets silently. Source: "DROP means to drop the packet on the floor." (`impl.iptables`, iptables 1.8.10 manual, iptables(8), TARGETS)
- With OSPF blocked, the filtering end times the neighbour out. Source: "Event: InactivityTimer New state: Down" (`spec.ospf.dead-interval`, RFC 2328 (OSPF Version 2), section 10.3)
- The other end falls back to Init. Source: "the neighbor state machine should be executed with the event 1-WayReceived" (`spec.ospf.one-way`, RFC 2328 (OSPF Version 2), section 10.5)
- **No source:** BGP sticks in Active with no OPEN error; a Hold Timer Expired notification is possible.
- **No source:** With OSPF blocked, a ping across the link still works; on a one-way link it fails.
- **No source:** The same destinations fail in every probe round.
- Listed signals seen in 21 recordings: `probe_loss` 6, `path_stops_at` 6, `ospf_neighbor_state` 12, `log_ospf_adjchg` 12, `bgp_peer_state` 0, `log_bgp_notification` 0.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.fault.wrong_default_gateway`: wrong host default gateway

See part 1, item 1.

- Off-subnet traffic goes to the default gateway. Source: "the host chooses a "default" gateway and sends the datagram to it" (`spec.host.gateway`, RFC 1122 (Requirements for Internet Hosts), section 3.3.1.2)
- **No source:** Hosts in other subnets also lose this host, and every failing probe has it at one end.
- Listed signals seen in 22 recordings: `probe_loss` 22, `path_stops_at` 22, `arp_unresolved` 0.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.normal`: benign activity that must not raise an incident

- **No source:** Rate spikes with no loss, no adjacency change and no MAC moves are normal.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

### Symptom runbooks

#### `rb.sym.ospf-exstart`: OSPF neighbour stuck in ExStart or Exchange

See part 1, item 12.

- An MTU difference blocks the database exchange. Source: "larger than the router can accept on the receiving interface without fragmentation, the Database Description packet is rejected" (`spec.ospf.dbd-mtu`, RFC 2328 (OSPF Version 2), section 10.6)
- **No source:** "Almost always" an MTU difference.
- **No source:** Duplicate router IDs as a rarer cause.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.ospf-init`: OSPF neighbour stuck in Init

See part 1, item 4, 9.

- Init: we hear the neighbour, but it does not list us. Source: "the router itself did not appear in the neighbor's Hello packet" (`spec.ospf.nsm`, RFC 2328 (OSPF Version 2), section 10.1)
- **No source:** The end in Init is the healthy one.
- **No source:** A ping across the link tells an OSPF filter from a one-way link.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.ospf-down-link-up`: OSPF adjacency lost while the link stays up

See part 1, item 6.

- Mismatched Hellos are dropped. Source: "Any mismatch causes processing to stop and the packet to be dropped." (`spec.ospf.hello-checks`, RFC 2328 (OSPF Version 2), section 10.5)
- The neighbour then times out. Source: "Event: InactivityTimer New state: Down" (`spec.ospf.dead-interval`, RFC 2328 (OSPF Version 2), section 10.3)
- **No source:** The order in which to check causes.
- **No source:** A VLAN change can cut the adjacency.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.ospf-down-link-down`: OSPF adjacency lost together with the interface

- A down interface cannot carry traffic. Source: "Interface is unable to transfer data on L1, f.e. ethernet is not plugged or interface is ADMIN down." (`impl.linux.link`, Linux 6.8 kernel documentation, Operational States, section 1)
- **No source:** Locate by the admin-down end first.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.adjacency-churn`: repeated adjacency up/down and route churn

See part 1, item 3.

- Lost Hellos time the neighbour out. Source: "Event: InactivityTimer New state: Down" (`spec.ospf.dead-interval`, RFC 2328 (OSPF Version 2), section 10.3)
- **No source:** Heavy loss alone causes repeated timeouts.
- **No source:** Odd or changing area IDs in the same period suggest corrupted packets.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.route-churn-only`: routes change on many routers but nothing else is wrong there

See part 1, item 8.

- Routers rebuild their routes after a change. Source: "The routing table is built again from scratch." (`spec.ospf.spf-effects`, RFC 2328 (OSPF Version 2), section 16)
- **No source:** The cause is always at one end of the lost link.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.single-dest-loss`: one destination unreachable from every source

See part 1, item 8.

- **No source:** One failing destination means the fault is near that host, or a BGP session to its network was lost.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.single-source-loss`: one host cannot reach anything off its subnet

See part 1, item 1, 8.

- A host sends off-subnet traffic to its default gateway. Source: "the host chooses a "default" gateway and sends the datagram to it" (`spec.host.gateway`, RFC 1122 (Requirements for Internet Hosts), section 3.3.1.2)
- **No source:** One failing source means check its default gateway first.
- **No source:** A wrong static ARP entry on the host looks the same.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.prefix-loss`: one remote prefix unreachable through one router

See part 1, item 8.

- A blackhole route drops the prefix. Source: "blackhole route that drops all traffic" (`impl.frr.static`, FRR 10.2.1 user guide, STATIC, ip route)
- **No source:** How to tell the three causes apart.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.path-stops`: traceroutes stop at the same router

See part 1, item 1, 8.

- Each hop answers when the TTL runs out. Source: "this router will then respond with an ICMP Time Exceeded Message" (`spec.icmp.traceroute`, RFC 2151 (Internet and TCP/IP Tools), section 3.4)
- **No source:** The fault is at the last hop that answers, or at the host if every failing path shares one host.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.path-loop`: traceroute alternates between two routers

See part 1, item 10.

- Looping packets end when the TTL runs out. Source: "If the TTL is reduced to zero (or less), the packet MUST be discarded" (`spec.ip.ttl-loop`, RFC 1812 (Requirements for IP Version 4 Routers), section 5.3.1)
- **No source:** Conflicting static routes are the usual cause of a lasting loop; a short one can come from a flapping link.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.arp-unresolved`: ARP entries stay incomplete

See part 1, item 4.

- An entry fails after too many unanswered probes. Source: "max number of probes exceeded without success, neighbor validation has ultimately failed" (`impl.iproute2.neigh`, iproute2 6.1.0 manual, ip-neighbour(8), nud STATE)
- **No source:** The list of causes.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.arp-mac-changed`: an ARP entry now maps to a different MAC

- A newer answer replaces the MAC. Source: "the new hardware address supersedes the old one" (`spec.arp`, RFC 826 (ARP), Packet Reception)
- A permanent entry was set by hand. Source: "the neighbour entry is valid forever and can be only be removed administratively" (`impl.iproute2.neigh`, iproute2 6.1.0 manual, ip-neighbour(8), nud STATE)
- **No source:** Seen on several devices means duplicate IP; on one device means a static entry.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.mac-vlan`: a MAC address moved to another VLAN or vanished

- An access port serves one VLAN only. Source: "An access port carries packets on exactly one VLAN" (`impl.ovs.vlan`, Open vSwitch 3.3.9 database manual, ovs-vswitchd.conf.db(5), Port table, VLAN configuration)
- **No source:** A MAC that vanished means a changed tag or trunk list.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.mac-moves`: MAC addresses moving between ports, packet-in spike

See part 1, item 5.

- **No source:** MACs alternating between two ports is the classic loop sign.
- **No source:** After a link goes down, MACs move once to the surviving port.
- **No source:** One MAC moving once can be a duplicate address.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.rx-stopped`: receive traffic stops on one interface

See part 1, item 4.

- One direction can fail alone. Source: "a bidirectional link that stops passing traffic in one direction" (`spec.link.unidirectional`, RFC 5171 (Cisco UDLD), section 1)
- **No source:** Receive traffic at zero means frames are dropped on arrival, but a one-way link does not always show it.
- **No source:** Two or more trunks collapsing means a loop.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.errors`: interface errors and drops with intermittent loss

See part 1, item 3.

- CRC errors are counted on receive. Source: "Number of packets received with a CRC error." (`impl.linux.counters`, Linux 6.8 if_link.h, struct rtnl_link_stats64, field descriptions)
- **No source:** Drops on many ports at once mean a loop or congestion.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.redundant-trunks`: several redundant trunks between two switches disturbed at once

See part 1, item 5.

- RSTP keeps the topology loop-free. Source: "is a network protocol that ensures loop-free topologies" (`impl.ovs.rstp`, Open vSwitch 3.3.9 database manual, ovs-vswitchd.conf.db(5), Bridge table, Rapid Spanning Tree)
- **No source:** Two or more disturbed trunks always mean a loop.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.flow-added`: a new high-priority flow entry

- Higher priority wins. Source: "A higher value will match before a lower one." (`impl.ovs.flows`, Open vSwitch 3.3.9 manual, ovs-ofctl(8), priority=value)
- **No source:** The flow is the cause if probes to its match fail.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.lldp-lost`: controller loses an LLDP link

See part 1, item 11.

- **No source:** All three ways of reading lost LLDP links, and that they cover switch-to-switch links only.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.bgp-active`: BGP peer stuck in Active or Connect

See part 1, item 7.

- Active means waiting for a TCP connection. Source: "trying to acquire a peer by listening for, and accepting, a TCP connection" (`spec.bgp.fsm`, RFC 4271 (BGP-4), section 8.2.2)
- **No source:** No OPEN error is logged in this case; a session that was up can log Hold Timer Expired.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.sym.bgp-notification`: BGP NOTIFICATION logged

See part 1, item 7.

- Bad Peer AS means the AS numbers disagree. Source: "then the Error Subcode MUST be set to Bad Peer AS" (`spec.bgp.open`, RFC 4271 (BGP-4), section 6.2)
- **No source:** The message names the AS received and the AS expected.
- **No source:** The router whose remote-as changed is the location.
- **No source:** Hold Timer Expired points at a filter on TCP 179 or a failed path.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

### General guidance

#### `rb.meta.composite`: two faults at once

- **No source:** Two unrelated groups of evidence may mean two faults.
- **No source:** Diagnose the most specific group first.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

#### `rb.meta.transient`: faults that already cleared

- **No source:** A fault that has already cleared still counts.

- [ ] Correct
- [ ] Correct after this change: ____________________
- [ ] Remove

## Part 3: symptom links

Numbers are incidents that showed the symptom, out of all incidents of that fault. "Also seen for" lists faults with no link that showed the symptom in at least a quarter of their incidents. A symptom can be a side effect, so this is a prompt to think, not proof that a link is missing.

| # | Symptom | Reason given | Linked faults | Also seen for | Part 1 item | OK | Change to |
|---|---|---|---|---|---|---|---|
| 1 | `ospf_exstart` | Hellos pass but database description packets are rejected: an MTU difference on the link; the faulty end is the one that differs from the standard value | mtu_mismatch 21/21 | - | 12 | [ ] | |
| 2 | `ospf_init` | we hear the neighbour but it does not hear us: a one-way link or an OSPF filter, at the other end | unidirectional_link 19/21, acl_drop 12/21 | - | 9 | [ ] | |
| 3 | `ospf_lost_link_up` | adjacency down while the interface stays up: a parameter mismatch, a one-way link, a filter or a VLAN change below the adjacency | ospf_timer_mismatch 21/21, ospf_area_mismatch 21/21, ip_subnet_mismatch 13/22, mtu_mismatch 21/21, unidirectional_link 19/21, acl_drop 12/21, vlan_mismatch 0/21 | - | - | [ ] | |
| 4 | `ospf_lost_link_down` | adjacency lost together with its interface | link_down 17/22, link_flap 18/21 | - | - | [ ] | |
| 5 | `ospf_churn` | the adjacency keeps re-forming | link_flap 19/21, degraded_link 1/21 | - | - | [ ] | |
| 6 | `log_ospf_mtu_mismatch` | OSPF names the MTU difference | mtu_mismatch 21/21 | - | - | [ ] | |
| 7 | `log_ospf_hello_mismatch` | OSPF names the hello interval difference | ospf_timer_mismatch 21/21 | - | - | [ ] | |
| 8 | `log_ospf_dead_mismatch` | OSPF names the dead interval difference | ospf_timer_mismatch 21/21 | - | - | [ ] | |
| 9 | `log_ospf_area_mismatch` | OSPF names the area ID difference; odd or changing area IDs mean corrupted packets on a degraded link | ospf_area_mismatch 21/21, degraded_link 5/21 | - | 3 | [ ] | |
| 10 | `log_ospf_netmask_mismatch` | OSPF names the mask difference (broadcast networks only) | ip_subnet_mismatch 0/22 | - | 6 | [ ] | |
| 11 | `log_ospf_no_interface` | OSPF packets from an address outside the link's subnet (logged only with OSPF debugging on) | ip_subnet_mismatch 0/22 | - | 6 | [ ] | |
| 12 | `bgp_active` | TCP to the peer never completes | bgp_session_failure 14/26, acl_drop 0/21, link_down 0/22 | - | - | [ ] | |
| 13 | `bgp_idle` | session rejected during OPEN | bgp_session_failure 26/26 | - | - | [ ] | |
| 14 | `log_bgp_notification` | NOTIFICATION exchanged: an OPEN error means a configuration difference, Hold Timer Expired means messages stopped arriving | bgp_session_failure 12/26, acl_drop 0/21 | - | 7 | [ ] | |
| 15 | `log_bgp_bad_open` | OPEN carried an unexpected AS | bgp_session_failure 0/26 | - | - | [ ] | |
| 16 | `log_bgp_adjchange` | BGP session went down | bgp_session_failure 26/26, link_down 0/22, acl_drop 0/21 | - | - | [ ] | |
| 17 | `route_churn` | the network reconverged around a failed link, adjacency or BGP session | link_down 17/22, link_flap 19/21, unidirectional_link 19/21, mtu_mismatch 21/21, ospf_timer_mismatch 21/21, ospf_area_mismatch 21/21, ip_subnet_mismatch 13/22, acl_drop 12/21, degraded_link 1/21, bgp_session_failure 26/26 | - | 8 | [ ] | |
| 18 | `static_route` | a static route now overrides the dynamic one | static_route_blackhole 22/22, routing_loop 22/22 | - | - | [ ] | |
| 19 | `connected_changed` | an interface was re-addressed | ip_subnet_mismatch 13/22 | - | - | [ ] | |
| 20 | `path_loop` | packets bounce between two routers; short loops with no static route appear while a link flaps | routing_loop 18/22, link_flap 8/21 | - | 10 | [ ] | |
| 21 | `path_stops` | forwarding ends at one hop, or at a host with a wrong address or gateway | static_route_blackhole 13/22, acl_drop 6/21, wrong_arp_entry 21/21, bad_flow_rule 21/21, link_down 0/22, vlan_mismatch 21/21, wrong_default_gateway 22/22, ip_subnet_mismatch 9/22 | bgp_session_failure 26/26, unidirectional_link 19/21, l2_loop 16/17, routing_loop 16/22, link_flap 7/21 | 1, 2, 8 | [ ] | |
| 22 | `loss_single_dest` | only one destination fails, from every source | bad_flow_rule 0/21, duplicate_ip 0/21, wrong_arp_entry 0/21, vlan_mismatch 0/21, acl_drop 3/21, bgp_session_failure 26/26 | static_route_blackhole 7/22 | 8 | [ ] | |
| 23 | `loss_single_source` | only one source fails | wrong_default_gateway 0/22, vlan_mismatch 0/21, wrong_arp_entry 0/21, duplicate_ip 0/21 | - | 1, 8 | [ ] | |
| 24 | `loss_one_prefix` | all destinations of one prefix fail | static_route_blackhole 0/22, routing_loop 0/22, acl_drop 0/21, vlan_mismatch 0/21 | - | 8 | [ ] | |
| 25 | `loss_widespread` | many sources and destinations fail; if every failing probe shares one host, look at that host | l2_loop 16/17, link_down 0/22, degraded_link 8/21, vlan_mismatch 21/21, link_flap 4/21, wrong_default_gateway 22/22, ip_subnet_mismatch 9/22, wrong_arp_entry 21/21, bad_flow_rule 21/21 | routing_loop 16/22, static_route_blackhole 11/22 | 1, 2, 8 | [ ] | |
| 26 | `arp_unresolved` | the target no longer answers ARP in this broadcast domain, or the link passes frames one way only | vlan_mismatch 21/21, link_down 0/22, wrong_default_gateway 0/22, duplicate_ip 21/21, unidirectional_link 20/21 | l2_loop 16/17 | 4 | [ ] | |
| 27 | `arp_mac_changed` | another MAC now answers for the IP | duplicate_ip 21/21, wrong_arp_entry 0/21 | - | - | [ ] | |
| 28 | `arp_static` | a hand-made permanent neighbour entry | wrong_arp_entry 21/21 | - | - | [ ] | |
| 29 | `mac_vlan` | a host is learned in another VLAN or not at all | vlan_mismatch 20/21 | - | - | [ ] | |
| 30 | `mac_moves` | MACs flip between ports (a loop), or move once to the surviving port after a link went down | l2_loop 0/17, duplicate_ip 0/21, link_down 5/22 | - | 5 | [ ] | |
| 31 | `l2_traffic_anomaly` | packet-in or trunk traffic spikes or collapses | l2_loop 12/17, link_flap 1/21 | vlan_mismatch 9/21 | 5 | [ ] | |
| 32 | `rx_stopped` | an interface stopped receiving (one link only; several redundant trunks at once points at a loop) | unidirectional_link 0/21, link_down 0/22, ospf_timer_mismatch 11/21, acl_drop 0/21, l2_loop 16/17 | bgp_session_failure 26/26, ip_subnet_mismatch 7/22 | 4, 5 | [ ] | |
| 33 | `lldp_oneway` | LLDP sees the link one way only (one link only; several redundant trunks at once points at a loop) | unidirectional_link 1/21 | - | 4 | [ ] | |
| 34 | `lldp_lost` | LLDP lost the link (switch-to-switch links only) | link_down 0/22, link_flap 0/21, unidirectional_link 0/21 | - | 11 | [ ] | |
| 35 | `if_errors` | errors or drops on a link | degraded_link 0/21, l2_loop 0/17 | - | 3 | [ ] | |
| 36 | `link_down_event` | an interface or port went down | link_down 22/22, link_flap 19/21 | - | - | [ ] | |
| 37 | `link_flapping` | repeated down/up | link_flap 21/21 | - | - | [ ] | |
| 38 | `mtu_changed` | an interface MTU changed | mtu_mismatch 21/21 | - | - | [ ] | |
| 39 | `flow_added` | a new high-priority flow | bad_flow_rule 21/21 | - | - | [ ] | |
| 40 | `rate_spike` | traffic rose on some ports | normal 7/20, l2_loop 0/17 | routing_loop 16/22 | - | [ ] | |
| 41 | `redundant_trunks_disturbed` | anomalies on two or more redundant trunks of one switch pair at once: spanning tree stopped blocking, a loop rather than one failed or one-way link | l2_loop 15/17 | - | - | [ ] | |

## Sign-off

- [ ] I checked every entry above, and the corrections are written next to them.

Name and signature: ____________________  Date: ____________
