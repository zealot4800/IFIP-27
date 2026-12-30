"""The fault lab: breaks an emulated L2/L3 network in a known way and records what that looks like.

  lab         runs commands on the nodes of a lab
  faults      the 18 fault types and the normal class: pick a place, inject, revert
  record      samples the whole lab every few seconds; health checks
  runner      one incident: baseline, injection, recording, label, revert
  plan        the fixed list of incidents that make up the full dataset
  locations   which places are kept for the test incidents
  guards      what keeps a recording of many hours safe
  queue       records the planned incidents, and goes on after a stop or a crash
  status      how far the full dataset is

`python3 -m faultlab --help` lists the commands. ops/labctl.sh calls them with the settings of
each lab.
"""
