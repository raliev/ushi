#!/bin/bash
# Build the Linux app (x64, glibc 2.31+, e.g. Ubuntu 20.04+): app/dist/ushi-<version>-x86_64.AppImage
# Needs uv, Node 18+ and curl. Built on Ubuntu 22.04 in CI (.github/workflows/build-linux.yml).
#
#   packaging/build_app_linux.sh                  # CPU only; each model is downloaded on first use
#   GPU=1 packaging/build_app_linux.sh            # + cuBLAS for Whisper on NVIDIA GPUs (+0.6 GB)
#   MODELS=core packaging/build_app_linux.sh      # bundle models (see fetch_models.py)
#   REBUILD_PYTHON=1 packaging/build_app_linux.sh # after changing packaging/requirements-linux.txt
#
# On Linux the app transcribes the microphone, audio / video files and the Batch queue, and does
# Beautify, Summary, Facts and chat. There are no global hotkeys, screenshots, auto frames of the
# screen or app-audio capture yet (the macOS / Windows helpers have no Linux counterpart).
# The microphone goes through PortAudio: sudo apt install libportaudio2 (most desktops have it).
set -euo pipefail
cd "$(dirname "$0")/.."
MODELS="${MODELS:-none}"
GPU="${GPU:-0}"
PY_VERSION="${PY_VERSION:-3.12.13}"
PYDIR=build/python-linux
PY="$PYDIR/bin/python3"

# 1. Python runtime: relocatable python-build-standalone CPython + dependencies
if [[ "${REBUILD_PYTHON:-0}" == 1 || ! -x $PY ]]; then
  uv python install "cpython-$PY_VERSION-linux-x86_64-gnu"
  SRC="$(uv python find --managed-python "cpython-$PY_VERSION-linux-x86_64-gnu")"
  SRC="$(cd "$(dirname "$SRC")/.." && pwd -P)"
  rm -rf "$PYDIR"
  mkdir -p build
  cp -R "$SRC" "$PYDIR"
  rm -f "$PYDIR"/lib/python3.*/EXTERNALLY-MANAGED
  uv pip install --python "$PY" --link-mode copy torch torchaudio torchvision \
    --index-url https://download.pytorch.org/whl/cpu
  uv pip install --python "$PY" --link-mode copy -r packaging/requirements-linux.txt \
    --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
  # Drop what the app never uses (headers, tests, Tk, docs)
  SP="$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
  rm -rf "$PYDIR/include" "$PYDIR/share" \
         "$PYDIR"/lib/python3.*/{test,idlelib,tkinter,turtledemo,ensurepip} \
         "$PYDIR"/lib/libtcl* "$PYDIR"/lib/libtk* "$PYDIR"/lib/tcl* "$PYDIR"/lib/tk* \
         "$SP"/torch/include "$SP"/torch/share/cmake
  # Static ffmpeg from imageio-ffmpeg, under a name main.py finds on PATH (extra-bin, see app/main.js)
  mkdir -p "$PYDIR/extra-bin"
  cp "$(ls "$SP"/imageio_ffmpeg/binaries/ffmpeg-* | head -1)" "$PYDIR/extra-bin/ffmpeg"
  chmod +x "$PYDIR/extra-bin/ffmpeg"
  "$PY" -m compileall -q -j 0 "$SP" >/dev/null || true
fi
# yt-dlp changes every few weeks: bring a cached runtime up to the version required too
uv pip install --python "$PY" --link-mode copy "$(grep -E '^yt-dlp' packaging/requirements-linux.txt)"
if [[ "$GPU" == 1 ]]; then
  uv pip install --python "$PY" --link-mode copy nvidia-cublas-cu12
else
  uv pip uninstall --python "$PY" nvidia-cublas-cu12 2>/dev/null || true
fi
# sounddevice needs the system's libportaudio2 (not on a CI runner): import it by name only
"$PY" -c "import faster_whisper, onnx_asr, easyocr, torch, speechbrain, transformers, fastapi, uvicorn, cv2, silero_vad, yt_dlp, openai; print('python ok:', torch.__version__)"
rm -rf build/app-python
cp -R "$PYDIR" build/app-python

# 2. Models (default none: downloaded on first use; Silero VAD comes with the silero-vad package)
rm -rf build/models
if [[ "$MODELS" == none ]]; then
  mkdir -p build/models
else
  "$PY" packaging/fetch_models.py --set "$MODELS"
  cp -R "build/models-$MODELS" build/models
fi

# 3. App sources (no native helpers on Linux)
STAGE=build/stage/voice-rec
rm -rf build/stage && mkdir -p "$STAGE"
cp ./*.py "$STAGE"/
cp -R web templates "$STAGE"/
find "$STAGE" -name __pycache__ -prune -exec rm -rf {} +
"$PY" -m compileall -q "$STAGE" >/dev/null

# 4. Electron
[[ -f app/build/icon.png ]] || "$PY" packaging/make_icon.py
cd app
npm install --no-audit --no-fund
SUFFIX=""
[[ "$GPU" == 1 ]] && SUFFIX="$SUFFIX-gpu"
[[ "$MODELS" != none ]] && SUFFIX="$SUFFIX-$MODELS-models"
rm -rf dist/linux-unpacked
npx electron-builder --linux AppImage --x64 --publish never \
  "-c.linux.artifactName=\${productName}-\${version}-\${arch}$SUFFIX.\${ext}"
ls -lh dist/*.AppImage
