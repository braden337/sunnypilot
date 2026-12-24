#!/usr/bin/env bash
set -euo pipefail
root="${COMMA_ARCHIVE_ROOT:-/data/comma-archive}"
source_dir="$(cd "$(dirname "$0")" && pwd)"
export COMMA_ARCHIVE_ROOT="$root"
export PATH="$root/bin:$PATH"
export PYTHONPATH="$root/deps:/data/openpilot"
export COMMA_V05_PYTHON=/usr/local/venv/bin/python
umask 077
bash "$source_dir/prepare.bash"
export COMMA_ARCHIVE_CODEC="$root/runtime/qcom-codec"
cd /data/openpilot
client_args=()
if [[ -f "$root/state/client.json" ]]; then
    client_args=(--client "$root/state/client.json")
fi
exec /usr/local/venv/bin/python -B -u "$source_dir/server.py" \
    --host comma@127.0.0.1 --state-dir "$root/state" "${client_args[@]}" --no-open "$@"
