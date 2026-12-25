#!/bin/sh
# Runs Docker, and nothing else. The Mac talks to it through six doors that only this virtual computer and its owner have:
# 2375 leads to Docker, a knock on 1024 switches everything off, one on 1025
# gives deleted disk space back, 1026 leads to the containers' ports, at 1027 the Mac tells what changed in its folders, and a knock on
# 1030 says that it slept.
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root
say() { echo "[$(cut -d' ' -f1 /proc/uptime)] $1"; }
# Every container that starts or ends waits for this a few times, so it had better be quick.
echo 1 > /sys/kernel/rcu_expedited
echo 0 > /sys/module/rcutree/parameters/jiffies_till_first_fqs; echo 1 > /sys/module/rcutree/parameters/jiffies_till_next_fqs
mount -t cgroup2 cgroup2 /sys/fs/cgroup
mount -t tmpfs -o mode=755 run /run; mount -t tmpfs tmp /tmp
modprobe -a ext4 virtio_rng
# A new disk is all zeros. Only then it's formatted, which needs random numbers: without the Mac's, Linux waits 4 seconds for its own. One with anything on it never is, not even when it can't be used.
# A disk that can't be read isn't a new one either.
if [ "$(head -c 1048576 /dev/vda | wc -c)" = 1048576 ] && [ "$(head -c 1048576 /dev/vda | tr -d '\0' | head -c 1 | wc -c)" = 0 ]; then
  say "new disk"; mkfs.ext4 -q -m 0 -L hemodock -E nodiscard,lazy_itable_init=1,lazy_journal_init=1 /dev/vda
fi
# If the Mac or Linux crashes, about the last second is lost, and not the last five or more. And Linux doesn't busy itself with filling the
# unused part of a new disk with zeros.
mount -t ext4 -o noatime,commit=1,noinit_itable /dev/vda /data || { say "can't use the disk"; poweroff -f; }
mkdir -p /data/docker /var/lib/docker; mount --bind /data/docker /var/lib/docker
# Docker makes a folder here for a path that isn't one of the Mac's. In these places it stays, and isn't only in memory.
for d in opt srv home mnt media; do
  mkdir -p /$d /data/linux/$d; [ "$(ls -A /$d)" ] || mount --bind /data/linux/$d /$d
