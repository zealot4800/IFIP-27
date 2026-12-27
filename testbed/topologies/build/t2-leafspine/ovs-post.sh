#!/bin/sh
# VLAN tags and trunks on OVS ports, after deploy.
set -e
ovs-vsctl set port rack1-leaf1v100 tag=100
ovs-vsctl set port rack1-h11 tag=100
ovs-vsctl set port rack1-h12 tag=100
ovs-vsctl set port rack2-leaf2v100 tag=100
ovs-vsctl set port rack2-h21 tag=100
ovs-vsctl set port rack2-h22 tag=100
ovs-vsctl set port rack3-leaf3v100 tag=100
ovs-vsctl set port rack3-h31 tag=100
ovs-vsctl set port rack3-h32 tag=100
