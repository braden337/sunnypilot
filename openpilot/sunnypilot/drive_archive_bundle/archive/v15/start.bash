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
if [[ "${COMMA_ARCHIVE_SERVER:-}" == sveltekit ]]; then
    if [[ "$#" != 0 ]]; then
        echo "Set HOST and PORT for the SvelteKit server." >&2
        exit 2
    fi
    export COMMA_ARCHIVE_WORKER="$source_dir/worker.py"
    export COMMA_ARCHIVE_PYTHON=/usr/local/venv/bin/python
    export PORT="${PORT:-8790}" HOST="${HOST:-0.0.0.0}"
    exec node "$source_dir/frontend/build-node/index.js"
fi
exec /usr/local/venv/bin/python -B -u "$source_dir/server.py" \
    --host comma@127.0.0.1 --state-dir "$root/state" --no-open "$@"
