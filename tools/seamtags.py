"""The runtime's exports held to the ABI's form of a failure.

A seam that fails answers through `words.answer` or `answer_out`, which stamp
the raw code of the failure (0 when the system gave none) before they return
the tag. No export of the runtime answers a failure by a bare tag: a
`return TAG_...` or a `status_out[0] = TAG_...` in the body of an export leaves
the raw code of an earlier failure in place.

What sawc judges by the groups the runtime names (`runtime = [...]` in
`rt/stdport/Saw.toml`) is not read here: a seam std asks for that nothing
defines, and an export of a group that is not named.

`check` reads the tree's runtime files and raises `SeamsError` naming each
export that answers by a bare tag. `check_red` holds the reading to a text that
breaks it.
"""

import os
import re

SERVED = ("rt/stdport/src", "kernel/sysapi/src", "rt/common/src")

_BARE = re.compile(r"return\s+(?:TAG_\w+|-\d+)\b|status_out\[0\]\s*=\s*TAG_")
_BODY = re.compile(r'@export\("(__saw_rt_[a-z0-9_]+)"\)\n.*?\n}\n', re.S)


class SeamsError(Exception):
    pass


def unstamped(text):
    """The exports of `text` that answer a failure by a bare tag, as
    `seam: line` entries."""
    out = []
    for m in _BODY.finditer(text):
        for line in m.group(0).split("\n"):
            if _BARE.search(line):
                out.append(f"{m.group(1)}: {line.strip()}")
    return out


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def check(tree):
    """Raise `SeamsError` naming each export that answers a failure with no
    raw code."""
    found = []
    for rel in SERVED:
        for base, _dirs, files in os.walk(os.path.join(tree, rel)):
            for name in sorted(files):
                if name.endswith(".saw"):
                    for bare in unstamped(_read(os.path.join(base, name))):
                        found.append(f"{name}: {bare} answers a failure with "
                                     f"no raw code: use words.answer")
    if found:
        raise SeamsError("; ".join(found))


def check_red():
    """The reading refuses the text that breaks it and passes the one that
    does not, for each form of a bare tag."""
    export = '@export("__saw_rt_x")\nfunc rt_x() -> Int {\n    %s\n}\n'
    bare = ["return TAG_INVALID", "return -22",
            "status_out[0] = TAG_INVALID"]
    kept = ["return answer(TAG_INVALID, 0)", "answer_out(status_out, TAG_X, 0)"]
    for body in bare:
        if not unstamped(export % body):
            raise SeamsError(f"an export that answers `{body}` was not "
                             f"refused")
    for body in kept:
        if unstamped(export % body):
            raise SeamsError(f"an export that answers `{body}` was refused")
    outside = "func helper() -> Int {\n    return TAG_INVALID\n}\n"
    if unstamped(outside):
        raise SeamsError("a function that is no export was read as one")
