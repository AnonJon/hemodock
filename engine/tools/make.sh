#!/bin/sh
# Builds everything that the engine is made of, in out: tools/make.sh [VERSION]
set -eu
cd "$(dirname "$0")/.."
[ -f cache/linux-virt.apk ] && [ -f cache/linux-virt-dev.apk ] || python3 -I tools/get.py
python3 -I tools/build.py
(cd host && blood build engine.main --release -o ../out/engine)
codesign -f -s - --entitlements host/vm.entitlements out/engine
# Linux and Docker, packed by Linux itself on an empty disk of its own.
new=cache/setup
rm -rf "$new"
out/engine setup "$new" 2048
tr -d '\r' < "$new/run/setup.log" | sed -n '/^PACKAGES$/,/^END$/p' | sed '1d;$d' > out/packages.txt
grep -a -E 'Docker|SETUP' "$new/run/setup.log" || cat "$new/run/setup.log"
python3 -I tools/origins.py
size=$(sed -n 's/^SETUP OK \([0-9]*\).*/\1/p' "$new/run/setup.log")
[ -n "$size" ] || exit 1
truncate -s "$size" "$new/run/disk.img"
mv "$new/run/disk.img" out/system.img
# Two builds with the same version are different ones.
echo "${1:-0.1.0} $(cat out/engine out/kernel out/start.img out/system.img | shasum | cut -c1-12)" > out/version
