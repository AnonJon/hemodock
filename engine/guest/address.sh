#!/bin/sh
# Runs whenever macOS gives Linux an address: $ip is Linux's, and $router the Mac's.
[ -n "$ip" ] && [ -n "$router" ] || exit 0
# The rules that don't need them are in engine.sh. A port is reached by way of 127.0.0.1, where Docker's own helper takes it to the container.
# That's three times faster than leading it there directly: macOS sends big pieces, and Linux would have to cut up each of them.
iptables-restore -n <<RULES
*mangle
:MAC - [0:0]
-A MAC ! -s ${router%% *} -j DROP
COMMIT
*nat
:MAC - [0:0]
-A MAC -i eth0 -s ${router%% *} -d $ip -p tcp -j DNAT --to-destination 127.0.0.1
-A MAC -i eth0 -s ${router%% *} -d $ip -p udp -j DNAT --to-destination 127.0.0.1
-A MAC -d 192.168.65.254 -p udp ! --dport 53 -j DNAT --to-destination ${router%% *}
COMMIT
RULES
# Names: these two are the Mac itself, and it's asked for all others, anew each time, since the answer changes with its network. Most programs
# only ask again after 2 to 5 seconds when an answer gets lost, Docker too. This starts with a tenth of a second.
cp /etc/resolv.conf /run/mac.new; sed -i 's/^nameserver.*/nameserver 192.168.65.254/' /etc/resolv.conf
if killall -0 dnsmasq 2>/dev/null; then
  mv /run/mac.new /run/mac.conf; killall -HUP dnsmasq
else
  # When no other virtual computer runs, macOS takes a second or two before it answers the first question. Until then the engine does.
  sed 's/^nameserver.*/nameserver 127.0.0.53/' /run/mac.new > /run/mac.conf
  socat UDP4-RECVFROM:53,bind=127.0.0.53,fork VSOCK-CONNECT:2:1028 2>/dev/null & early=$!
  n=/host.docker.internal/gateway.docker.internal/
  dnsmasq -h -n -r /run/mac.conf -c 0 -u root -z -a 192.168.65.254 -A "${n}192.168.65.254" -S "$n" --fast-dns-retry=100,10000
  # It never has to ask anyone about `localhost`, so any answer means that it's ready.
  { i=0
    while timeout 0.1 nslookup -type=a localhost ${router%% *} >/dev/null 2>&1; [ $? = 143 ]; do i=$((i + 1)); [ $i -lt 100 ] || sleep 5; done
    [ ! -f /run/mac.new ] || mv /run/mac.new /run/mac.conf
    killall -HUP dnsmasq; sleep 5; kill $early; } >/dev/null 2>&1 &
fi
echo "[$(cut -d' ' -f1 /proc/uptime)] address $ip" > /dev/console
