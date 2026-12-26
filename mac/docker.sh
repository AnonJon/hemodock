#!/bin/sh
# Gets the docker command that the app brings along, from Docker's own site:
#
#   mac/docker.sh FILE     # leaves it at FILE
#
# Docker doesn't sign it, so the one that was looked at is known by its checksum, and any other is refused. To take a newer one, change
# both lines. What was downloaded stays in mac/cache.
set -eu

version=29.10.2
sum=d014808f55a299eb8f61c8c13c47fc673bf8092a92ff87c48b33dc975fe895f6

to=$1
cache=$(cd "$(dirname "$0")" && pwd)/cache
kept=$cache/docker-$version.tgz
fits() { [ "$(shasum -a 256 "$1" | cut -d' ' -f1)" = "$sum" ]; }

if ! { [ -f "$kept" ] && fits "$kept"; }; then
    mkdir -p "$cache"
    curl -fsSL --proto '=https' --retry 2 --connect-timeout 20 -o "$kept.new" "https://download.docker.com/mac/static/stable/aarch64/docker-$version.tgz"
    fits "$kept.new" || { rm -f "$kept.new"; echo "The docker command isn't the one that it should be." >&2; exit 1; }
    mv "$kept.new" "$kept"
fi
tar xzOf "$kept" docker/docker > "$to"
chmod 755 "$to"
