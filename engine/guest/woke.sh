#!/bin/sh
# The Mac slept, and Linux with it: its clock is behind, and its network address may have been given away.
hwclock -s -u; killall -USR1 udhcpc
