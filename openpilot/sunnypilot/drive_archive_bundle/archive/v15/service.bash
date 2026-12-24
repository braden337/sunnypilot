#!/usr/bin/env bash
# Called by the sunnypilot manager on the comma.
set -euo pipefail
source_dir="$(cd "$(dirname "$0")" && pwd)"
case "${1:-status}" in
    managed-start)
        sudo tee /run/systemd/system/archive.slice >/dev/null <<'SLICE'
[Unit]
Description=Offroad drive archive resources
[Slice]
MemoryAccounting=yes
MemoryMax=1536M
SLICE
        # Shadow AGNOS's service-wide 128 MiB drop-in for this unit only.
        sudo mkdir -p /run/systemd/system/comma-archive.service.d
        sudo tee /run/systemd/system/comma-archive.service.d/background.conf >/dev/null <<'LIMIT'
[Service]
MemoryMax=1536M
LIMIT
        sudo tee /run/systemd/system/comma-archive.service >/dev/null <<UNIT
[Unit]
Description=Comma 3X private drive archive
[Service]
User=comma
Group=comma
Slice=archive.slice
WorkingDirectory=/data/openpilot
Environment=COMMA_ARCHIVE_MANAGED=1
ExecStart=/bin/bash "$source_dir/start.bash"
ExecStopPost=/usr/local/venv/bin/python -B "$source_dir/power.py"
MemoryAccounting=yes
Restart=on-failure
RestartSec=10
Nice=10
KillMode=control-group
TimeoutStopSec=5
UMask=0077
UNIT
        sudo systemctl daemon-reload
        sudo systemctl stop comma-archive-watch.service 2>/dev/null || true
        sudo systemctl restart comma-archive.service
        ;;
    stop)
        sudo systemctl stop comma-archive.service
        ;;
    status)
        systemctl status comma-archive.service --no-pager
        ;;
    logs)
        journalctl -u comma-archive.service -f
        ;;
    *) echo "Usage: $0 {managed-start|stop|status|logs}" >&2; exit 2 ;;
esac
