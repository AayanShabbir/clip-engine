#!/bin/bash
set -euo pipefail
ROOT="${CLIP_ENGINE_ROOT:-/home/zapitking/code/clip-engine}"
cd "$ROOT"
git pull
systemctl --user daemon-reload || true
systemctl --user restart clip-live clip-worker clip-publisher clip-watchdog.timer || true
