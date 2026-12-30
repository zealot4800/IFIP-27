#!/bin/sh
# Create OVS bridges before 'containerlab deploy'.
# OVS_DPTYPE=netdev uses the userspace datapath (no openvswitch kernel module).
set -e
DPTYPE="${OVS_DPTYPE:-system}"
CTRL="${CONTROLLER:-tcp:127.0.0.1:6653}"
ovs-vsctl --may-exist add-br rack1 -- set bridge rack1 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000b1
ovs-vsctl set-controller rack1 "$CTRL"
ovs-vsctl --may-exist add-br rack2 -- set bridge rack2 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000b2
ovs-vsctl set-controller rack2 "$CTRL"
ovs-vsctl --may-exist add-br rack3 -- set bridge rack3 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000b3
ovs-vsctl set-controller rack3 "$CTRL"
