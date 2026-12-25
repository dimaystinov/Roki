#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
sha256sum --check release.sha256
mkdir -p engine-versions
stage=$(mktemp -d "$PWD/engine-versions/football-1.1.0.XXXXXX")
trap 'if [[ ! -L engine-current || "$(readlink -f engine-current)" != "$stage" ]]; then rm -rf "$stage"; fi' EXIT
tar -xzf football-1.1.0.tar.gz -C "$stage"
patch -d "$stage" -p1 < video-latency.patch
patch -d "$stage" -p1 < fpv-telemetry.patch
linux-env/bin/python -m pip install --no-index --find-links wheels mujoco==3.3.7 numpy==2.2.6 opencv-python-headless==4.12.0.88 av==15.1.0 msgpack==1.2.4
PYTHONPATH="$stage/roki-ng-operator-gui/scripts:$stage/roki-ng" linux-env/bin/python -c 'from arena_player import Match,PlayerPort; from arena_video import HeadStream'
# Reuse an identical installation on repeated requests.
dest="$PWD/engine-versions/$(sha256sum release.sha256 video-latency.patch fpv-telemetry.patch | sha256sum | cut -d" " -f1)"
if [[ ! -d "$dest" ]]; then mv "$stage" "$dest"; fi
ln -sfn "$dest" engine-current.new
mv -Tf engine-current.new engine-current
