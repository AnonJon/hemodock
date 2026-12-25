#!/bin/sh
# The Mac says which port it wants, on a line of its own, and is connected to it.
read -r port
case $port in "" | *[!0-9]*) exit 1 ;; esac
# When the container is done, the connection is closed at once and not only halfway, because the Mac misses about 1 in 1,000 of those.
# That takes closing every copy of it, so the output goes elsewhere.
socat -b 65536 -t86400 FD:0,shut-close "TCP:127.0.0.1:$port" >/dev/null || exec socat -b 65536 -t86400 FD:0,shut-close "TCP:[::1]:$port" >/dev/null
