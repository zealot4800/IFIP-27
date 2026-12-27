#!/bin/sh
# Create OVS bridges before 'containerlab deploy'.
# OVS_DPTYPE=netdev uses the userspace datapath (no openvswitch kernel module).
set -e
DPTYPE="${OVS_DPTYPE:-system}"
CTRL="${CONTROLLER:-tcp:127.0.0.1:6653}"
ovs-vsctl --may-exist add-br acc1 -- set bridge acc1 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000a1
ovs-vsctl set-controller acc1 "$CTRL"
ovs-vsctl --may-exist add-br acc2 -- set bridge acc2 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000a2
ovs-vsctl set-controller acc2 "$CTRL"
ovs-vsctl --may-exist add-br acc3 -- set bridge acc3 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000a3
ovs-vsctl set-controller acc3 "$CTRL"
ovs-vsctl --may-exist add-br acc4 -- set bridge acc4 datapath_type="$DPTYPE" protocols=OpenFlow13 fail_mode=secure rstp_enable=true other-config:datapath-id=00000000000000a4
ovs-vsctl set-controller acc4 "$CTRL"
