#!/bin/sh
# Runs once for each version of the app, in the virtual computer, and packs Linux and Docker into one file, which comes out on the disk. All
# packages come from Alpine's own site, and apk checks their signatures.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
mount -t proc proc /proc; mount -t sysfs sys /sys; mount -t devtmpfs dev /dev
fail() { echo "SETUP FAILED: $1"; sync; poweroff -f; }
modprobe -a virtio_blk virtio_net af_packet virtio_rng 2>&1
ip link set lo up; ip link set eth0 up
udhcpc -i eth0 -n -q -t 20 -T 1 >/dev/null || fail "no network"
apk add -q --no-progress erofs-utils || fail "no packages"
mkdir -p /mnt/etc/apk /mnt/proc /mnt/dev /mnt/sys /mnt/data /mnt/var/lib/docker
cp -r /etc/apk/keys /etc/apk/repositories /mnt/etc/apk/
mount -t proc proc /mnt/proc; mount --bind /dev /mnt/dev
apk add -q --no-progress --no-cache --root /mnt --initdb alpine-baselayout busybox musl-utils ca-certificates-bundle docker-engine iptables socat dnsmasq busybox-extras crun e2fsprogs e2fsprogs-extra || fail "can't install Docker"
chroot /mnt dockerd --version
# What's in there, whose it is and under which licence, for whoever gets the app.
echo "PACKAGES"; { apk list -I --root /mnt; apk list linux-virt; } 2>/dev/null | sed 's/ \[installed\]//' | sort; echo "END"
umount /mnt/proc /mnt/dev
mkdir -p /mnt/lib/modules; cp -r /lib/modules/* /mnt/lib/modules/
for f in engine tidy port woke told address; do cp /$f.sh /mnt/sbin/$f; chmod 755 /mnt/sbin/$f; done
mkdir -p /mnt/usr/local/bin; for f in runc crun; do cp /runc.sh /mnt/usr/local/bin/$f; chmod 755 /mnt/usr/local/bin/$f; done
# The module for the Mac's folders. What builds it stays in memory, and is gone afterwards.
apk add -q --no-progress --force-non-repository gcc make musl-dev /linux-virt-dev.apk || fail "can't get what builds the module"
mkdir /module; cp /mac.c /module/; echo 'obj-m := mac.o' > /module/Makefile
make -s -C /usr/src/linux-headers-* M=/module modules > /module/log 2>&1 || { tail -20 /module/log; fail "can't build the module"; }
gcc -O2 -Wall -Wextra -Werror -s -o /mnt/sbin/mac /call.c || fail "can't build the way to the Mac"
strip -g /module/mac.ko; cp /module/mac.ko /mnt/lib/modules/
rm -rf /mnt/var/cache/apk/*
# Packed like this it's less than half as big, and Linux starts from it just as fast.
mkfs.erofs --quiet -zlz4hc,9 -C65536 -T0 /system.img /mnt || fail "can't pack it"
cat /system.img > /dev/vda && sync && echo "SETUP OK $(stat -c %s /system.img)"
poweroff -f
