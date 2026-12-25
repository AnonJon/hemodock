#!/bin/sh
# Passes on what the Mac says about its files, line by line.
exec awk '{ print > "/dev/mac"; fflush("/dev/mac") }'
