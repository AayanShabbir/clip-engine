#!/bin/bash
set -euo pipefail
cd /home/zapitking/code/clip-engine
git pull
systemctl --user daemon-reload || true
systemctl --user restart clip-live clip-worker clip-publisher clip-watchdog clip-uploader || true
