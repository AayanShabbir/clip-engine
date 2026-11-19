#!/bin/sh
set -eu
mkdir -p ~/.config/systemd/user
cp "$(dirname "$0")"/clip-*.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now clip-worker clip-publisher clip-live clip-uploader
