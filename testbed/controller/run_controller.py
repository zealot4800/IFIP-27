#!/usr/bin/env python3
"""Start os-ken with the fault collector app.

os-ken 5.x no longer ships the osken-manager command, so this starts the app
manager directly.

    FAULTLAB_CTRL_LOG=/var/tmp/faultlab/controller.jsonl \
        python3 controller/run_controller.py [--port 6653]
"""
import argparse
import logging
import os
import sys

from os_ken import cfg
from os_ken.base.app_manager import AppManager

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=6653)
    a = ap.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    logging.basicConfig(level=logging.WARNING,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg.CONF(args=["--ofp-tcp-listen-port", str(a.port)], project="os_ken")
    AppManager.run_apps(["os_ken.controller.ofp_handler", "fault_collector"])
