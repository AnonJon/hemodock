#!/bin/sh
# Gets the docker command that the app brings along, with compose and buildx, from Docker's own site and its pages on GitHub:
#
#   mac/docker.sh FOLDER     # leaves docker, cli-plugins/docker-compose and cli-plugins/docker-buildx there
#
# Each one that was looked at is known by its checksum, and any other is refused. To take a newer one, change its version and its checksum.
# What was downloaded stays in mac/cache.
set -eu

docker=29.10.2
docker_sum=d014808f55a299eb8f61c8c13c47fc673bf8092a92ff87c48b33dc975fe895f6
compose=5.8.1
compose_sum=775ddf9cfad37b21a29dd83707481d3806c2a83ed2139bc5f19543857d341d81
buildx=0.39.1
buildx_sum=7a7f10602f0826d36b046e8db012b4cbfaa4ba56f9d2a5d374fe5bb7ae864fc4

to=$1
cache=$(cd "$(dirname "$0")" && pwd)/cache
fits() { [ "$(shasum -a 256 "$1" | cut -d' ' -f1)" = "$2" ]; }

# Leaves what's at address $3 as $1 in the cache, when it has the checksum $2.
get() {
    if [ -f "$cache/$1" ] && fits "$cache/$1" "$2"; then return; fi
    mkdir -p "$cache"
    curl -fsSL --proto '=https' --retry 2 --connect-timeout 20 -o "$cache/$1.new" "$3"
    fits "$cache/$1.new" "$2" || { rm -f "$cache/$1.new"; echo "$1 isn't the one that it should be." >&2; exit 1; }
    mv "$cache/$1.new" "$cache/$1"
}

get "docker-$docker.tgz" $docker_sum "https://download.docker.com/mac/static/stable/aarch64/docker-$docker.tgz"
get "compose-$compose" $compose_sum "https://github.com/docker/compose/releases/download/v$compose/docker-compose-darwin-aarch64"
get "buildx-$buildx" $buildx_sum "https://github.com/docker/buildx/releases/download/v$buildx/buildx-v$buildx.darwin-arm64"
mkdir -p "$to/cli-plugins"
tar xzOf "$cache/docker-$docker.tgz" docker/docker > "$to/docker"
cp "$cache/compose-$compose" "$to/cli-plugins/docker-compose"
cp "$cache/buildx-$buildx" "$to/cli-plugins/docker-buildx"
chmod 755 "$to/docker" "$to/cli-plugins/docker-compose" "$to/cli-plugins/docker-buildx"
