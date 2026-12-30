#!/bin/sh
# VLAN tags and trunks on OVS ports, after deploy.
set -e
ovs-vsctl set port acc1-dist1v10 tag=10
ovs-vsctl set port acc1-dist1v20 tag=20
ovs-vsctl set port acc1-acc2 trunks=10,20
ovs-vsctl set port acc1-acc2b trunks=10,20
ovs-vsctl set port acc1-h1 tag=10
ovs-vsctl set port acc1-h2 tag=10
ovs-vsctl set port acc1-h3 tag=20
ovs-vsctl set port acc2-acc1 trunks=10,20
ovs-vsctl set port acc2-acc1b trunks=10,20
ovs-vsctl set port acc2-h4 tag=10
ovs-vsctl set port acc2-h5 tag=20
ovs-vsctl set port acc2-h6 tag=20
ovs-vsctl set port acc3-dist2v30 tag=30
ovs-vsctl set port acc3-dist2v40 tag=40
ovs-vsctl set port acc3-acc4 trunks=30,40
ovs-vsctl set port acc3-acc4b trunks=30,40
ovs-vsctl set port acc3-h7 tag=30
ovs-vsctl set port acc3-h8 tag=30
ovs-vsctl set port acc3-h9 tag=40
ovs-vsctl set port acc4-acc3 trunks=30,40
ovs-vsctl set port acc4-acc3b trunks=30,40
ovs-vsctl set port acc4-h10 tag=30
ovs-vsctl set port acc4-h11 tag=40
ovs-vsctl set port acc4-h12 tag=40
