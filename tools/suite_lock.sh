#!/bin/bash
# Run one command under the sawos suite lock, in one process.
#
#   tools/suite_lock.sh make sos-test
#   tools/suite_lock.sh python3 tools/sos_runner.py --case x
#
# Every run that boots QEMU takes the lock, so two suites never share the
# machine's cores: the server's run (`.sawtracker/tests.json`) and a local one
# queue alike.
#
# The lock is a directory; its `owner` file holds this script's own pid, which
# lives until the command ends. A lock is cleared only when its `owner` pid is
# dead (kill -0 fails). A lock with no `owner` file is waited on, never
# cleared: a person clears it once it is verified dead. Every pass round the
# wait loop sleeps.
set -u
LOCK=/private/tmp/claude-$(id -u)/sawos-suite-lock
mkdir -p "$(dirname "$LOCK")"
waited=0
while ! mkdir "$LOCK" 2>/dev/null; do
    owner=$(cat "$LOCK/owner" 2>/dev/null || true)
    if [ -n "$owner" ] && ! kill -0 "$owner" 2>/dev/null; then
        echo "suite_lock.sh: lock owner $owner is dead; clearing" >&2
        rm -f "$LOCK/owner"; rmdir "$LOCK" 2>/dev/null || true
    elif [ $((waited % 60)) -eq 0 ]; then
        echo "suite_lock.sh: waiting for the suite lock (owner ${owner:-none})" >&2
    fi
    sleep 5; waited=$((waited + 5))
done
echo $$ > "$LOCK/owner"
release() { rm -f "$LOCK/owner"; rmdir "$LOCK" 2>/dev/null || true; }
trap release EXIT INT TERM HUP
"$@"
