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
# lives until the command ends. A lock is cleared only when no process has its
# `owner` pid. `kill -0` also fails for a live process that this one may not
# signal, which a sandboxed shell meets for every process outside its sandbox,
# so its message is read and not its status. A lock with no `owner` file is
# waited on, never cleared: a person clears it once it is verified dead. A
# command that ends releases the lock only while it is its own. Every pass
# round the wait loop sleeps. The time the caller waited is printed when the
# lock is taken, and given to the command as SOS_LOCK_WAITED_S.
#
# `--lock DIR` before the command takes the lock at DIR in place of the
# machine's, for the runner's check of this script (`_check_suite_lock`) alone.
set -u
SECONDS=0
LOCK=/private/tmp/claude-$(id -u)/sawos-suite-lock
if [ "${1:-}" = --lock ]; then
    LOCK=$2; shift 2
fi
mkdir -p "$(dirname "$LOCK")"
waited=0
while ! mkdir "$LOCK" 2>/dev/null; do
    owner=$(cat "$LOCK/owner" 2>/dev/null || true)
    if [ -n "$owner" ] && kill -0 "$owner" 2>&1 | grep -q "No such process"; then
        echo "suite_lock.sh: lock owner $owner is dead; clearing" >&2
        rm -f "$LOCK/owner"; rmdir "$LOCK" 2>/dev/null || true
    elif [ $((waited % 60)) -eq 0 ]; then
        echo "suite_lock.sh: waiting for the suite lock (owner ${owner:-none})" >&2
    fi
    sleep 5; waited=$((waited + 5))
done
echo $$ > "$LOCK/owner"
# What the wait cost, on the lock's own line and in the command's
# environment, where the runner's timing summary and file carry it.
echo "suite_lock.sh: took the suite lock after waiting ${SECONDS}s" >&2
export SOS_LOCK_WAITED_S=$SECONDS
release() {
    [ "$(cat "$LOCK/owner" 2>/dev/null)" = "$$" ] || return 0
    rm -f "$LOCK/owner"; rmdir "$LOCK" 2>/dev/null || true
}
trap release EXIT INT TERM HUP
"$@"
