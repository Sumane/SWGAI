#!/bin/bash
# c3q: docker-group command queue for the Core3 build.
# cron runs this every minute; cron resolves group membership from
# /etc/group at exec time, so jobs here get the docker group (gid 116),
# which this login session lacks (sg/newgrp not installed, no sshd).
D=/home/marc/dev/SWGAI/scripts/c3q
mkdir -p "$D/queue" "$D/done" "$D/out"

# If a job is still running, skip this tick.
if [ -f "$D/running.pid" ]; then
    pid=$(cat "$D/running.pid" 2>/dev/null)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        exit 0
    fi
    rm -f "$D/running.pid"
fi

for f in "$D"/queue/*.sh; do
    [ -e "$f" ] || continue
    n=$(basename "$f" .sh)
    [ -e "$D/done/$n" ] && continue
    echo $$ > "$D/running.pid"
    bash "$f" > "$D/out/$n.txt" 2>&1
    rc=$?
    echo "$rc" > "$D/done/$n.rc"
    mv "$f" "$D/done/$n"
    rm -f "$D/running.pid"
    break
done