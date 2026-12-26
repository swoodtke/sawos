#!/bin/bash
# Run one command under the sawos suite lock, in one process.
#
#   tools/suite_lock.sh make sos-test
#   tools/suite_lock.sh python3 tools/sos_runner.py --case x
#   tools/suite_lock.sh free               0 when nobody holds the lock, else 1
#   tools/suite_lock.sh release-if --run   give it back for a run that was
#                                          KILLed
#
# Every run that boots QEMU takes the lock, so two suites never share the
# machine's cores: the server's run (`tools/gate.py`) and a local one queue
# alike.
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
# `free` answers for the server, which starts its run at night on an idle
# machine. A lock whose owner is dead counts as held, for whoever waits on it.
#
# `release-if --run` is the server's clean-up after a run it KILLed. The server
# names the run in SAWTRACKER_RUN and the process group it KILLed in
# SAWTRACKER_KILLED_PGID. A run that takes the lock writes its owner's pid and
# its name to the file DIR.run beside the lock's directory DIR, never into it:
# whoever clears a dead owner's lock removes `owner` and then the directory,
# which another file in it would keep. The file stays when the lock goes, and
# speaks of a lock only while the pid in it is the owner's. The lock goes back
# only when it is that run's, and its owner and every process of that group
# are gone; anything else is refused, with the owner named.
#
# `--lock DIR` before the command takes the lock at DIR in place of the
# machine's, for the runner's check of this script (`_check_suite_lock`) alone.
set -u
SECONDS=0
LOCK=/private/tmp/claude-$(id -u)/sawos-suite-lock
if [ "${1:-}" = --lock ]; then
    LOCK=$2; shift 2
fi
dead() { kill -0 "$1" 2>&1 | grep -q "No such process"; }
drop() { rm -f "$LOCK/owner"; rmdir "$LOCK" 2>/dev/null; }
keep() { echo "suite_lock.sh: not released: $1" >&2; exit 1; }
if [ "$*" = free ]; then
    [ ! -d "$LOCK" ]; exit
elif [ "$*" = "release-if --run" ]; then
    [ -d "$LOCK" ] || { echo "suite_lock.sh: nobody holds the lock"; exit 0; }
    owner=$(cat "$LOCK/owner" 2>/dev/null || true)
    [ -n "$owner" ] || keep "the lock has no owner"
    [ -n "${SAWTRACKER_RUN:-}" ] || keep "SAWTRACKER_RUN names no run"
    pid="" run=""
    { read -r pid run < "$LOCK.run"; } 2>/dev/null
    [ "$pid" = "$owner" ] ||
        keep "nothing names the run of its owner (owner $owner)"
    [ "$run" = "$SAWTRACKER_RUN" ] ||
        keep "it is not run $SAWTRACKER_RUN's (owner $owner)"
    # Group 0 is the caller's own and 1 is init's.
    case ${SAWTRACKER_KILLED_PGID:-} in
        ''|0|1|*[!0-9]*) keep "SAWTRACKER_KILLED_PGID names no process group" ;;
    esac
    # A process that was KILLed may take a moment to be gone: as many seconds
    # as SUITE_LOCK_TRIES says, which the script's check makes few.
    tries=0
    until dead "$owner" && [ -z "$(pgrep -g "$SAWTRACKER_KILLED_PGID")" ]; do
        tries=$((tries + 1))
        [ "$tries" -le "${SUITE_LOCK_TRIES:-10}" ] ||
            keep "run $SAWTRACKER_RUN is still there (owner $owner)"
        sleep 1
    done
    drop; echo "suite_lock.sh: released for run $SAWTRACKER_RUN"; exit 0
elif [ "${1:-}" = release-if ]; then
    echo "suite_lock.sh: release-if takes --run" >&2; exit 2
fi
mkdir -p "$(dirname "$LOCK")"
waited=0
while ! mkdir "$LOCK" 2>/dev/null; do
    owner=$(cat "$LOCK/owner" 2>/dev/null || true)
    if [ -n "$owner" ] && dead "$owner"; then
        echo "suite_lock.sh: lock owner $owner is dead; clearing" >&2
        drop || true
    elif [ $((waited % 60)) -eq 0 ]; then
        echo "suite_lock.sh: waiting for the suite lock (owner ${owner:-none})" >&2
    fi
    sleep 5; waited=$((waited + 5))
done
echo $$ > "$LOCK/owner"
[ -z "${SAWTRACKER_RUN:-}" ] || echo "$$ $SAWTRACKER_RUN" > "$LOCK.run"
# What the wait cost, on the lock's own line and in the command's
# environment, where the runner's timing summary and file carry it.
echo "suite_lock.sh: took the suite lock after waiting ${SECONDS}s" >&2
export SOS_LOCK_WAITED_S=$SECONDS
release() {
    [ "$(cat "$LOCK/owner" 2>/dev/null)" = "$$" ] || return 0
    drop || true
}
trap release EXIT INT TERM HUP
"$@"
