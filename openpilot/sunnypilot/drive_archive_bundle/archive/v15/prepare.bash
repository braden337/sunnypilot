#!/usr/bin/env bash
# Called inside the managed service, under the same offroad lifecycle.
set -euo pipefail
source_dir="$(cd "$(dirname "$0")" && pwd)"
root="${COMMA_ARCHIVE_ROOT:-/data/comma-archive}"
python=/usr/local/venv/bin/python
umask 077
mkdir -p "$root"/{bin,deps,runtime}
exec 9>"$root/runtime/prepare.lock"
flock -x 9
work="$(mktemp -d "$root/runtime/build.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT

if [[ ! -x "$root/bin/ffmpeg" || ! -x "$root/bin/ffprobe" ]]; then
    release=autobuild-2026-12-23-12-40
    asset=ffmpeg-n9.1-56-ge31618adba-linuxarm64-gpl-9.1
    curl --fail --location --silent --show-error --retry 2 \
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/$release/$asset.tar.xz" \
        -o "$work/ffmpeg.tar.xz"
    (
        cd "$work"
        sha256sum -c <<< "d2dbeeb3c7011ed9a5628e97e02dc49589d3ce5ccb167279652c25b42f7f9f41  ffmpeg.tar.xz"
        tar -xf ffmpeg.tar.xz "$asset/bin/ffmpeg" "$asset/bin/ffprobe"
    )
    install -m 700 "$work/$asset/bin/ffmpeg" "$work/$asset/bin/ffprobe" "$root/bin"
fi

if ! PYTHONPATH="$root/deps" "$python" -c 'import PIL, google.auth.transport.requests, google.oauth2.credentials, tzfpy'; then
    "$python" -m pip install --disable-pip-version-check --no-input --upgrade \
        --target "$root/deps" 'Pillow==13.0.0' 'google-auth[requests]==2.63.7' 'tzfpy==2.2.0'
fi

# Rebuild when the adapter sources or linked AGNOS FFmpeg libraries change.
codec_key="$(
  (
    cd "$source_dir/codec"
    tar -cf - build.bash setup.py main.cc upstream
    "$python" -c 'from importlib.metadata import version; print(version("comma-deps-ffmpeg"))' 2>/dev/null ||
        stat -Lc '%i %s %Y' /usr/local/venv/lib/python3.12/site-packages/ffmpeg/install/lib/libavcodec.so
  ) | sha256sum | cut -d' ' -f1
)"
if [[ ! -x "$root/runtime/qcom-codec" || "$(cat "$root/runtime/codec-key" 2>/dev/null || true)" != "$codec_key" ]]; then
    cp -R "$source_dir/codec" "$work/codec"
    bash "$work/codec/build.bash"
    mv "$work/codec/qcom-codec" "$root/runtime/qcom-codec"
    printf '%s\n' "$codec_key" > "$root/runtime/codec-key"
fi
