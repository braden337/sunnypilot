#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  start)
    if systemctl is-active --quiet comma-podcast.service; then exit 0; fi
    app="$(cd "$(dirname "$0")" && pwd)"
    sudo -n mkdir -p /run/systemd/system/comma-podcast.service.d
    sudo -n tee /run/systemd/system/comma-podcast.service.d/background.conf >/dev/null <<'LIMIT'
[Service]
MemoryMax=768M
LIMIT
    sudo -n tee /run/systemd/system/podcast.slice >/dev/null <<'SLICE'
[Slice]
MemoryMax=768M
SLICE
    sudo -n tee /run/systemd/system/comma-podcast.service >/dev/null <<UNIT
[Service]
User=comma
Group=comma
Slice=podcast.slice
WorkingDirectory=/data/comma-podcast
ExecStart=/usr/local/venv/bin/python -B "$app/server.py"
Restart=on-failure
RestartSec=5
KillMode=control-group
TimeoutStopSec=3
Nice=15
UMask=0077
UNIT
    sudo -n systemctl daemon-reload
    sudo -n systemctl start comma-podcast.service
    ;;
  stop)
    if systemctl is-active --quiet comma-podcast.service || systemctl is-failed --quiet comma-podcast.service; then
      sudo -n systemctl stop comma-podcast.service
    fi
    ;;
  *) exit 2 ;;
esac