done
echo 100 > /proc/sys/vm/dirty_writeback_centisecs; echo 100 > /proc/sys/vm/dirty_expire_centisecs
ln -s /proc/self/fd /dev/fd; ln -s fd/0 /dev/stdin; ln -s fd/1 /dev/stdout; ln -s fd/2 /dev/stderr # `docker update` needs them
mkdir -p /dev/pts /dev/shm /dev/mqueue; mount -t devpts devpts /dev/pts; mount -t tmpfs shm /dev/shm; mount -t mqueue mqueue /dev/mqueue
hostname hemodock
# The Mac's folders are at the same places here as there, so that Docker finds what it's told to. `mac.m` and `rules.blood` name them too.
# But not the engine's own, with the disk of this Linux in it. If that can't be hidden, there are none of the Mac's folders at all.
macs="/Users /Volumes /private/tmp /private/var/folders /tmp /var/folders" own=$(sed -n 's/.* hide=//p' /proc/cmdline)
if modprobe virtiofs && insmod /lib/modules/mac.ko && mkdir -p /mac && mount -t virtiofs mac /mac; then
  for p in $macs; do mkdir -p $p; mount --bind /mac/${p##*/} $p; done
  # Big files are read in bigger pieces than usual.
  echo 2048 > /sys/class/bdi/$(mountpoint -d /mac)/read_ahead_kb
  echo "h$own" > /dev/mac
  if ls "$own" >/dev/null 2>&1; then say "can't hide the engine's folder"; for p in $macs /mac; do umount $p; done; fi
else
  say "can't use the Mac's folders"
fi
modprobe -a virtio_net af_packet vmw_vsock_virtio_transport virtio_balloon overlay br_netfilter nf_conntrack
ip link set lo up; ip link set eth0 up
echo 1 > /proc/sys/net/ipv4/ip_forward
# Linux is careful by itself, and lets a program open only 4,096 files, for example. Containers have the same limits, and databases, programs that
# watch many files, and Docker's own way to UDP ports need more. Nothing here takes memory before it's used.
ulimit -Hn 1048576; ulimit -Sn 20480; ulimit -u unlimited; ulimit -l unlimited
for l in fs/file-max=9223372036854775807 fs/inotify/max_user_watches=1048576 fs/inotify/max_user_instances=65536 vm/max_map_count=1048576 vm/overcommit_memory=1; do
  echo ${l#*=} > /proc/sys/${l%=*} || say "can't raise ${l%=*}"
done
# Linux remembers each connection for two minutes. With little memory it has room for only 8,192, and then drops new ones.
echo 65536 > /proc/sys/net/netfilter/nf_conntrack_buckets; echo 262144 > /proc/sys/net/netfilter/nf_conntrack_max
# For containers the Mac is at `mac`, and so are the names of all other computers. Only the Mac may come in, and nobody by way of it.
# Many also call their network's first address, 172.17.0.1, to reach what others publish. That's the Mac as well, except for ports
# that a program in Linux has, which are marked with 77.
mac=192.168.65.254
ip addr add $mac/32 dev lo; echo 1 > /proc/sys/net/ipv4/conf/eth0/route_localnet; echo 2 > /proc/sys/net/ipv6/conf/eth0/accept_ra
iptables-restore -n <<RULES
*mangle
:MAC - [0:0]
-A PREROUTING -i eth0 -m conntrack --ctstate NEW -j MAC
-A PREROUTING ! -i eth0 -p tcp -m addrtype --dst-type LOCAL -m socket --nowildcard -j MARK --set-mark 77
COMMIT
*nat
:MAC - [0:0]
-A PREROUTING -d $mac -p tcp ! --dport 53 -j DNAT --to-destination $mac:45354
-A OUTPUT -d $mac -p tcp ! --dport 53 -j DNAT --to-destination $mac:45354
-A PREROUTING -j MAC
-A PREROUTING ! -i eth0 -p tcp ! --dport 53 -m addrtype --dst-type LOCAL -m mark ! --mark 77 -j DNAT --to-destination $mac:45354
COMMIT
RULES
tcpsvd -c 4000 -b 128 $mac 45354 /sbin/mac 2>/dev/null &
# When the address changes later on, the Mac and the rules have to follow.
for w in bound renew; do mkdir -p /etc/udhcpc/post-$w; ln -sf /sbin/address /etc/udhcpc/post-$w/address; done
udhcpc -i eth0 -b -S >/dev/null 2>&1 &

# Programs for Intel go through Rosetta, if the Mac has it. F opens it right here, so containers don't need to have it themselves.
if modprobe -a virtiofs binfmt_misc && mkdir -p /run/rosetta && mount -t virtiofs -o ro rosetta /run/rosetta 2>/dev/null; then
  mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
  echo ':rosetta:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\x3e\x00:\xff\xff\xff\xff\xff\xfe\xfe\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/run/rosetta/rosetta:F' > /proc/sys/fs/binfmt_misc/register
  # Its daemon keeps the translations, so that programs start faster the next time. It never throws any away, so this does. A big program
  # takes it 770 MB for a moment, so when there's no memory left, Linux ends the daemon and not a container.
  kept=/data/rosetta
  mkdir -p $kept/uds; ln -s $kept/uds /run/rosetta-door  # this is what containers get
  (umask 0; echo 1000 > /proc/self/oom_score_adj
  [ "$(du -sm $kept | cut -f1)" -gt 2048 ] && rm -f $kept/*.aotcache
  while :; do rm -f $kept/uds/sock; /run/rosetta/rosettad daemon $kept; sleep 1; done) > /var/log/rosetta.log 2>&1 &
else
  rmdir /run/rosetta
fi

off() {
  say "switching off"
  kill "$docker"; wait "$docker"
  sync; umount -a -r 2>/dev/null; poweroff -f
}
trap off USR1

# crun starts containers instead of runc, which takes three times as long for that. Those from before keep runc, and so do the steps of builds.
# A port is only for this Mac, unless someone asks for more with `-p 0.0.0.0:80:80`.
# Without big pages, Docker itself takes about 20 MB less. Containers still have them.
GODEBUG=disablethp=1 dockerd --log-level warn --add-runtime crun=/usr/local/bin/crun --default-runtime crun --ip 127.0.0.1 --default-network-opt bridge=com.docker.network.bridge.host_binding_ipv4=127.0.0.1 --dns $mac --host-gateway-ip $mac > /var/log/docker.log 2>&1 &
docker=$!
socat VSOCK-LISTEN:1024,fork SYSTEM:'kill -USR1 1' &
socat -t86400 VSOCK-LISTEN:1026,fork,backlog=128 EXEC:/sbin/port,nofork 2>/dev/null &
socat VSOCK-LISTEN:1025,fork EXEC:/sbin/tidy &
socat VSOCK-LISTEN:1030,fork EXEC:/sbin/woke &
socat -u VSOCK-LISTEN:1027,fork EXEC:/sbin/told 2>/dev/null &
while [ ! -S /run/docker.sock ]; do sleep 0.02; done
say "Docker is up"
# The first thing that someone wants may need the internet, so the door opens when there's an address, or none comes within 3 seconds.
address() { ip -4 -o addr show eth0 | awk '{ sub("/.*", "", $4); print $4 }'; }
i=0; while [ -z "$(address)" ] && [ $i -lt 150 ]; do i=$((i + 1)); sleep 0.02; done
# When Docker is done, the connection is closed at once and not only halfway, because the Mac misses about 1 in 1,000 of those.
socat -b 65536 -t86400 VSOCK-LISTEN:2375,fork,backlog=64,shut-close UNIX-CONNECT:/run/docker.sock 2>/dev/null &
while kill -0 "$docker" 2>/dev/null; do wait "$docker"; done
say "Docker stopped"; tail -5 /var/log/docker.log
sync; poweroff -f
