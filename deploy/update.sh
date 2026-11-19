#!/bin/sh
set -eu
cd /home/zapitking/code/clip-engine
git pull
systemctl --user restart clip-*
