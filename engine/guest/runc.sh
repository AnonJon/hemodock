#!/bin/sh
# Docker starts containers and the steps of builds through this, which is there as `runc` and as `crun`. It adds a way to Rosetta's daemon,
# which keeps the translations of programs for Intel, because Docker has no setting for that. And it leaves out that each container gets a
# clock of its own, which Docker never sets to another time: crun 1.31 then gives a container with `--pid=host` processes of its own as well.
# All else is left to the real one.
rosetta='s|{"destination":"/dev","type":"tmpfs"[^}]*}|&,{"destination":"/dev/rosetta","type":"bind","source":"/run/rosetta-door","options":["bind","ro","nosuid","nodev","noexec"]}|'
[ -d /run/rosetta ] || rosetta=
last=; for a; do
  [ "$last" = --bundle ] && [ -f "$a/config.json" ] && sed -i -e 's|{"type":"time"},||; s|,{"type":"time"}||' -e "$rosetta" "$a/config.json"
  last=$a
done
exec "/usr/bin/${0##*/}" "$@"
