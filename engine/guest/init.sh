#!/bin/sh
# The first program that Linux starts: finds the two disks, and goes on from there. The one with Linux and Docker on it is part of the app
# and never changes. What programs write next to it is only in memory, and gone when Linux switches off.
mount -t devtmpfs dev /dev; mount -t proc proc /proc; mount -t sysfs sys /sys
modprobe -a virtio_blk erofs overlay
i=0; while [ ! -b /dev/vdb ] && [ $i -lt 200 ]; do i=$((i + 1)); sleep 0.01; done
busybox mkdir -p /system /memory
mount -t erofs -o ro /dev/vdb /system && mount -t tmpfs memory /memory && busybox mkdir /memory/new /memory/work &&
  mount -t overlay -o lowerdir=/system,upperdir=/memory/new,workdir=/memory/work system /mnt || { echo "can't use the system"; poweroff -f; }
mount --move /dev /mnt/dev; mount --move /proc /mnt/proc; mount --move /sys /mnt/sys
exec switch_root /mnt /sbin/engine
