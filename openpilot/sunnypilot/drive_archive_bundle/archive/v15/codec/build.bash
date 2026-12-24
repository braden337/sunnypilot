#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
python=/usr/local/venv/bin/python
"$python" setup.py
ffmpeg=/usr/local/venv/lib/python3.12/site-packages/ffmpeg/install
clang++ -std=c++20 -O2 -pthread -I. -I"$ffmpeg/include" main.cc visionbuf_ion.cc \
    system/loggerd/encoder/v4l_decoder.cc system/loggerd/encoder/v4l_encoder.cc \
    -L"$ffmpeg/lib" -Wl,-rpath,"$ffmpeg/lib" -lavformat -lavcodec -lavutil -o qcom-codec
