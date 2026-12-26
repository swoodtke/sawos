#!/usr/bin/env python3
"""The server's run of a patch, which `.sawtracker/tests.json` names: the tests
that read documents (`make sos-docs`) when the patch changes documents alone,
and the whole suite for anything else. With `--night` it is the run the server
makes of `main` by itself (`periodic` there).

What the patch changes is what differs between HEAD and the commit it left
`main` at. The server commits to the `main` of its own clone and runs a patch
in a worktree of that clone, rebased onto it, so the commit they share is the
patch's own base. The tracker's commits, which `main` gains all the while, are
on `main`'s side of it and never among the files. A `main` that lags only adds
files to the difference. Whatever cannot be read, and a tree that differs from
its commit, gets the whole suite.

The whole suite of a patch boots no case that passed before with the same
image, judge and tools, and the run at night boots every one
(`tools/verdicts.py`). `SOS_VERDICTS=off` in the environment boots every case
of a patch too.

The first lines printed say which run it is, why, and which files differ. Both
runs take the suite lock, since both load the machine's cores.
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = "refs/heads/main"
WHOLE = ("sos-test", "sos-smoke-esp32s3", "sos-smoke-esp32")
SHORT = ("sos-docs",)

# The documents: the Markdown files at the tree's top and in `docs/`, and the
# ones of these names beside the code they are about. A test that reads one
# belongs in `make sos-docs` too, or a patch of documents would not run it.
BESIDE_CODE = ("README.md", "ABI.md")
# Directories whose files are copied, compared or shipped whatever their names:
# the product template and the gate's product, the case files' fixtures, and
# vendored trees with what their import makes. A name that begins with a dot,
# the tracker's, is one too.
NOT_DOCUMENTS = ("templates", "product", "case-files", "upstream", "patched",
                 "generated", "builtins", "absent")


class Unknown(Exception):
    """What the patch changes cannot be told."""


def document(path):
    *where, name = path.split("/")
    if any(d.startswith(".") or d in NOT_DOCUMENTS for d in where):
        return False
    return name in BESIDE_CODE or (name.endswith(".md")
                                   and where in ([], ["docs"]))


def git(*args):
    try:
        done = subprocess.run(["git", "-C", ROOT, *args], capture_output=True)
    except OSError as e:
        raise Unknown(f"git did not run: {e.strerror}")
    if done.returncode != 0:
        said = os.fsdecode(done.stderr).strip().split("\n")[0]
        raise Unknown(f"git {args[0]} failed ({done.returncode}): {said}")
    return os.fsdecode(done.stdout)


def changes():
    """Each file that differs, as its status (`A`, `D`, `M`, `T`), its modes
    before and after, and its path. A renamed file is one deleted and one
    added."""
    bases = git("merge-base", "--all", MAIN, "HEAD").split()
    if len(bases) != 1:
        raise Unknown(f"HEAD left main at {len(bases)} commits")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise Unknown("the tree holds changes that are not committed")
    fields = git("diff-tree", "-r", "-z", "--raw", "--no-renames", bases[0],
                 "HEAD").split("\0")[:-1]
    out = []
    for about, path in zip(fields[::2], fields[1::2], strict=True):
        before, after, _old, _new, status = about.removeprefix(":").split()
        out.append((status, (before, after), path))
    return out


def shown(path):
    return path if path.isascii() and path.isprintable() else ascii(path)


def choose(files):
    """Whether documents alone changed, and why it is the run it is."""
    if not files:
        return False, "nothing differs from main"
    for _status, modes, path in files:
        if not document(path):
            return False, f"{shown(path)} is no document"
        if not set(modes) <= {"100644", "000000"}:
            return False, f"{shown(path)} is no plain file"
    return True, "only documents differ from main"


def main():
    files, night = [], sys.argv[1:] == ["--night"]
    if sys.argv[1:] and not night:
        sys.exit("usage: tools/gate.py [--night]")
    try:
        if night:
            short, why = False, "every case, at night"
        else:
            files = changes()
            short, why = choose(files)
    except (Unknown, ValueError) as e:
        short, why = False, f"cannot tell what differs from main: {e}"
    print(f"gate: the {'short' if short else 'whole'} run: {why}")
    for status, _modes, path in files:
        print(f"gate:   {status} {shown(path)}")
    command = ["tools/suite_lock.sh", "make", *(SHORT if short else WHOLE)]
    # The lock's script takes this process's place, so that a signal to the
    # run reaches it and the run's status is its own.
    sys.stdout.flush()
    if not short:
        os.environ.setdefault("SOS_VERDICTS", "whole" if night else "gate")
    os.chdir(ROOT)
    os.execv(command[0], command)


if __name__ == "__main__":
    main()
