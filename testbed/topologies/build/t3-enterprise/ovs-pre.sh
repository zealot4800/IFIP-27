#!/bin/sh
# Create OVS bridges before 'containerlab deploy'.
# OVS_DPTYPE=netdev uses the userspace datapath (no openvswitch kernel module).
set -e
DPTYPE="${OVS_DPTYPE:-system}"
CTRL="${CONTROLLER:-tcp:127.0.0.1:6653}"
ovs-vsctl --may-exist add-br site1 -- set bridge site1 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000c1
ovs-vsctl set-controller site1 "$CTRL"
ovs-vsctl --may-exist add-br site2 -- set bridge site2 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000c2
ovs-vsctl set-controller site2 "$CTRL"
ovs-vsctl --may-exist add-br site3 -- set bridge site3 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000c3
ovs-vsctl set-controller site3 "$CTRL"
ovs-vsctl --may-exist add-br site4 -- set bridge site4 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000c4
ovs-vsctl set-controller site4 "$CTRL"
