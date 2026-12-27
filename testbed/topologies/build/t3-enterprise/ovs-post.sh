#!/bin/sh
# VLAN tags and trunks on OVS ports, after deploy.
set -e
ovs-vsctl set port site1-r1v201 tag=201
ovs-vsctl set port site1-s1h1 tag=201
ovs-vsctl set port site1-s1h2 tag=201
ovs-vsctl set port site2-r4v202 tag=202
ovs-vsctl set port site2-s2h1 tag=202
ovs-vsctl set port site2-s2h2 tag=202
ovs-vsctl set port site3-r7v203 tag=203
ovs-vsctl set port site3-s3h1 tag=203
ovs-vsctl set port site3-s3h2 tag=203
ovs-vsctl set port site4-r10v204 tag=204
ovs-vsctl set port site4-s4h1 tag=204
ovs-vsctl set port site4-s4h2 tag=204
