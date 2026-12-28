#!/usr/bin/env bash
# Run on demand inside the Podcast cgroup.
set -euo pipefail
runtime="$1"
mkdir -p "$runtime/bin"
find "$runtime" -maxdepth 1 -type d -name ".install.*" -exec rm -rf {} +
work="$(mktemp -d "$runtime/.install.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT

if [[ ! -x "$runtime/bin/node" ]]; then
    asset=node-v24.13.0-linux-arm64
    curl -fsSL --retry 2 "https://nodejs.org/dist/v24.13.0/$asset.tar.xz" -o "$work/node.tar.xz"
    (cd "$work"; sha256sum -c <<< 'aa881151bd0f9f154a0424dd60a72e9ce10672619121658c278a24327ef46831  node.tar.xz')
    XZ_OPT=-T1 tar -xf "$work/node.tar.xz" -C "$work" "$asset/bin/node"
    install -m 700 "$work/$asset/bin/node" "$runtime/bin/node"
fi

if [[ ! -x "$runtime/bin/ffmpeg" || ! -x "$runtime/bin/ffprobe" ]]; then
    release=autobuild-2026-12-23-12-40
    asset=ffmpeg-n9.1-56-ge31618adba-linuxarm64-gpl-9.1
    curl -fsSL --retry 2 "https://github.com/BtbN/FFmpeg-Builds/releases/download/$release/$asset.tar.xz" -o "$work/ffmpeg.tar.xz"
    (cd "$work"; sha256sum -c <<< 'd2dbeeb3c7011ed9a5628e97e02dc49589d3ce5ccb167279652c25b42f7f9f41  ffmpeg.tar.xz')
    XZ_OPT=-T1 tar -xf "$work/ffmpeg.tar.xz" -C "$work" "$asset/bin/ffmpeg" "$asset/bin/ffprobe"
    install -m 700 "$work/$asset/bin/ffmpeg" "$work/$asset/bin/ffprobe" "$runtime/bin"
fi

version=2026.12.12
if [[ ! -d "$runtime/yt-dlp-$version" ]]; then
    /usr/local/venv/bin/python -m pip install --disable-pip-version-check --no-cache-dir \
        --target "$work/deps" "yt-dlp[default]==$version"
    mv "$work/deps" "$runtime/yt-dlp-$version"
fi
