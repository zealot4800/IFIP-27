#!/bin/bash
# Install the two unit templates for this testbed folder. Starts nothing.
#   sudo ops/install-units.sh
set -euo pipefail
TESTBED="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
mkdir -p /etc/faultlab
printf 'TESTBED=%s\n' "$TESTBED" > /etc/faultlab/faultlab.env
[ -n "${PYTHON:-}" ] && printf 'PYTHON=%s\n' "$PYTHON" >> /etc/faultlab/faultlab.env
install -m 644 "$TESTBED/ops/systemd/faultlab-ctrl@.service" /etc/systemd/system/
install -m 644 "$TESTBED/ops/systemd/faultlab-queue@.service" /etc/systemd/system/
systemctl daemon-reload
echo "installed faultlab-ctrl@ and faultlab-queue@ for $TESTBED"
cat /etc/faultlab/faultlab.env
