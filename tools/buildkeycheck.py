"""Holds the key of a build's inputs (`buildkey.py`), its table in the store of
verdicts (`verdicts.py`) and the runner's use of both to their rules, with no
emulator and no build: a tree made here, a store in a directory of its own and
the runner's own functions over them.

`check` holds the rules and `check_red` breaks each in turn, which must fail
`check` by the rule's name.
"""

import contextlib
import inspect
import io
import json
import os
import re
import shutil
import tomllib
import types

import buildkey
import buildstore
import verdicts
import verdictcheck

CheckError = verdictcheck.CheckError
_utime = os.utime
_with, _write, START = (verdictcheck._with, verdictcheck._write,
                        verdictcheck.START)


def _need(rule, ok, more=""):
    if not ok:
        raise CheckError(f"the builds' keys: {rule}"
                         + (f": {more}" if more else ""))


# ---------------------------------------------------------------------------
# A tree of the shapes a build reads
# ---------------------------------------------------------------------------

CODE = ("tools/a.py", "tools/b.py")
FILES = {
    "kernel/core/a.saw": "core", "kernel/abi/b.saw": "abi",
    "rt/common/c.saw": "runtime", "root/d.saw": "root",
    "rt/common_c/s.c": "its C", "rt/main/m.saw": "a program's start",
    "rt/other/o.saw": "a runtime of some programs alone",
    "root/Saw.toml": '[package]\nname = "root"\n',
    "hal/x/kernel/lib.saw": "the board", "hal/y/kernel/lib.saw": "another",
    "tests/k/main.saw": "entry", "tests/j/main.saw": "another entry",
    "pkg/leaf/Saw.toml": '[package]\nname = "leaf"\n',
    "pkg/leaf/lib.saw": "leaf",
    "pkg/top/Saw.toml": '[package]\nname = "top"\n[dependencies]\n'
                        'leaf = { path = "../leaf" }\n[native]\n'
                        'c-sources = ["../c/shared.c", "own.c", "../s/low.s", '
                        '"in.s"]\n'
                        'include-dirs = ["../inc"]\n'
                        'c-flags = ["-w", "-include", "../ahead/first.h", '
                        '"-I../flag"]\n'
                        '[sos]\nlinker-script = "../ld/all.ld"\n'
                        '[sos.t]\nlinker-script = "../ld/one.ld"\n',
    "pkg/top/own.c": '#include "../near/by.c"\n#if __has_include("../near/may.h")\n#endif\n',
    "pkg/s/low.s": "nop", "pkg/top/in.s": "nop",
    "pkg/flag/f.h": "a header by a flag's directory",
    "pkg/near/list.def": '#include "deeper.h"\n', "pkg/near/deeper.h": "of a list",
    "pkg/near/by.c": '#include "list.def"\n', "pkg/near/may.h": "asked",
    "pkg/near/far.c": "nobody names it",
    "pkg/ld/all.ld": "every triple's script",
    "pkg/ld/one.ld": 'INCLUDE more.ld\n', "pkg/ld/more.ld": "included",
    "pkg/ld/none.ld": "nobody links by it",
    "pkg/inc/i.h": "a header by its directory",
    "pkg/ahead/first.h": "a header ahead of each source",
    "pkg/ahead/other.h": "one beside it that no flag names",
    "pkg/top/main.saw": "top", "pkg/c/shared.c": '#include "shared.h"\n#include <i.h>\nint x;\n',
    "pkg/c/shared.h": '#include "deep.h"\n', "pkg/c/deep.h": "deep",
    "pkg/c/other.c": "int y;", "pkg/c/other.h": "beside, and not included",
    "pkg/pin/Saw.toml": '[package]\nname = "pin"\n[native]\nc-sources = ["../../.espressif/e.c"]\n',
    "pkg/solo/Saw.toml": '[package]\nname = "solo"\n',
    "pkg/solo/main.saw": "solo",
    "tests/images/d.toml": 'format = 1\n[root]\npackage = "stock"\n'
                           '[[process]]\nname = "a"\n'
                           'package = "sawos:pkg/top"\n'
                           'inputs = { k = "tests/data.bin" }\n',
    "tests/data.bin": "data", "tests/data2.bin": "the base's data",
    "images/b.toml": 'format = 1\n[image]\nbase = true\n[[process]]\n'
                     'name = "b"\npackage = "sawos:pkg/leaf"\n'
                     'inputs = { k = "sawos:tests/data2.bin" }\n',
    "tests/images/e.toml": 'format = 1\n[image]\nname = "e"\n'
                           'extends = "sawos:images/b.toml"\n',
    # A program built over the standard library's runtime: its description
    # says `std = true`, and the runtime, the board's script and the C of the
    # floor are what it is made of beside its own package.
    "tests/images/s.toml": 'format = 1\n[root]\npackage = "stock"\n'
                           '[archive]\nfiles = [ { path = "/bin/p", '
                           'package = "sawos:pkg/solo", std = true } ]\n',
    "rt/stdport/Saw.toml": '[package]\nname = "sosstdport"\n[native]\n'
                           'c-sources = ["start.c"]\n',
    "rt/stdport/start.c": "the runtime's C", "rt/stdport/src/lib.saw": "its Saw",
    "rt/stdport/process.toml": "unread",
    "hal/arm64/user/user.ld": "the board's script",
    "hal/arm64/user/syscall.c": "the board's syscall",
    "rt/common_c/support.c": "the shared floor C",
    "tools/sosimage/src/m.saw": "builder",
    "tools/sosimage/Saw.toml": '[package]\nname = "sosimage"\n',
    "tools/sosimage/tests/t.saw": "the builder's own test",
    "tools/sosimage/mutants.toml": "its mutants",
    ".espressif/e.c": "pinned", "tools/a.py": "a", "tools/b.py": "b", "espressif.pin": "pin",
    "notes/unread.txt": "nobody reads it",
    ".sawlang/std/s.saw": "std", ".sawlang/libs/l.saw": "libs",
    ".sawlang/runtime/r.saw": "runtime", ".sawlang/blade/b.saw": "blade",
    ".sawlang/bin/sawc": "sawc", ".sawlang/compiler/c.py": "not read",
}


def _make_tree(at):
    shutil.rmtree(at, ignore_errors=True)
    for rel, text in FILES.items():
        _write(os.path.join(at, rel), text)
    return at


def _spec(**changes):
    spec = {"row": {"name": "c"}, "profile": ["p", "t"], "env": [["A", "1"]],
            "tools": {"clang": "c1", "sawc": "s1"}, "processes":
            [("root", "pkg/top")], "inputs": [], "description": None,
            "dirs": ["hal/x"], "files": [], "code": list(CODE),
            "sawlang": True, "triple": "t", "espressif": False}
    return {**spec, **changes}


def _key(at, spec=None):
    return buildkey.make(buildkey.Digests(at), spec or _spec())


def _edit(at, rel, then):
    path = os.path.join(at, rel)
    with open(path) as f:
        text = f.read()
    _write(path, text + "#")
    try:
        return then()
    finally:
        _write(path, text)


def outside_root(path):
    return os.path.dirname(path)


def _check_key(scratch):
    """Each thing a build rests on changes the part of the key it is in, and
    that alone."""
    at = _make_tree(os.path.join(scratch, "tree"))
    was = _key(at)
    described = _spec(description="tests/images/d.toml", processes=[])
    was_described = _key(at, described)

    def moves(what, part, rel, spec=None, before=None):
        before = before or (was if spec is None else
                            _key(at, {**_spec(), **{k: v for k, v in
                                                    spec.items()
                                                    if k != "_now"}}))
        now = _edit(at, rel, lambda: _key(at, (spec or {}).get("_now",
                                                               _spec())))
        diff = sorted(p for p in before.parts if before.parts[p]
                      != now.parts[p])
        _need(f"{what} changes `{part}` of the key and no more",
              diff == [part], diff)

    _need("one build has one key", _key(at).parts == was.parts)
    for what, part, rel in (
            ("a file of a package", "packages", "pkg/top/main.saw"),
            ("a package it depends on", "packages", "pkg/leaf/lib.saw"),
            ("the C a manifest names beside its package", "packages",
             "pkg/c/shared.c"),
            ("a header beside the C a manifest names", "packages",
             "pkg/c/shared.h"),
            ("a header the C it names includes in turn", "packages",
             "pkg/c/deep.h"),
            ("a header in a directory a manifest names", "packages",
             "pkg/inc/i.h"),
            ("a header a C flag puts ahead of a source", "packages",
             "pkg/ahead/first.h"),
            ("a file beside a package that a source in it includes",
             "packages", "pkg/near/by.c"),
            ("what a file of another extension includes", "packages",
             "pkg/near/deeper.h"),
            ("a header in a directory a C flag names", "packages",
             "pkg/flag/f.h"),
            ("a file that a source asks the compiler for", "packages",
             "pkg/near/may.h"),
            ("a linker script beside a package", "packages", "pkg/ld/all.ld"),
            ("the linker script of the triple", "packages", "pkg/ld/one.ld"),
            ("a script that a linker script includes", "packages",
             "pkg/ld/more.ld"),
            ("a manifest", "packages", "pkg/top/Saw.toml"),
            ("the kernel's core", "kernel", "kernel/core/a.saw"),
            ("the kernel's numbers", "kernel", "kernel/abi/b.saw"),
            ("the runtime", "kernel", "rt/common/c.saw"),
            ("the runtime's C", "kernel", "rt/common_c/s.c"),
            ("the start of a program", "kernel", "rt/main/m.saw"),
            ("the stock root", "kernel", "root/d.saw"),
            ("the profile's board", "kernel", "hal/x/kernel/lib.saw"),
            ("the image builder", "tools", "tools/sosimage/src/m.saw"),
            ("the image builder's manifest", "tools",
             "tools/sosimage/Saw.toml"),
            ("the sawlang checkout's std", "tools", ".sawlang/std/s.saw"),
            ("the sawlang checkout's libs", "tools", ".sawlang/libs/l.saw"),
            ("the sawlang checkout's runtime", "tools",
             ".sawlang/runtime/r.saw"),
            ("Blade's sources", "tools", ".sawlang/blade/b.saw"),
            ("a file of the runner", "code", "tools/b.py")):
        moves(what, part, rel)
    # What a tool reads outside the tree.
    outside = _write(os.path.join(scratch, "headers", "stddef.h"), "h")
    where = os.path.dirname(outside)
    with_headers = _spec(outside=[where])
    before = _key(at, with_headers)
    _need("a tool's headers are a part of `tools`, and only that",
          [p for p in was.parts if was.parts[p] != before.parts[p]]
          == ["tools"])
    now = _edit(outside_root(outside), "stddef.h", lambda: _key(
        at, with_headers))
    _need("a change of a tool's headers changes `tools` of the key and no "
          "more", [p for p in before.parts if before.parts[p] != now.parts[p]]
          == ["tools"])
    # What nothing reads moves nothing.
    for what, rel in (("a file nobody reads", "notes/unread.txt"),
                      ("a file beside the C a manifest names that it does "
                       "not include", "pkg/c/other.h"),
                      ("another C file beside it", "pkg/c/other.c"),
                      ("a test of the image builder",
                       "tools/sosimage/tests/t.saw"),
                      ("the image builder's mutants",
                       "tools/sosimage/mutants.toml"),
                      ("a header no flag names", "pkg/ahead/other.h"),
                      ("a source beside one that is included",
                       "pkg/near/far.c"),
                      ("a script beside the one of the link",
                       "pkg/ld/none.ld"),
                      ("a package the case is not made of", "pkg/solo/main.saw"),
                      ("another board", "hal/y/kernel/lib.saw"),
                      ("a runtime the case is not made of",
                       "rt/other/o.saw"),
                      ("another entry", "tests/j/main.saw"),
                      ("the compiler's own sources", ".sawlang/compiler/c.py")):
        _need(f"{what} changes no part of the key",
              _edit(at, rel, lambda: _key(at)).parts == was.parts)
    shadow = os.path.join(at, "pkg", "c", "i.h")
    _write(shadow, "ahead of the header in the directory a manifest names")
    try:
        now = _key(at)
    finally:
        os.remove(shadow)
    _need("a header added where the compiler looks first changes `packages` "
          "of the key and no more",
          [p for p in was.parts if was.parts[p] != now.parts[p]]
          == ["packages"])
    for line in ('.incbin "pkg/data.bin"', '.include "more.S"',
                 "#include NAME", "#include_next <i.h>", '#embed "data.bin"',
                 '#import "i.h"', "#if __has_embed(<i.h>)", '%:include "i.h"',
                 '# /* */ include "i.h"'):
        for rel in ("pkg/c/deep.h", "pkg/c/shared.c", "pkg/top/own.c",
                    "pkg/s/low.s", "pkg/top/in.s", "pkg/near/list.def"):
            where = os.path.join(at, rel)
            with open(where) as f:
                text = f.read()
            _write(where, text + "\n" + line + "\n")
            try:
                said = _key(at) and "a key"
            except buildkey.Refused as e:
                said = str(e)
            finally:
                _write(where, text)
            _need("C that brings in a file by a way the key does not follow "
                  "has no key", f"{rel} brings in a file" in said,
                  (rel, line, said))
    entry = _spec(dirs=["hal/x", "tests/k"])
    moves("the kernel's entry", "kernel", "tests/k/main.saw", {
        **entry, "_now": entry}, _key(at, entry))
    moves("a file the case links", "kernel", "tests/data.bin",
          {**_spec(files=["tests/data.bin"]), "_now":
           _spec(files=["tests/data.bin"])},
          _key(at, _spec(files=["tests/data.bin"])))
    moves("a build input a case gives", "image", "tests/data.bin",
          {**_spec(inputs=["tests/data.bin"]),
           "_now": _spec(inputs=["tests/data.bin"])},
          _key(at, _spec(inputs=["tests/data.bin"])))
    for what, rel, part in (
            ("a description", "tests/images/d.toml", "image"),
            ("a file a description names", "tests/data.bin", "image"),
            ("a package a description names", "pkg/leaf/lib.saw", "image"),
            ("a description's package's C", "pkg/c/shared.c", "image")):
        now = _edit(at, rel, lambda: _key(at, described))
        diff = sorted(p for p in was_described.parts
                      if was_described.parts[p] != now.parts[p])
        _need(f"{what} changes `{part}` of the key and no more",
              diff == [part], diff)
    # An image that extends a base is made of the base's file and of what the
    # base names too.
    based = _spec(description="tests/images/e.toml", processes=[])
    was_based = _key(at, based)
    for what, rel in (("a description's base", "images/b.toml"),
                      ("a package its base names", "pkg/leaf/lib.saw"),
                      ("a file its base names", "tests/data2.bin")):
        now = _edit(at, rel, lambda: _key(at, based))
        diff = sorted(p for p in was_based.parts
                      if was_based.parts[p] != now.parts[p])
        _need(f"{what} changes `image` of the key and no more",
              diff == ["image"], diff)
    # A program built over the standard library's runtime is made of the
    # runtime, the board's script and the C of the floor as well.
    std = _spec(description="tests/images/s.toml", processes=[])
    was_std = _key(at, std)
    for what, rel, part in (
            ("a std program's package", "pkg/solo/main.saw", "image"),
            ("the runtime a std program is built over",
             "rt/stdport/src/lib.saw", "image"),
            ("the runtime's C", "rt/stdport/start.c", "image"),
            ("the runtime's manifest", "rt/stdport/Saw.toml", "image"),
            ("the board's script a std program is linked through",
             "hal/arm64/user/user.ld", "image"),
            ("the C of the board's syscall", "hal/arm64/user/syscall.c",
             "image")):
        now = _edit(at, rel, lambda: _key(at, std))
        diff = sorted(p for p in was_std.parts
                      if was_std.parts[p] != now.parts[p])
        _need(f"{what} changes `{part}` of the key and no more",
              diff == [part], diff)
    now = _edit(at, "rt/common_c/support.c", lambda: _key(at, std))
    _need("the shared floor C, which every build reads and a std program "
          "names, changes `image` and `kernel` of the key and no more", [
              p for p in was_std.parts if was_std.parts[p] != now.parts[p]]
          == ["image", "kernel"])
    for what, rel in (("the runtime of std programs, to an image that has "
                       "none", "rt/stdport/src/lib.saw"),
                      ("the board's script, to an image that has no std "
                       "program", "hal/arm64/user/user.ld"),
                      ("the declaration every root-launched std program has, "
                       "to an image of an archive", "rt/stdport/process.toml")):
        _need(f"{what} changes no part of the key",
              _edit(at, rel, lambda: _key(at, described)).parts
              == was_described.parts)
    for what, change, part in (
            ("the case's row", {"row": {"name": "d"}}, "row"),
            ("the profile", {"profile": ["q", "t"]}, "profile"),
            ("the environment", {"env": [["A", "2"]]}, "env"),
            ("the compiler", {"tools": {"clang": "c2", "sawc": "s1"}},
             "tools"),
            ("sawc", {"tools": {"clang": "c1", "sawc": "s2"}}, "tools"),
            ("the roles", {"processes": [("child0", "pkg/top")]},
             "packages"),
            ("the packages", {"processes": [("root", "pkg/solo")]},
             "packages"),
            ("the runner's files", {"code": ["tools/a.py"]}, "code"),
            ("the sawlang checkout being read", {"sawlang": False}, "tools"),
            ("the pin being read", {"espressif": True}, "espressif")):
        now = _key(at, _spec(**change))
        diff = sorted(p for p in was.parts if was.parts[p] != now.parts[p])
        _need(f"{what} changes `{part}` of the key and no more",
              diff == [part], diff)
    pinned = _key(at, _spec(espressif=True))
    now = _edit(at, "espressif.pin", lambda: _key(at, _spec(espressif=True)))
    _need("the pin changes `espressif` of the key and no more", [
        p for p in pinned.parts if pinned.parts[p] != now.parts[p]]
        == ["espressif"])
    _need("the pin is no part of a build that does not read Espressif's files",
          _edit(at, "espressif.pin", lambda: _key(at)).parts == was.parts)

    # Two checkouts of one content have one key, and a tree is not named.
    other = os.path.join(scratch, "elsewhere", "tree")
    shutil.rmtree(os.path.dirname(other), ignore_errors=True)
    shutil.copytree(at, other)
    _need("two checkouts of one content have one key",
          _key(other).parts == was.parts and _key(
              other, described).parts == was_described.parts)
    _need("no part of a key names where the tree is",
          at not in json.dumps(was.parts) and at not in " ".join(was.made_of))

    for what, spec, says in (
            ("a package outside the tree",
             _spec(processes=[("root", "../elsewhere")]), "outside the tree"),
            ("a package made of Espressif's files that the case does not "
             "say it needs", _spec(processes=[("root", "pkg/pin")]),
             "does not say it needs"),
            ("a package that is not there",
             _spec(processes=[("root", "pkg/none")]), "cannot be read"),
            ("a file that is not there", _spec(files=["pkg/none.c"]),
             "is no file"),
            ("a code file that is not there", _spec(code=["tools/none.py"]),
             "is no file"),
            ("a description that is not there",
             _spec(description="tests/images/none.toml", processes=[]),
             "No such file")):
        try:
            _key(at, spec)
        except (buildkey.Refused, OSError) as e:
            _need(f"{what} is refused by name", says in str(e), str(e))
        else:
            raise CheckError(f"the builds' keys: {what} is not refused")
    shutil.rmtree(os.path.join(at, ".sawlang"))
    try:
        _key(at)
    except buildkey.Refused as e:
        _need("a checkout that is not linked is refused by name",
              ".sawlang" in str(e), str(e))
    else:
        raise CheckError("the builds' keys: a tree with no sawlang checkout "
                         "has a key")
    # What the key says of its case, for a failure.
    _need("a key says what its case is made of",
          was.made_of == ["pkg/top as root"], was.made_of)
    _need("a described image's key says what it is made of",
          was_described.made_of == ["the image tests/images/d.toml",
                                    "pkg/top in it", "root in it"],
          was_described.made_of)


def _check_reads_held(scratch):
    """A build that reads what the key does not name is found by the file."""
    at = _make_tree(os.path.join(scratch, "reads"))
    built = _key(at)
    read = {"dirs": ["pkg/top", "pkg/leaf"],
            "files": ["pkg/c/shared.c", "kernel/core/a.saw", ".sawlang/std/s.saw",
                      ".build/x/y.ld"]}
    _need("a build that reads what the key names has no unnamed input",
          buildkey.unnamed(read, built) == [], buildkey.unnamed(read, built))
    for what, more in (("a file of the tree", "notes/unread.txt"),
                       ("a file beside the C a manifest names",
                        "pkg/c/other.c"),
                       ("a test of the image builder",
                        "tools/sosimage/tests/t.saw"),
                       ("a file of a package it is not made of",
                        "pkg/solo/main.saw"),
                       ("a file of the checkout's compiler",
                        ".sawlang/compiler/c.py"),
                       ("a pinned file", ".espressif/lib/x.a")):
        found = buildkey.unnamed({**read, "files": [*read["files"], more]},
                                 built)
        _need(f"{what} the key does not name is found by its name",
              found == [more], found)
    found = buildkey.unnamed({**read, "dirs": [*read["dirs"], "pkg/solo"]},
                             built)
    _need("a package the key does not name is found by its directory",
          found == ["pkg/solo"], found)
    headers = os.path.join(scratch, "headers")
    _write(os.path.join(headers, "stddef.h"), "h")
    outer = _key(at, _spec(outside=[headers]))
    _need("a file of a tool's headers is named by a key that has them",
          buildkey.unnamed({**read, "outside": [os.path.join(
              headers, "stddef.h")]}, outer) == [])
    found = buildkey.unnamed({**read, "outside": ["/usr/include/x.h"]}, outer)
    _need("a file outside the tree and the tools' is found by its path",
          found == ["/usr/include/x.h"], found)
    pinned = _key(at, _spec(espressif=True))
    _need("a pinned file is named by a key that reads them",
          buildkey.unnamed({**read, "files": [".espressif/lib/x.a"]},
                           pinned) == [])


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------

PARTS = {name: name[0] for name in buildkey.PARTS}


class _Builds:
    """Runs of one suite's builds over a store of their own."""

    def __init__(self, base):
        self.base, self.now, self.n = base, START, 0

    def run(self, builds, mode="gate", end=True, passed=True, after=3600):
        """One run of `builds`, `(name, parts, files)` each. Returns the store
        and what it said of each, `(settled, said)`."""
        self.now += after
        self.n += 1
        store = verdicts.Store(self.base, "suite", mode, f"run {self.n}",
                               now=self.now)
        said = []
        for name, parts, files in builds:
            settled, why = store.built("board", name, parts, files)
            said.append(why)
            if passed:
                store.built_ok(settled)
        if end:
            store.finish(True)
        return store, said

    def files(self):
        return sorted(os.path.join(where, n) for where, _d, names in
                      os.walk(os.path.join(self.base, "builds"))
                      for n in names)


def _check_table(scratch):
    base = os.path.join(scratch, "table")

    def fresh(name):
        shutil.rmtree(os.path.join(base, name), ignore_errors=True)
        return _Builds(os.path.join(base, name))

    one = [("a", PARTS, "f1")]
    runs = fresh("killed")
    runs.run(one, end=False)
    _need("a run that is killed publishes nothing",
          not os.path.exists(runs.base))
    runs = fresh("kept")
    store, _ = runs.run(one)
    _need("a build the table does not have is new, by what is new",
          store.builds["known"] == 0 and store.builds["new"] == {
              "a case whose build is not known": 1}, store.builds)
    store, said = runs.run(one)
    _need("a build whose key the table has is known and agrees",
          store.builds["known"] == 1 and store.builds["agreed"] == 1
          and said == [""], (store.builds, said))
    for part in PARTS:
        store, said = runs.run([("a", {**PARTS, part: "other"}, "f1")],
                               end=False)
        _need(f"a change of `{part}` is a new key, by that part",
              store.builds["new"] == {part: 1} and said == [""],
              (store.builds, said))
    store, said = runs.run([("b", PARTS, "f1")], end=False)
    _need("a build is one case's", store.builds["known"] == 0, store.builds)
    probe = verdicts.Store(runs.base, "suite", "gate", "x", now=runs.now)
    _need("a build is one profile's",
          probe.built("other", "a", PARTS, "f1")[1] == ""
          and probe.builds["known"] == 0)

    runs = fresh("differs")
    runs.run(one)
    store, said = runs.run([("a", PARTS, "f2")])
    key = verdicts.Store.build_key("board", "a", PARTS)
    _need("a build whose files differ from the table's is refused by both "
          "digests", said and key[:12] in said[0] and "f1" in said[0]
          and "f2" in said[0] and "run 1" in said[0], said)
    _need("a build whose files differ is not counted as agreeing",
          store.builds["agreed"] == 0 and store.builds["known"] == 1)
    store, said = runs.run(one)
    _need("a build whose files differ does not change the table",
          said == [""] and store.builds["agreed"] == 1, said)

    runs = fresh("failed")
    runs.run(one, passed=False)
    _need("a case that failed has no entry in the table",
          runs.files() == [] and runs.run(one)[0].builds["known"] == 0)
    runs = fresh("off")
    runs.run(one)
    before = runs.files()
    store, said = runs.run(one, mode="off")
    _need("`off` reads and writes nothing", said == [""] and not any(
        store.builds.values()) and runs.files() == before)

    # An entry that is not what was written.
    def cut(path, text):
        with open(path, "w") as f:
            f.write(text[:len(text) // 2])

    def changed(edit, sealed=False):
        def damage(path, text):
            body = json.loads(text)
            edit(body)
            if sealed:
                body.pop("sum")
                body["sum"] = verdicts.digest(body)
            with open(path, "w") as f:
                json.dump(body, f)
        return damage
    for what, damage, says in (
            ("cut short", cut, "cannot be read"),
            ("changed", changed(lambda b: b.update(files="f2")),
             "its sum differs"),
            ("of another version",
             changed(lambda b: b.update(format=verdicts.FORMAT + 1), True),
             "is of format"),
            ("another key's", changed(lambda b: b.update(key="0"), True),
             "is of key"),
            ("another case's", changed(lambda b: b.update(case="z"), True),
             "is of case"),
            ("of other parts",
             changed(lambda b: b.update(parts={**PARTS, "env": "o"}), True),
             "is of parts")):
        runs = fresh("damage")
        runs.run(one)
        path, = runs.files()
        with open(path) as f:
            text = f.read()
        damage(path, text)
        store, said = runs.run([("a", PARTS, "f9")], end=False)
        _need(f"an entry that is {what} is not trusted, whatever it says",
              said == [""] and store.builds["known"] == 0, said)
        _need(f"an entry that is {what} is named",
              any(path in t and says in t for t in store.troubles),
              store.troubles)
        _need(f"an entry that is {what} is removed", not os.path.exists(path))

    runs = fresh("verdicts")
    store = verdicts.Store(runs.base, "suite", "gate", "x", now=START)
    _need("a build's entry and a verdict are two entries",
          store.build_key("board", "a", PARTS)
          != store.key("board", "a", PARTS))


# ---------------------------------------------------------------------------
# The runner's use
# ---------------------------------------------------------------------------

def _check_always(runner):
    """The cases that are built whatever the table says are a set with a
    reason each, and each key of it is a key of a row."""
    keys = set(runner.casekinds.CASE_KEYS) | set(runner.casekinds.XTENSA_KEYS)
    arch = runner.ARCHES[0]
    for key, why in runner.ALWAYS_BUILT.items():
        _need(f"`{key}` of the always-built is a key of a row",
              key.replace("_", "-") in keys, key)
        _need(f"`{key}` of the always-built has a reason", bool(why))
        _need(f"a case with `{key}` is always built",
              runner._always_built({"name": "c", key: "x"}, arch) == why)
    def rows(file, old, new):
        return {"name": "c", "mutate": [("package", "pkg", file, old, new)]}
    for file, old, new in (
            ("Saw.toml", "../patched/a.c", "../upstream/a.c"),
            ("process.toml", "config/a.saw", "config/b.saw"),
            ("image_arm64.toml", "a", "b"), ("one.ld", "a", "b"),
            ("src/a.c", "int x;", '#include "../b.c"'),
            ("src/a.c", '#include "a.h"\n', ""),
            ("src/a.S", "nop", '.incbin "b.bin"')):
        _need("a case whose own rows change what it is made of is always "
              "built", runner._always_built(rows(file, old, new), arch),
              (file, old, new))
    _need("a case whose rows change the text of a source has a key",
          runner._always_built(rows("src/a.saw", "x = 1", "x = 2"), arch)
          is None)
    of_tree = runner._tree_cases().rows["gate"]
    for name in ("posix_libctest_mutant_unpatched",
                 "posix_libctest_mutant_tls_align"):
        _need(f"the tree's `{name}`, which builds other files than the tree's "
              "manifest names, is always built",
              runner._always_built(of_tree[name], arch))
    _need("a case with none of them is not always built",
          runner._always_built({"name": "c", "src": "x"}, arch) is None)
    (name, case), = [(n, c) for n, c in [("child_echo_ns16550", None)]]
    _need("a case held to the build of its description is always built",
          runner._always_built({"name": name}, arch) is not None
          and ("riscv32", name) in runner.FROM_FILES)


def _check_run(runner, scratch):
    """The runner's use of the table: what a run says of the builds at its end
    is what the next one is held to."""
    at = _make_tree(os.path.join(scratch, "run", "tree"))
    image = _write(os.path.join(scratch, "run", "image"), "image")
    arch, base = runner.ARCHES[0], os.path.join(scratch, "run", "store")
    case = {"name": "it", "expect_out": ["x"]}
    said = io.StringIO()
    spec = _spec()

    def run(mode="gate", ok=True, groups=("g",), during=lambda: None,
            case=case, spec=spec, narrowed=False):
        """One run of the case; returns what the build said (None when it
        had no complaint), the store and whether the run's tools held."""
        tools = verdicts.Tools([("qemu", image, [image]),
                                ("the runner", image,
                                 runner._verdict_code(True))])
        store = verdicts.Store(base, "suite", mode, "a run")
        rec, complaint = {}, None
        with _with(runner, _VERDICTS=store, _TOOLS=tools, _ENDED={"g"},
                   _DIGESTS=buildkey.Digests(at), _BUILD_KEYS={},
                   _ASKED={}, _DECIDED={},
                   _build_spec=lambda *_a: (spec if not isinstance(
                       spec, Exception) else (_ for _ in ()).throw(spec)),
                   _python_builder=lambda: False):
            runner._TIMING_LOCAL.rec = rec
            try:
                runner._build_asked(case, arch, "profile")
                try:
                    runner._built(case, image)
                except runner.ToolError as e:
                    complaint = str(e)
                runner._note_verdict(rec, case, ok, None)
            finally:
                runner._TIMING_LOCAL.rec = None
            during()
            with contextlib.redirect_stdout(said):
                held = runner._end_verdicts(groups, narrowed)
        return complaint, store, held

    shutil.rmtree(base, ignore_errors=True)
    complaint, store, _ = run()
    _need("a case's build is new the first time",
          complaint is None and store.builds["new"] == {
              "a case whose build is not known": 1}, store.builds)
    complaint, store, _ = run()
    _need("a case's build the table has agrees with it",
          complaint is None and store.builds["agreed"] == 1, store.builds)
    _write(image, "another image")
    complaint, store, _ = run()
    key = verdicts.Store.build_key("board", "it", {})
    _need("an image that differs from the table's is refused",
          complaint is not None, store.builds)
    _need("the refusal names the case, both digests and what it is made of",
          "it: " in complaint and "pkg/top as root" in complaint
          and verdicts.digest({"image": verdicts.file_digest(image)})[:12]
          in complaint and "files were" in complaint, complaint)
    # What an image says of where it was built is another image elsewhere.
    _write(image, f"image\0{runner.REPO_ROOT}/pkg/a.c\0more")
    shutil.rmtree(base)
    for mode in ("gate", "off"):
        complaint, _store, _ = run(mode=mode)
        _need("an image that holds the path of the tree is refused",
              complaint is not None and "holds the path of the tree" in complaint
              and "pkg/a.c'" in complaint, (mode, complaint))
    _write(image, "image")
    shutil.rmtree(base, ignore_errors=True)
    run(ok=False)
    _need("a case that failed leaves no entry", run()[1].builds["known"] == 0)
    shutil.rmtree(base)
    run()
    _need("a case that passed is held to its build in the next run",
          run()[1].builds["known"] == 1)
    shutil.rmtree(base)
    run(during=lambda: _write(image, "a tool"))
    _write(image, "image")
    _need("a run whose tools changed leaves no entry",
          run()[1].builds["known"] == 0)
    shutil.rmtree(base)
    for what, other in (("a case that is built whatever the table says",
                         {**case, "expect_build_error": "x"}),):
        run(case=other)
        _, store, _ = run(case=other)
        _need(f"{what} never asks the table",
              store.builds["known"] == 0 and not store.builds["new"]
              and sum(store.builds["always"].values()) == 1, store.builds)
        _need(f"{what} leaves no entry", not os.path.exists(
            os.path.join(base, "builds")))
    _, store, held = run(spec=buildkey.Refused("a thing nobody told"))
    _need("a case whose inputs cannot be told is counted by what, and built",
          store.builds["refused"] == {"a thing nobody told": 1} and held
          and not store.builds["new"], store.builds)
    shutil.rmtree(base)
    run(mode="whole")
    _need("a whole run's builds are held to the table too",
          run(mode="whole")[1].builds["agreed"] == 1)
    _, store, _ = run(mode="off")
    _need("`off` makes no key", not any(store.builds.values()))
    _need("the summary says how many were not built",
          any("builds: 0 of 1 cases with a key were not built" in line
              for line in run()[1].summary()))
    shutil.rmtree(base)


# ---------------------------------------------------------------------------
# A case that is not built
# ---------------------------------------------------------------------------

def _turned(kind, count, turn, avoid=()):
    """Names of cases whose turn of `kind` ("build", or None for the boot's)
    comes at `turn`, and whose other turn comes in none of a check's few
    runs."""
    names, n = [], 0
    while len(names) < count:
        name = f"case_{n}"
        n += 1
        words = [] if kind is None else [kind]
        mine = int(verdicts.digest([*words, "board", name])[:8], 16) \
            % verdicts.TURNS
        other = int(verdicts.digest(
            ["board", name] if kind else ["build", "board", name])[:8],
            16) % verdicts.TURNS
        if mine == turn and other > 30:
            names.append(name)
    return names


class _Skips:
    """Runs of the table's decision: one case's build is skipped, or made and
    held to the table, and its verdict kept as a run does."""

    def __init__(self, base):
        self.base, self.now, self.n = base, START, 0

    def run(self, name, parts=PARTS, boots=True, image="img", mode="gate",
            ok=True, end=True, after=3600, files=None, narrowed=False):
        """One run of the case. Returns what `skip` answered, the store and
        what the build said (None when it was not made)."""
        self.now += after
        self.n += 1
        store = verdicts.Store(self.base, "suite", mode, f"run {self.n}",
                               of_all=not narrowed, now=self.now)
        vparts = {"files": files or f"f-{image}", "row": "r", "profile": "p",
                  "code": "c", "tools": "t", "run": "e"}

        def verdict_of(known):
            return ("board", name, {**vparts, "files": f"f-{known}"}
                    ) if boots else None
        got = store.skip("board", name, parts, verdict_of)
        said = None
        if got is None:
            settled, said = store.built("board", name, parts,
                                        f"digest-{image}", image)
            if boots:
                store.kept("board", name, vparts)
                store.ran("board", name, vparts, ok)
            if ok and not said:
                store.built_ok(settled)
        if end:
            store.finish(True)
        return got, store, said


def _check_skip(scratch):
    """The store decides before a build whether the case is made."""
    base = os.path.join(scratch, "skip")
    shutil.rmtree(base, ignore_errors=True)
    name, = _turned("build", 1, 40 % verdicts.TURNS)
    runs = _Skips(base)
    got, store, said = runs.run(name)
    _need("a case the table does not know is built",
          got is None and said == "" and store.builds["new"] == {
              "a case whose build is not known": 1}, store.builds)
    got, store, said = runs.run(name)
    _need("a case whose build and verdict are known is not built",
          got is not None and got["verdict"]["run"] == "run 1"
          and said is None, got)
    _need("a case that is not built is counted as kept and as not built, "
          "and not as booted",
          store.counts["kept"] == 1 and store.counts["ran"] == 0
          and store.builds["skipped"] == 1 and store.builds["known"] == 0
          and store.builds["linked"] == 0, (store.counts, store.builds))
    _need("a case that is not built is held in the table of builds as used",
          any("1 of 1 cases with a key were not built" in line
              for line in store.summary()), store.summary())
    got, store, _ = runs.run(name, image="another")
    _need("the image a skipped case would have made is never looked at",
          got is not None and store.builds["agreed"] == 0)
    got, store, said = runs.run(name, parts={**PARTS, "code": "other"})
    _need("a case whose key differs is built",
          got is None and said == "", store.builds)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    store = verdicts.Store(base, "suite", "gate", "x", now=runs.now + 1)
    got = store.skip("board", name, PARTS, lambda image: (
        "board", name, {"files": "f-img", "row": "r", "profile": "p",
                        "code": "c2", "tools": "t", "run": "e"}))
    _need("a case is built when its verdict's key is new", got is None, got)
    _need("a case built when its verdict's key is new says why",
          store.reasons.get(("board", name)) == "it is booted, and its verdict "
          "is not kept (the key is new)", store.reasons)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name, boots=False)
    got, store, _ = runs.run(name, boots=False)
    _need("a case that is linked and not booted is not built the next time",
          got == {"verdict": None} and store.builds["skipped"] == 1
          and store.builds["linked"] == 1 and store.counts["kept"] == 0,
          (got, store.builds))
    got, store, said = runs.run(name, boots=True)
    _need("a case that was linked and not booted is built and booted when "
          "the run boots it",
          got is None and store.counts["ran"] == 1, (got, store.counts))
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name, ok=False)
    got, _s, _ = runs.run(name)
    _need("a case that failed leaves no entry and is built", got is None)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    got, store, _ = runs.run(name, mode="whole")
    _need("a whole run builds every case, each held to the table",
          got is None and store.builds["agreed"] == 1
          and store.builds["again"] == {"the run builds every case": 1},
          store.builds)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name, boots=False)
    got, store, _ = runs.run(name, boots=False, mode="whole")
    _need("a whole run builds a case that is only linked too",
          got is None and store.builds["agreed"] == 1, (got, store.builds))
    got, store, _ = runs.run(name, mode="off")
    _need("a run with no verdicts builds every case and counts nothing",
          got is None and not any(store.builds.values()), store.builds)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    runs.run(name, end=False)
    got, store, _ = runs.run(name)
    _need("a case seen in a run that did not end is as it was",
          got is not None)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name, ok=False, end=False)
    got, _s, _ = runs.run(name)
    _need("a run that did not end leaves no entry", got is None)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name, boots=False)
    entries = [os.path.join(w, n) for w, _d, ns in os.walk(
        os.path.join(base, "builds")) for n in ns]
    with open(entries[0]) as f:
        body = json.load(f)
    body.pop("sum")
    body.pop("image")
    verdicts._place(entries[0], verdicts._sealed(body))
    got, store, said = runs.run(name, boots=False)
    _need("an entry made before the table kept the image's digest is built "
          "and made again", got is None and said == ""
          and store.builds["agreed"] == 1, (got, store.builds))
    got, store, _ = runs.run(name, boots=False)
    _need("an entry made again has the image's digest", got is not None)

    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    store = verdicts.Store(base, "suite", "gate", "x", now=runs.now + 1)

    def refused(image):
        raise verdicts.VerdictError("no key")
    got = store.skip("board", name, PARTS, refused)
    _need("a case to boot whose verdict's key cannot be made is built",
          got is None and "cannot be made" in store.reasons[("board", name)],
          (got, store.reasons))
    entries = [os.path.join(w, n) for w, _d, ns in os.walk(
        os.path.join(base, "builds")) for n in ns]
    for path in entries:
        _utime(path, (1, 1))
    runs.run(name)
    _need("a build the table is asked for is touched, so that it is kept",
          all(os.path.exists(path) and os.stat(path).st_mtime > 1000
              for path in entries), entries)

    # The turns.
    again, = _turned("build", 1, 1)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(again)
    got, store, said = runs.run(again)
    _need("a case whose build's turn it is, is built again and held to the "
          "table", got is None and store.builds["agreed"] == 1
          and store.builds["again"] == {
              "its build is made again in its turn": 1}, (got, store.builds))
    got, store, said = runs.run(again, image="different")
    _need("a build made again that differs from the table's says so",
          got is not None or said != "", (got, said))
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(again)
    got, store, said = runs.run(again, image="different")
    _need("a build made again in its turn that differs is refused",
          got is None and "whose files were" in said, (got, said))
    boot, = _turned(None, 1, 1)
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(boot)
    got, store, said = runs.run(boot)
    _need("a case whose turn to boot it is, is built and booted",
          got is None and store.counts["turn"] == 1
          and store.counts["ran"] == 1, (got, store.counts))
    _need("a case's builds' turn is not its boots' turn",
          verdicts.digest(["board", boot]) != verdicts.digest(
              ["build", "board", boot]))
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    store = verdicts.Store(base, "suite", "gate", "x", now=runs.now + 60)
    store.ran("board", name, {"files": "f-img", "row": "r", "profile": "p",
                              "code": "c", "tools": "t", "run": "e"}, False)
    runs.now += 60
    got, store, _ = runs.run(name)
    _need("a case that failed with its key is built and booted again",
          got is None and store.counts["ran"] == 1, (got, store.counts))
    got, store, _ = runs.run(name)
    _need("a case that failed once with its key is built until it is steady",
          got is None and store.builds["again"] == {
              "it is booted, and its verdict is not kept (it is unsteady)":
              1}, (got, store.builds))
    shutil.rmtree(base)
    runs = _Skips(base)
    runs.run(name)
    got, store, _ = runs.run(name, narrowed=True)
    _need("a run that names cases, with a store of its own, is held to the "
          "table as any", got is not None)
    kept = verdicts.Store(base, "suite", "gate", "x", now=runs.now + 1)
    shutil.rmtree(os.path.join(base, "builds"))
    got = kept.skip("board", name, PARTS, lambda image: ("board", name, PARTS))
    _need("a verdict kept with no build entry is not enough to skip",
          got is None, got)


def _check_skipping(runner, scratch):
    """The runner's decision before the phases: which cases it hands to the
    builds, and the answer of a case that is not built."""
    at = _make_tree(os.path.join(scratch, "skipping", "tree"))
    base = os.path.join(scratch, "skipping", "store")
    qemu = _write(os.path.join(scratch, "skipping", "qemu"), "emulator")
    image = _write(os.path.join(scratch, "skipping", "image"), "image")
    peer = _write(os.path.join(scratch, "skipping", "peer"), "peer")
    arch = runner.ARCHES[0]
    name = _turned("build", 1, 40 % verdicts.TURNS)[0]
    case = {"name": name, "expect_out": ["x"], "expect_clean_exit": True}
    said = io.StringIO()

    def run(mode="gate", ok=True, case=case, boots=True, refused=(),
            narrowed=False, qemu=qemu, spec=_spec(), cases=None, peer=peer,
            host=(0, ["a"])):
        """One run: the decision, then each case as a worker takes it.
        Returns `(built, results, store)`, `built` the names of the cases
        the decision handed to the builds."""
        tools = verdicts.Tools([("qemu", qemu, [qemu]),
                                ("the runner", qemu,
                                 runner._verdict_code(True))])
        store = verdicts.Store(base, "suite", mode, "a run",
                               of_all=not narrowed)
        results = {}
        with _with(runner, _VERDICTS=store, _TOOLS=tools, _ENDED={"g"},
                   _host_output=lambda _c: host,
                   _DIGESTS=buildkey.Digests(at), _BUILD_KEYS={},
                   _ASKED={}, _DECIDED={},
                   _build_spec=lambda *_a: spec,
                   _python_builder=lambda: False):
            of = cases or [case]
            kept = runner._decide_builds(
                of, lambda c: arch, lambda c: "profile", qemu, peer,
                lambda c: boots, refused)
            for one in of:
                rec = {}
                runner._TIMING_LOCAL.rec = rec
                try:
                    results[one["name"]] = runner._skipped(one, arch)
                    if results[one["name"]] is None:
                        runner._build_asked(one, arch, "profile")
                        runner._built(one, image)
                        if boots and one["name"] not in refused:
                            try:
                                runner._passed_before(one, arch, qemu, image,
                                                      peer)
                            except runner.ToolError:
                                pass    # the case fails, as in a run
                    runner._note_verdict(rec, one, ok, None)
                finally:
                    runner._TIMING_LOCAL.rec = None
            with contextlib.redirect_stdout(said):
                runner._end_verdicts(("g",), narrowed)
        return [c["name"] for c in kept], results, store

    shutil.rmtree(base, ignore_errors=True)
    built, results, store = run()
    _need("a case the table does not know is handed to the builds",
          built == [name] and results[name] is None, built)
    built, results, store = run()
    headline = (results[name] or (0, "", 0))[1] or ""
    _need("a case whose build and verdict are known is not handed to the "
          "builds", built == [], built)
    _need("a case that is not built says it passed before, as a kept case "
          "does", results[name] is not None and results[name][0] is True
          and "passed before" in headline and name in headline, results)
    _need("a case that is not built is neither booted nor built in the "
          "run's counts", store.counts["ran"] == 0
          and store.builds["skipped"] == 1 and store.builds["known"] == 0,
          (store.counts, store.builds))
    built, results, store = run(spec=_spec(row={"name": name,
                                                "changed": True}))
    _need("a case whose key has changed is handed to the builds",
          built == [name], built)
    shutil.rmtree(base)
    run()
    built, results, store = run(narrowed=True)
    _need("a run that names cases with a store of its own skips as any",
          built == [], built)
    built, results, store = run(mode="whole")
    _need("a whole run hands every case to the builds",
          built == [name] and store.builds["agreed"] == 1, built)
    built, results, store = run(mode="off")
    _need("a run with no verdicts hands every case to the builds",
          built == [name] and not any(store.builds.values()), built)
    built, results, store = run(refused={name: "refused"})
    _need("a case whose inputs are refused is handed to the builds, to report "
          "it", built == [name], built)
    refusing = {**case, "expect_build_error": "x"}
    run(case=refusing)
    built, results, store = run(case=refusing)
    _need("a case built whatever the table says is handed to the builds",
          built == [name], built)
    shutil.rmtree(base)
    run()
    built, results, store = run(qemu=_write(qemu, "another emulator"))
    _need("a case is booted when the emulator is not the one that passed it",
          built == [name], built)
    _write(qemu, "emulator")
    shutil.rmtree(base)
    run(ok=False)
    built, _r, _s = run()
    _need("a case that failed is handed to the builds", built == [name],
          built)
    shutil.rmtree(base)
    net = {**case, "net": {"script": "ping"}}
    run(case=net)
    built, _r, _s = run(case=net)
    _need("a network case is not built when its peer is the one that passed "
          "it", built == [], built)
    built, _r, _s = run(case=net, peer=_write(peer, "another peer"))
    _need("a network case is built when the peer is not", built == [name],
          built)
    _write(peer, "peer")
    shutil.rmtree(base)
    # A case that runs a program on the host too is built when what the host
    # printed is not what it printed when the case passed.
    same = {**case, "same_as_host": {"package": "p", "prefix": "x",
                                     "then": "y"}}
    run(case=same)
    built, _r, _s = run(case=same)
    _need("a case that runs a program on the host is not built when the "
          "host's output is the one that passed it", built == [], built)
    built, _r, _s = run(case=same, host=(0, ["b"]))
    _need("a case is built when the host's output is not the one that passed "
          "it", built == [name], built)
    built, _r, _s = run(case=same, host=(1, ["a"]))
    _need("a case is built when the host's program ends otherwise than it "
          "did", built == [name], built)
    shutil.rmtree(base)
    run(boots=False)
    built, results, store = run(boots=False)
    _need("a case that is linked and not booted is not built the next time",
          built == [] and results[name] == (True, None, [])
          and store.builds["linked"] == 1, (built, results))
    built, results, store = run(boots=True)
    _need("and is built when the run boots it", built == [name], built)
    shutil.rmtree(base)
    cases = [case, {**case, "name": name + "_b"}]
    run(cases=cases)
    built, results, store = run(cases=cases)
    _need("every case is accounted for once, built or not",
          sorted(results) == sorted(c["name"] for c in cases)
          and built == [] and store.builds["skipped"] == 2, results)
    shutil.rmtree(base)
    # A case to boot whose verdict's key cannot be made is built.
    run()
    with _with(runner, _verdict_parts=lambda *a: (_ for _ in ()).throw(
            verdicts.VerdictError("no key"))):
        built, _r, store = run(boots=True)
    _need("a case that is to boot and whose verdict's key cannot be made is "
          "handed to the builds", built == [name], built)
    shutil.rmtree(base)
    # An answer of an earlier profile is given up.
    with _with(runner, _DECIDED={("arm64", "stale"): {"verdict": None}},
               _VERDICTS=verdicts.Store(base, "suite", "whole", "r")):
        runner._decide_builds([case], lambda c: arch, lambda c: "profile",
                              qemu, peer, lambda c: True)
        _need("the answers of an earlier profile are given up",
              not runner._DECIDED, runner._DECIDED)
    shutil.rmtree(base, ignore_errors=True)


def _check_ended(runner):
    """How a profile's cases end is held by name: the cases linked and not
    booted are the ones the profile does not boot."""
    wrong = runner._ended_wrong
    names = ["a", "b", "c", "d"]
    _need("a profile whose cases end as it boots them is right",
          wrong(names, {"a", "d"}, set(), {"b", "c"}, {"b", "c"}) is None)
    _need("a profile that links a case it boots is refused by its name",
          "linked and booted by it ['a']" in (wrong(
              names, {"d"}, set(), {"a", "b", "c"}, {"b", "c"}) or ""))
    _need("a profile that boots a case it does not is refused by its name",
          "not linked ['c']" in (wrong(
              names, {"a", "c", "d"}, set(), {"b"}, {"b", "c"}) or ""))
    _need("a case that failed to build is no case that was not linked",
          wrong(names, {"a", "d"}, {"c"}, {"b"}, {"b", "c"}) is None)
    _need("a case lost is refused by its name",
          "missing ['d']" in (wrong(names, {"a"}, set(), {"b", "c"},
                                    {"b", "c"}) or ""))
    _need("a case counted twice is refused by its name",
          "twice ['a']" in (wrong(names, {"a", "d"}, {"a"}, {"b", "c"},
                                  {"b", "c"}) or ""))
    _need("a profile whose cases to boot all ended as linked is refused by "
          "their names, so it is no pass with nothing booted or kept",
          "linked and booted by it ['a', 'b']" in (wrong(
              ["a", "b"], set(), set(), {"a", "b"}, set()) or ""))
    smoke = {"a"}
    cases = [{"name": "a"}, {"name": "b"}, {"name": "c"},
             {"name": "d", "expect_build_error": "x"}]
    for listed in (None, smoke):
        linked = runner._gate_linked_names(cases, listed)
        _need("the gate's profile links exactly the cases it does not boot",
              linked == {c["name"] for c in cases
                         if not runner._gate_boots(c, listed)},
              (listed, linked))
    _need("a smoke profile links the cases its list does not name",
          runner._gate_linked_names(cases, smoke) == {"b", "c"})
    with _with(runner, _s3_boots=lambda name: name == "a"):
        linked = runner._smoke_linked_names(
            [{"name": "a", "src": "x"}, {"name": "b", "src": "x"},
             {"name": "c", "board_only": "y"},
             {"name": "d", "expect_build_error": "x"}], False, [], False)
        _need("a board's smoke links the cases it does not boot",
              linked == {"b"}, linked)
        for what, full, wanted, esp32 in (("a full run", True, [], False),
                                          ("a run that names cases", False,
                                           ["a"], False),
                                          ("the ESP32's", False, [], True)):
            _need(f"{what} links no case", not runner._smoke_linked_names(
                [{"name": "b", "src": "x"}], full, wanted, esp32))


def _check_reads_run(runner, scratch):
    """The runner holds each case's builds to its key by what they read."""
    at = _make_tree(os.path.join(scratch, "readrun", "tree"))
    store = os.path.join(scratch, "readrun", "store")
    built = _key(at)
    arch = runner.ARCHES[0]
    read = {"dirs": ["pkg/top", "pkg/leaf"], "files": ["pkg/c/shared.c"]}
    wrong = {**read, "files": ["pkg/c/shared.c", "pkg/solo/main.saw"]}

    def run(*lines, key=True):
        shutil.rmtree(store, ignore_errors=True)
        os.makedirs(store)
        with open(os.path.join(store, buildstore.READ_LOG), "w") as f:
            f.writelines(json.dumps(line) + "\n" for line in lines)
        said = io.StringIO()
        base = verdicts.Store(os.path.join(scratch, "readrun", "v"), "s",
                              "gate", "r")
        with _with(runner, _STORE=store, _VERDICTS=base, _BUILD_KEYS={
                (runner._profile_name(arch), "it"): (built, "t")} if key
                else {}):
            with contextlib.redirect_stdout(said):
                failed = runner._check_reads()
            _need("what was asked is asked once", not runner._BUILD_KEYS)
        return failed, said.getvalue(), base.builds

    failed, out, builds = run(["pkg/top", "", "t", read])
    _need("a build that read what the key names holds",
          failed == 0 and builds["reads"] == 1 and not out, (failed, out))
    failed, out, builds = run(["pkg/top", "", "t", wrong])
    _need("a build that read what the key does not name fails by the file",
          failed == 1 and "pkg/solo/main.saw" in out and "it" in out, out)
    failed, out, builds = run(["pkg/top", "it", "t", wrong])
    _need("a mutant's build is held to the key of its own case's",
          failed == 1, out)
    for what, line in (("a mutant of another case", ["pkg/top", "other", "t",
                                                     wrong]),
                       ("a build for another triple", ["pkg/top", "", "u",
                                                       wrong]),
                       ("a build of another package", ["pkg/solo", "", "t",
                                                       wrong])):
        failed, out, builds = run(line)
        _need(f"{what} is not the case's", failed == 0 and builds["reads"] == 0
              and builds["unlisted"] == 1, (failed, out, builds))
    failed, out, builds = run(key=False)
    _need("a case with no key is not held", failed == 0 and builds["unlisted"]
          == 0)


def _check_environment(runner):
    """A run's name and where its store is are no input of a build; any other
    variable is, and no failure prints the value of one."""
    with _with(os, environ={**os.environ}):
        os.environ.pop("SOS_BUILD_PROBE", None)
        was = runner._build_env()
        for name in ("SAWTRACKER_RUN", "SOS_VERDICTS", "SOS_VERDICTS_DIR",
                     "BLADE_CACHE_DIR", "SOS_JOBS", "SOS_BUILD_STORE",
                     # what `suite_lock.sh` says of its wait
                     "SOS_LOCK_WAITED_S"):
            os.environ[name] = "another"
            _need(f"`{name}` is no input of a build",
                  runner._build_env() == was)
            del os.environ[name]
        os.environ["SOS_BUILD_PROBE"] = verdictcheck.PROBE
        now = runner._build_env()
        _need("any other variable is an input of a build", now != was)
        _need("a key says no value of the environment",
              verdictcheck.PROBE not in json.dumps(
                  verdicts.digest(now)))


def _check_descriptions(runner):
    """Every described image of the tree names packages that are there and
    files that are, so that its key can be made. The packages of a shard of the
    toolchain's programs are made first, as they are before a case's key is
    asked for."""
    for case in runner._gate_cases():
        if (case.get("suite") or {}).get("programs"):
            runner._sawlang_prepare(case, runner.REPO_ROOT)
    count = 0
    for name in sorted(os.listdir(os.path.join(runner.TESTS_DIR, "images"))):
        if not name.endswith(".toml"):
            continue
        path = os.path.join(runner.TESTS_DIR, "images", name)
        stated, others = buildkey.description_names(path, runner.REPO_ROOT)
        for pkg in stated:
            _need(f"{name} names a package that is there",
                  os.path.isfile(os.path.join(runner.REPO_ROOT, pkg,
                                              "Saw.toml")), pkg)
        count += 1
    _need("the tree has described images", count > 100, count)


def _check_espressif_rows(runner):
    """A case whose image has a package made of Espressif's files says so
    (`needs-espressif`): its key names the pin only then."""
    seen = 0
    suites = [runner._gate_cases(), runner._board_cases("esp32s3"),
              runner._board_cases("esp32")]
    for cases in suites:
        for case in cases:
            for board, image in (case.get("image_file") or {}).items():
                path = os.path.join(runner.TESTS_DIR, "images", image)
                packages, _others = buildkey.description_names(
                    path, runner.REPO_ROOT)
                for pkg in packages:
                    manifest = os.path.join(runner.REPO_ROOT, pkg, "Saw.toml")
                    if not os.path.isfile(manifest):
                        continue
                    with open(manifest) as f:
                        pinned = buildkey.PINNED in f.read()
                    if pinned:
                        seen += 1
                        _need(f"{case['name']} says it needs Espressif's "
                              f"files, as {pkg} is made of them",
                              case.get("needs_espressif"), board)
    _need("the tree has cases made of Espressif's files", seen > 10, seen)


def _check_resolution(runner):
    """The copy of the tree a case with package rows is built against is made
    for the cases that are built alone: the first reading of every case, for
    its key, is of the tree itself."""
    made = []
    arch = runner.ARCHES[0]
    mutant = {"name": "m", "root_pkg": "/t/p", "children": ["/t/c"],
              "rows": True}
    plain = {"name": "p", "root_pkg": "/t/p", "children": []}
    with _with(runner, _case_tree=lambda case: made.append(case["name"])
               or "/copy", _declared_inputs=lambda packager, pkg: [],
               _package_mutate=lambda case: case.get("rows")):
        runner._resolve_case(dict(mutant), arch, None, trees=False)
        _need("a case read for its key has no copy of the tree made",
              made == [], made)
        one = dict(mutant)
        runner._resolve_case(one, arch, None)
        _need("a case read to be built has its copy made",
              made == ["m"], (made, one))
        del made[:]
        refused = {"m": "stale", "p": "kept"}
        runner._resolve_built([dict(mutant), dict(plain)], lambda c: arch,
                              None, refused)
        _need("only a case with package rows has its tree copied once the "
              "builds are decided", set(made) == {"m"}, made)
        _need("a refusal of the first reading is given up for the second's, "
              "and no other", refused == {"p": "kept"}, refused)


def _check_callers(runner, source=inspect.getsource):
    """The two runs that build cases, the gate's and the boards', ask for a
    key before the build, hold the build's image to the table, and hold the
    builds' read lists to their keys at the end. Their bodies are closures,
    which a check cannot call, so this one reads their text."""
    for what, run, ask, build, image in (
            ("the gate's", runner._run_arch,
             r"_build_asked\(case, carch, profile\)", "_link_image(", "elf"),
            ("the boards'", runner._xtensa_smoke,
             r"_build_asked\(case, case_arch\(case\),\s*"
             r"profiles\[variant\(case\)\]\)",
             "flash, size, _end = build_flash(", "flash")):
        text = source(run)
        asked = [m.start() for m in re.finditer(ask, text)]
        _need(f"{what} run asks for the key of a case once, by the case's "
              "profile", len(asked) == 1, asked)
        held = [(m.start(), m.group(1)) for m in re.finditer(
            r"_built\(case, (\w+)\)", text)]
        _need(f"{what} run holds a case's build to the table once, by "
              f"`{image}`", [h[1] for h in held] == [image], held)
        built_at = text.find(build)
        _need(f"{what} run asks for the key before the build and holds the "
              "image after it",
              0 <= asked[0] < built_at < held[0][0] if built_at >= 0 else
              False, (asked, built_at, held))
        _need(f"{what} run holds the image before it asks for the verdict",
              held[0][0] < text.find("_passed_before("))
        _need(f"{what} run holds the builds' read lists to their keys",
              re.search(r"failed \+= _check_reads\(\)\n\s*_ENDED\.add", text),
              "no look at what the builds read")
    for what, run, skipped, kernels, owned, build in (
            ("the gate's", runner._run_arch, r"_skipped\(case, carch\)",
             "build_cases", r"_case_builds\(build_cases\)",
             "_build_kernels("),
            ("the boards'", runner._xtensa_smoke,
             r"_skipped\(case, case_arch\(case\)\)", "built_cases",
             r"_case_builds\(process_cases\)", "_build_kernel_sets(")):
        text = source(run)
        decided = [m.start() for m in re.finditer(r"_decide_builds\(", text)]
        _need(f"{what} run decides which cases are built once",
              len(decided) == 1, decided)
        peer = text.find("netpeer = _netpeer_binary(")
        _need(f"{what} run has the network peer before it decides",
              0 <= peer < decided[0], (peer, decided))
        _need(f"{what} run builds the kernels of the cases it builds",
              re.search(r"_build_kernels\([^)]*\b" + kernels + r"\b", text)
              or re.search(r"entries = \[c for c in " + kernels, text),
              "its kernels are of other cases")
        _need(f"{what} run builds the packages of the cases it builds",
              re.search(owned, text), owned)
        for phase in (build, owned.replace("\\", "")):
            at = text.find(phase)
            _need(f"{what} run decides before `{phase}`",
                  0 <= decided[0] < at, (decided, at))
        asked = [m.start() for m in re.finditer(skipped, text)]
        _need(f"{what} run asks whether a case was not built once",
              len(asked) == 1, asked)
        key = text.find("_build_asked(")
        _need(f"{what} run asks whether a case was not built before its key",
              0 <= asked[0] < key, (asked, key))
    for what, run, loop, expected in (
            ("the gate's", runner._run_arch, "_map_ordered(jobs, cases, "
             "run_case", "_gate_linked_names(cases, smoke)"),
            ("the boards'", runner._xtensa_smoke, "_map_ordered(jobs, cases, "
             "run_guarded", "_smoke_linked_names(cases, full, wanted, "
             "esp32)")):
        text = source(run)
        ended = [m.start() for m in re.finditer(r"_ended_wrong\(", text)]
        _need(f"{what} run holds how its cases ended to the profile, once",
              len(ended) == 1, ended)
        _need(f"{what} run does so after its last case",
              0 <= text.find(loop) < ended[0], loop)
        _need(f"{what} run says which cases it links from its profile alone",
              expected in text[ended[0]:ended[0] + 400], expected)
        _need(f"{what} run fails the profile that ended wrong",
              re.search(r"if wrong:\n.*\n\s*failed \+= 1",
                        text[ended[0]:], re.S), "the profile passes")
    _need("the gate's run takes what it boots from the profile's rule",
          "return _gate_boots(case, smoke)" in source(runner._run_arch))
    _need("the boards' run takes what it boots from the board",
          "boots = (lambda name: True) if esp32 else _s3_boots" in
          source(runner._xtensa_smoke))
    for what, run in (("the gate's", runner._run_arch),
                      ("the boards'", runner._xtensa_smoke)):
        text = source(run)
        _need(f"{what} run keeps the row of a case not built apart",
              text.find('rec.get("kept")') < text.find('rec.get("skipped")')
              < text.find('rec["booted"]')
              and 'rec["kind"] = "not-built"' in text, "the kind")
    _need("the gate's run builds the packages of the cases it builds",
          "processes_of(build_cases)" in source(runner._run_arch))
    for what, run in (("the gate's", runner._run_arch),
                      ("the boards'", runner._xtensa_smoke)):
        text = source(run)
        first = re.search(r"_resolve_cases\(.*?trees=False\)", text, re.S)
        _need(f"{what} run reads every case for its key without a copy of "
              "the tree", first and len(re.findall(
                  r"_resolve_cases\(", text)) == 1, "a reading makes copies")
        later = text.find("_resolve_built(")
        _need(f"{what} run copies the tree after the decision",
              text.find("_decide_builds(") < later, later)
    _need("the boards' run builds the cases of a package that is built",
          re.search(r"process_cases = \[c for c in process_cases if "
                    r"c\[\"name\"\] not in unbuilt\]\n",
                    source(runner._xtensa_smoke)))


def _check_glue(runner, scratch):
    """The runner's own spec of a build, over a copy of the tree: the parts a
    real case's key has move with what a real change touches."""
    at = os.path.join(scratch, "glue", "tree")
    shutil.rmtree(os.path.dirname(at), ignore_errors=True)
    os.makedirs(at)
    for name in ("kernel", "rt", "root", "hal", "tests", "drivers", "posix",
                 "tools", "espressif.pin"):
        source = os.path.join(runner.REPO_ROOT, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(at, name), symlinks=True,
                            copy_function=buildstore.clone,
                            ignore=shutil.ignore_patterns(".build", ".blade"))
        else:
            buildstore.clone(source, os.path.join(at, name))
    os.symlink(os.path.realpath(os.path.join(runner.REPO_ROOT, ".sawlang")),
               os.path.join(at, ".sawlang"))
    arch = runner.ARCHES[0]
    profile = runner._gate_profile(arch, "clang", "lld", "blade",
                                   os.path.join(scratch, "glue", "profile"))
    case = next(c for c in runner._gate_cases() if c["name"] == "data_init")
    own = runner._of_sawc("clang", arch["triple"])
    other = runner._of_sawc("clang", "another-target")
    names = {name: "d" for name in ("clang", "ld.lld", "llvm-objdump", "sawc",
                                    own, other)}
    clang = shutil.which("clang") or "clang"
    tools = types.SimpleNamespace(
        known=dict(names), seen={},
        programs=[("clang", clang, []), (own, clang, [])])
    root = os.path.realpath(os.path.join(runner.REPO_ROOT, ".sawlang"))

    def parts(**tweaks):
        with _with(runner, _TOOLS=tweaks.get("tools", tools),
                   tc=lambda: types.SimpleNamespace(root=root)):
            row = {**case, **tweaks.get("row", {})}
            return buildkey.make(buildkey.Digests(at),
                                 runner._build_spec(row, arch, profile)).parts

    was = parts()
    for what, part, rel in (
            ("a comment in the case's own package", "packages",
             "tests/data-init/Saw.toml"),
            ("a comment in the kernel", "kernel", "kernel/core/lib.saw"),
            ("the board's HAL", "kernel", "hal/riscv32/board.toml"),
            # A process links the runtime by a `path` dependency too.
            ("a comment in the runtime", "kernel and packages",
             "rt/common/src/lib.saw"),
            ("the image builder", "tools", "tools/sosimage/Saw.toml")):
        now = _edit(at, rel, parts)
        diff = sorted(p for p in was if was[p] != now[p])
        _need(f"in a real case's key, {what} changes `{part}` and no more",
              diff == part.split(" and "), diff)
    for what, rel in (("a file of the tree nobody reads", "Makefile"),
                      ("the other boards", "hal/arm64/board.toml"),
                      ("a test of another case", "tests/data-init/../child-bye/"
                                                 "Saw.toml")):
        if not os.path.exists(os.path.join(at, rel)):
            continue
        _need(f"in a real case's key, {what} changes no part",
              _edit(at, rel, parts) == was)
    for what, tweak, part in (
            ("the compiler", {"tools": types.SimpleNamespace(
                known={**names, "clang": "e"}, seen={},
                programs=tools.programs)}, "tools"),
            ("the clang that sawc runs", {"tools": types.SimpleNamespace(
                known={**names, own: "e"}, seen={},
                programs=tools.programs)}, "tools"),
            ("a key of the row", {"row": {"timeout_s": 99}}, "row")):
        now = parts(**tweak)
        diff = sorted(p for p in was if was[p] != now[p])
        _need(f"in a real case's key, {what} changes `{part}` and no more",
              diff == [part], diff)
    _need("in a real case's key, the clang that sawc runs for another target "
          "changes no part", parts(tools=types.SimpleNamespace(
              known={**names, other: "e"}, seen={},
              programs=tools.programs)) == was)
    try:
        parts(tools=types.SimpleNamespace(
            known={k: v for k, v in names.items() if k != own}, seen={},
            programs=tools.programs))
    except buildkey.Refused:
        pass
    else:
        raise CheckError("the builds' keys: a run that does not know the "
                         "clang that sawc runs made a key")


def _check_sawc_programs(runner, scratch):
    """The programs `sawc` names for a target are those of its record, a
    clang's stand-in told from the compiler behind it."""
    real = verdictcheck._write(os.path.join(scratch, "real-clang"), "x")
    shim = verdictcheck._write(
        os.path.join(scratch, "shim"),
        f"#!/bin/sh\n[ \"$1\" = -print-prog-name=clang ] && echo {real}\n")
    ar = verdictcheck._write(os.path.join(scratch, "ar"), "x")
    sawc = verdictcheck._write(
        os.path.join(scratch, "sawc"),
        f"#!/bin/sh\necho \"clang {shim}\"\necho \"ar {ar}\"\n"
        "echo \"triple $3\"\n")
    for path in (shim, sawc):
        os.chmod(path, 0o755)
    with _with(runner, tc=lambda: types.SimpleNamespace(
            sawc=lambda: [sawc], root=None)):
        found = runner._sawc_programs("some-target")
    _need("sawc's clang is the compiler behind the one it names, and its "
          "other programs are there too",
          found == [("clang", os.path.realpath(real)),
                    ("ar", os.path.realpath(ar))], found)


def _check_start(runner, scratch):
    """Every part of a run's key is told apart in the summary's words: a part
    is a name `buildkey.PARTS` has."""
    _need("the key has the parts the table's words are made of",
          set(buildkey.PARTS) == set(PARTS))


def _check_hosted(runner, scratch):
    """The list of the hosted packages is read whole, and its mistakes are
    refused by name."""
    at = _make_tree(os.path.join(scratch, "hosted"))

    def read(text):
        try:
            return [os.path.relpath(p, at) for p in
                    runner._hosted_packages(text, at)]
        except runner.ToolError as e:
            return str(e)
    said = read("# a comment\npkg/top  # why\n\npkg/leaf\n")
    _need("the hosted packages are read in the order of their list",
          said == ["pkg/top", "pkg/leaf"], said)
    said = read("pkg/top\npkg/gone\n")
    _need("a hosted package that is not there is refused by name",
          "pkg/gone is no package" in said, said)
    said = read("pkg/top\npkg/leaf\npkg/top\n")
    _need("a hosted package named twice is refused",
          "names pkg/top twice" in said, said)


def check(runner, scratch):
    os.makedirs(scratch, exist_ok=True)
    with _with(os, fsync=lambda _fd: None):
        _check_key(scratch)
        _check_reads_held(scratch)
        _check_table(scratch)
        _check_skip(scratch)
        _check_run(runner, scratch)
        _check_skipping(runner, scratch)
        _check_reads_run(runner, scratch)
    _check_always(runner)
    _check_environment(runner)
    _check_sawc_programs(runner, scratch)
    _check_descriptions(runner)
    _check_callers(runner)
    _check_ended(runner)
    _check_espressif_rows(runner)
    _check_resolution(runner)
    _check_hosted(runner, scratch)
    _check_start(runner, scratch)
    _check_glue(runner, scratch)


# ---------------------------------------------------------------------------
# Red
# ---------------------------------------------------------------------------

def check_red(runner, scratch):
    """`check` refuses a key, a table or a use with one rule broken, by that
    rule."""
    os.makedirs(scratch, exist_ok=True)
    real_make, real_opened = buildkey.make, verdicts._opened
    real_unnamed, real_store = buildkey.unnamed, verdicts.Store

    def without(part):
        def make(d, spec):
            built = real_make(d, spec)
            built.parts[part] = "the same"
            return built
        return make

    def blind(rel_prefix):
        """A `Digests` that cannot see below `rel_prefix`."""
        class Blind(buildkey.Digests):
            def _digest(self, kind, rel, make):
                found = super()._digest(kind, rel, make)
                return "blind" if self.rel(rel).startswith(rel_prefix) \
                    else found
        return Blind

    def no_sources(where, manifest, target):
        return []

    class Agrees(real_store):
        def built(self, profile, name, parts, files):
            return super().built(profile, name, parts, "f1")

    class Skips(real_store):
        """A store whose decision to skip a build has one rule broken."""
        broken = ""

        def _why_built(self, profile, name, parts, verdict_of):
            if self.mode != "gate" and self.broken != "any mode":
                return "the run builds every case"
            _key, path, found = self._entry(profile, name, parts)
            if found is None or (not found.get("image")
                                 and self.broken != "no image"):
                return "its build is not known"
            if self.broken != "no turn" and self.build_again(profile, name):
                return "its build is made again in its turn"
            try:
                asked = verdict_of(found.get("image"))
            except verdicts.VerdictError:
                return "it is booted, and its verdict's key cannot be made"
            if asked is not None:
                _vpath, kept, why = self._peek(*asked)
                if kept is None:
                    return ("it is booted, and its verdict is not kept "
                            f"({verdicts._NOT_KEPT[why]})")
            return path, asked

    class NoVerdict(real_store):
        """A store that skips a case whose build it knows, whatever its
        verdict."""

        def skip(self, profile, name, parts, verdict_of):
            if self.mode == "off":
                return None
            _key, path, found = self._entry(profile, name, parts)
            if self.mode != "gate" or found is None or not found.get("image"):
                self.reasons[(profile, name)] = "its build is not known"
                return None
            self.builds["skipped"] += 1
            try:
                asked = verdict_of(found["image"])
            except verdicts.VerdictError:
                self.reasons[(profile, name)] = "cannot be made"
                return None
            self.counts["kept"] += bool(asked)
            return {"verdict": ({"date": "", "run": "run 1", "detail": []}
                                if asked else None)}

    class KeepsFailed(real_store):
        def built_ok(self, settled):
            super().built_ok(settled)

    def opened(skip):
        def read(path, want):
            try:
                return real_opened(path, want)
            except verdicts.VerdictError as e:
                if skip not in str(e):
                    raise
                with open(path) as f:
                    body = json.load(f)
                body.pop("sum", None)
                return body
        return read

    for part, rule in (("row", "the case's row changes"),
                       ("profile", "the profile changes"),
                       ("packages", "a file of a package changes"),
                       ("image", "a build input a case gives changes"),
                       ("kernel", "the kernel's core changes"),
                       ("tools", "the image builder changes"),
                       ("env", "the environment changes"),
                       ("code", "a file of the runner changes")):
        with _with(buildkey, make=without(part)):
            _must_fail(f"the key without `{part}`", rule,
                       lambda: _check_key(scratch))
    real_board = runner._board_cases

    def unflagged(target):
        return [{k: v for k, v in c.items() if k != "needs_espressif"}
                for c in real_board(target)]
    with _with(runner, _board_cases=unflagged):
        _must_fail("the radio cases not saying what they are made of",
                   "says it needs Espressif's files",
                   lambda: _check_espressif_rows(runner))
    real_resolve, real_built = runner._resolve_case, runner._resolve_built
    with _with(runner, _resolve_case=lambda c, a, p, trees=True:
               real_resolve(c, a, p, True)):
        _must_fail("every reading making its copy of the tree",
                   "a case read for its key has no copy",
                   lambda: _check_resolution(runner))
    with _with(runner, _resolve_built=lambda cases, *a, **k: real_built(
            [{**c, "rows": True} for c in cases], *a, **k)):
        _must_fail("every case copied once the builds are decided",
                   "only a case with package rows has its tree copied",
                   lambda: _check_resolution(runner))
    with _with(runner, _resolve_built=lambda cases, arch_of, packager,
               refused, jobs=1: real_built(cases, arch_of, packager, dict(
                   refused), jobs)):
        _must_fail("a refusal of the first reading kept",
                   "a refusal of the first reading is given up",
                   lambda: _check_resolution(runner))
    with _with(runner, _moves_inputs=lambda case: False):
        _must_fail("a case's own rows not asked whether they move its inputs",
                   "a case whose own rows change what it is made of",
                   lambda: _check_always(runner))
    follow = buildkey._follow
    with _with(buildkey, _follow=lambda d, rel, search: set()
               if rel.endswith(".s") else follow(d, rel, search)):
        _must_fail("a source of the assembler's own extension not read",
                   "C that brings in a file by a way the key does not follow",
                   lambda: _check_key(scratch))
    closure = buildkey._closure
    for what, rule, broken in (
            ("the includes of a C file not followed",
             "a header beside the C a manifest names",
             lambda d, rel, search: set()),
            ("the includes of a source in the package not followed",
             "a file beside a package that a source in it includes",
             lambda d, rel, search: (closure(d, rel, search)
                                     if rel != "pkg/top/own.c" else set())),
            ("the C file's directory held whole",
             "a file beside the C a manifest names that it does not include",
             lambda d, rel, search: closure(d, rel, search) | {
                 os.path.join(os.path.dirname(rel), n) for n in os.listdir(
                     os.path.join(d.root, os.path.dirname(rel)))})):
        with _with(buildkey, _closure=broken):
            _must_fail(what, rule, lambda: _check_key(scratch))
    package = buildkey._package

    def whole_beside(d, pkg, triple):
        found, dirs, files = package(d, pkg, triple)
        return found, dirs | {"pkg/c"}, files
    with _with(buildkey, _package=whole_beside):
        _must_fail("the C file's directory covered whole by the reads",
                   "a file beside the C a manifest names",
                   lambda: _check_reads_held(scratch))
    names = buildkey.description_names

    def with_runtime(path, root):
        found, others = names(path, root)
        return sorted({*found, buildkey.STD_RUNTIME}), others
    class Blind:
        """`tomllib` that leaves out what a description extends."""
        @staticmethod
        def load(f):
            found = tomllib.load(f)
            found.get("image", {}).pop("extends", None)
            return found
    with _with(buildkey, tomllib=Blind):
        _must_fail("a description read without its base",
                   "a description's base changes `image`",
                   lambda: _check_key(scratch))
    with _with(buildkey, description_names=with_runtime):
        _must_fail("every description given the std runtime",
                   "to an image that has none",
                   lambda: _check_key(scratch))
    for what, rule, values in (
            ("the std runtime not named", "the runtime a std program is "
             "built over", {"STD_RUNTIME": "pkg/solo"}),
            ("the std floor not named", "the board's script a std program is "
             "linked through", {"STD_FLOOR": ()})):
        with _with(buildkey, **values):
            _must_fail(what, rule, lambda: _check_key(scratch))
    script = buildkey._script
    for what, rule, broken in (
            ("a linker script left out", "a linker script beside a package",
             lambda d, where, name: []),
            ("a linker script's own INCLUDE not followed",
             "a script that a linker script includes",
             lambda d, where, name: script(d, where, name)[:1])):
        with _with(buildkey, _script=broken):
            _must_fail(what, rule, lambda: _check_key(scratch))
    with _with(buildkey, UNTOLD=re.compile(r"\.include\b")):
        _must_fail("a file the assembler takes in whole not looked for",
                   "C that brings in a file by a way the key does not follow",
                   lambda: _check_key(scratch))
    with _with(buildkey, BUILDER_OWN=()):
        _must_fail("the image builder's tests part of its digest",
                   "a test of the image builder changes no part",
                   lambda: _check_key(scratch))
    with _with(buildstore, named_sources=no_sources):
        _must_fail("the C beside a package left out",
                   "the C a manifest names beside its package",
                   lambda: _check_key(scratch))
    for prefix, rule in ((".sawlang/std", "the sawlang checkout's std"),
                         ("tools/sosimage", "the image builder"),
                         ("root", "the stock root")):
        with _with(buildkey, Digests=blind(prefix)):
            _must_fail(f"`{prefix}` left out of the key", rule,
                       lambda: _check_key(scratch))
    with _with(buildkey.Digests, external=lambda self, path: "blind"):
        _must_fail("a tool's headers not read", "a change of a tool's headers",
                   lambda: _check_key(scratch))
    with _with(buildkey, unnamed=lambda read, built: real_unnamed(
            {**read, "outside": []}, built)):
        _must_fail("what a build read outside the tree not looked at",
                   "a file outside the tree and the tools'",
                   lambda: _check_reads_held(scratch))
    with _with(buildkey, WHOLE=("kernel", "rt", "root")):
        _must_fail("each runtime part of every kernel",
                   "a runtime the case is not made of",
                   lambda: _check_key(scratch))
    with _with(buildkey, WHOLE=("kernel", "rt/common", "rt/common_c",
                                "rt/main")):
        _must_fail("the stock root left out of what is whole",
                   "the stock root", lambda: _check_key(scratch))
    with _with(buildkey, SAWLANG=("std", "libs", "runtime")):
        _must_fail("Blade's sources left out of the sawlang checkout's",
                   "Blade's sources", lambda: _check_key(scratch))
    with _with(buildkey, unnamed=lambda read, built: []):
        _must_fail("every read named", "a file of the tree the key does not "
                   "name", lambda: _check_reads_held(scratch))
    with _with(buildkey, unnamed=lambda read, built: []):
        _must_fail("the run's look at what builds read", "a build that read "
                   "what the key does not name fails",
                   lambda: _check_reads_run(runner, scratch))
    with _with(runner, _read_lists=lambda: []):
        _must_fail("the run's lists of what builds read lost",
                   "a build that read what the key names holds",
                   lambda: _check_reads_run(runner, scratch))
    with _with(buildkey, unnamed=lambda read, built: real_unnamed(
            {**read, "files": [f for f in read["files"]
                               if not f.startswith(".sawlang")]}, built)):
        _must_fail("the checkout's files not looked at",
                   "a file of the checkout's compiler",
                   lambda: _check_reads_held(scratch))
    with _with(buildkey, unnamed=lambda read, built: real_unnamed(
            {**read, "dirs": []}, built)):
        _must_fail("the packages' directories not looked at",
                   "a package the key does not name is found",
                   lambda: _check_reads_held(scratch))
    with _with(buildkey, unnamed=lambda read, built: real_unnamed(
            {**read, "files": [f.replace(".build/", "gen/") for f
                               in read["files"]]}, built)):
        _must_fail("what a build made taken for an input",
                   "a build that reads what the key names",
                   lambda: _check_reads_held(scratch))
    for what, broken, rule in (
            ("digests not compared", {"Store": Agrees},
             "a build whose files differ from the table's"),
            ("the entry's key not looked at",
             {"_opened": opened("is of key")}, "an entry that is another "
             "key's"),
            ("the entry's sum not looked at",
             {"_opened": opened("its sum")}, "an entry that is changed"),
            ("the entry's parts not looked at",
             {"_opened": opened("is of parts")},
             "an entry that is of other parts")):
        with _with(verdicts, **broken):
            _must_fail(what, rule, lambda: _check_table(scratch))
    with _with(verdicts, **{"Store": types.new_class(
            "Published", (real_store,), {}, lambda ns: ns.update(
                built_ok=lambda self, settled: None))}):
        _must_fail("no entry ever published", "a build whose key the table "
                   "has", lambda: _check_table(scratch))
    with _with(verdicts, Store=types.new_class(
            "Unfinished", (real_store,), {}, lambda ns: ns.update(
                finish=lambda self, complete: None))):
        _must_fail("nothing published at the end", "a build whose key the "
                   "table has", lambda: _check_table(scratch))
    with _with(verdicts, Store=types.new_class(
            "AtOnce", (real_store,), {}, lambda ns: ns.update(
                built_ok=lambda self, settled: (
                    real_store.built_ok(self, settled),
                    [verdicts._place(p, t) for p, t in self.pending
                     if t is not None]) and None))):
        _must_fail("published at once", "a run that is killed publishes "
                   "nothing", lambda: _check_table(scratch))
    class Swallows(real_store):
        """A store that reads a verdict whose key cannot be made as one for
        a case that is not booted."""

        def _why_built(self, profile, name, parts, verdict_of):
            def quiet(image):
                try:
                    return verdict_of(image)
                except verdicts.VerdictError:
                    return None
            return real_store._why_built(self, profile, name, parts, quiet)
    with _with(verdicts, Store=Swallows):
        _must_fail("a verdict whose key cannot be made taken for a case "
                   "never booted", "a case to boot whose verdict's key "
                   "cannot be made is built",
                   lambda: _check_skip(scratch))
    with _with(os, utime=lambda *a, **k: None):
        _must_fail("the entries of builds not touched", "a build the table "
                   "is asked for is touched", lambda: _check_skip(scratch))
    for broken, rule in (
            ("any mode", "a whole run builds every case"),
            ("no image", "an entry made before the table kept the image's "
             "digest is built"),
            ("no turn", "a case whose build's turn it is, is built again"),
            ):
        with _with(verdicts, Store=type("Skip", (Skips,), {"broken": broken})):
            _must_fail(f"the skipping with `{broken}` broken", rule,
                       lambda: _check_skip(scratch))
    with _with(verdicts, Store=NoVerdict):
        _must_fail("a case skipped whatever its verdict",
                   "a case is built when its verdict's key is new",
                   lambda: _check_skip(scratch))
    real_skip = real_store.skip

    def no_count(self, *a):
        found = real_skip(self, *a)
        if found is not None:
            self.builds["skipped"] -= 1
        return found
    with _with(real_store, skip=no_count):
        _must_fail("a case that is not built not counted",
                   "a case that is not built is counted as kept",
                   lambda: _check_skip(scratch))
    real_built, real_asked, real_note = (runner._built, runner._build_asked,
                                         runner._note_verdict)
    real_decide, real_skipped, real_parts = (
        runner._decide_builds, runner._skipped, runner._verdict_parts)
    with _with(runner, _decide_builds=lambda cases, *a, **k: list(cases)):
        _must_fail("nothing ever skipped", "is not handed to the builds",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _decide_builds=lambda cases, arch_of, profile_of,
               qemu, peer, boots, refused=(): real_decide(
                   cases, arch_of, profile_of, qemu, peer, boots, ())):
        _must_fail("a refused case decided like any other",
                   "whose inputs are refused is handed to the builds",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _decide_builds=lambda cases, arch_of, profile_of,
               qemu, peer, boots, refused=(): real_decide(
                   cases, arch_of, profile_of, qemu, peer,
                   lambda case: False, refused)):
        _must_fail("every case decided as one that is not booted",
                   "that is not built says it passed before",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _skipped=lambda case, arch: None):
        _must_fail("the answer of a case not built lost",
                   "that is not built says it passed before",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _verdict_parts=lambda case, arch, qemu, files:
               real_parts(case, arch, qemu, {k: v for k, v in files.items()
                                             if k != "peer"})):
        _must_fail("the peer left out of a skipped case's verdict",
                   "a network case is built when the peer is not",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _tree_in=lambda image: None):
        _must_fail("an image not searched for the tree's path",
                   "an image that holds the path of the tree is refused",
                   lambda: _check_run(runner, scratch))
    with _with(runner, _verdict_parts=lambda case, arch, qemu, files:
               real_parts({k: v for k, v in case.items()
                           if k != "same_as_host"}, arch, qemu, files)):
        _must_fail("the host's output left out of a skipped case's verdict",
                   "a case is built when the host's output is not",
                   lambda: _check_skipping(runner, scratch))
    with _with(runner, _always_built=lambda case, arch: None):
        _must_fail("no case built whatever the table says",
                   "a case built whatever the table says is handed",
                   lambda: _check_skipping(runner, scratch))
    real_ended = runner._ended_wrong
    for what, rule, broken in (
            ("the names of the cases linked not looked at",
             "a profile that links a case it boots",
             lambda n, p, f, l, e: real_ended(n, p, f, l, l)),
            ("a case that failed counted as passed",
             "a case that failed to build",
             lambda n, p, f, l, e: real_ended(n, set(p) | set(f), set(), l,
                                              e)),
            ("the count of the cases not looked at",
             "a case lost is refused",
             lambda n, p, f, l, e: None if len(set(p) | set(f) | set(l))
             < len(n) else real_ended(n, p, f, l, e))):
        with _with(runner, _ended_wrong=broken):
            _must_fail(what, rule, lambda: _check_ended(runner))
    with _with(runner, _gate_boots=lambda case, smoke: False):
        _must_fail("the gate's profile booting nothing",
                   "the gate's profile links exactly the cases it does not "
                   "boot", lambda: _check_ended(runner))
    with _with(runner, _gate_linked_names=lambda cases, smoke: set()):
        _must_fail("the gate's profile linking nothing",
                   "the gate's profile links exactly the cases it does not "
                   "boot", lambda: _check_ended(runner))
    with _with(runner, _smoke_linked_names=lambda *a: set()):
        _must_fail("a board's smoke linking nothing",
                   "a board's smoke links the cases it does not boot",
                   lambda: _check_ended(runner))

    def lenient(case, image):
        try:
            return real_built(case, image)
        except runner.ToolError:
            return None
    with _with(runner, _built=lenient):
        _must_fail("a build that differs let by", "an image that differs "
                   "from the table's is refused",
                   lambda: _check_run(runner, scratch))
    with _with(runner, _note_verdict=lambda rec, c, _ok, *a: real_note(
            rec, c, True, *a)):
        _must_fail("every case a pass", "a case that failed leaves no entry",
                   lambda: _check_run(runner, scratch))
    class Unchanged(verdicts.Tools):
        def changed(self):
            return []
    with _with(verdicts, Tools=Unchanged):
        _must_fail("no look at the tools at the end",
                   "a run whose tools changed leaves no entry",
                   lambda: _check_run(runner, scratch))

    def always_asks(case, arch, profile):
        return real_asked({k: v for k, v in case.items()
                           if k != "expect_build_error"}, arch, profile)
    with _with(runner, _build_asked=always_asks):
        _must_fail("a case built whatever the table says asking it",
                   "never asks the table",
                   lambda: _check_run(runner, scratch))
    with _with(runner, ALWAYS_BUILT={**runner.ALWAYS_BUILT,
                                     "renamed_key": "a reason"}):
        _must_fail("a key of the always-built that no row has",
                   "is a key of a row", lambda: _check_always(runner))
    with _with(runner, ALWAYS_BUILT={**runner.ALWAYS_BUILT,
                                     "expect_build_error": ""}):
        _must_fail("an always-built case with no reason", "has a reason",
                   lambda: _check_always(runner))
    with _with(runner, FROM_FILES={}):
        _must_fail("the described cases built from files not always built",
                   "held to the build of its description",
                   lambda: _check_always(runner))
    headers = buildkey.named_headers
    for what, rule, less in (
            ("a manifest's header directories left out",
             "a header in a directory a manifest names changes",
             lambda *a: ([], headers(*a)[1])),
            ("the headers of C flags left out",
             "a header a C flag puts ahead of a source changes",
             lambda *a: (headers(*a)[0], []))):
        with _with(buildkey, named_headers=less):
            _must_fail(what, rule, lambda: _check_key(scratch))
    with _with(runner, ENV_NOT_INPUT=runner.ENV_NOT_INPUT[1:]):
        _must_fail("a run's name an input of a build", "`SAWTRACKER_RUN` is "
                   "no input", lambda: _check_environment(runner))
    with _with(runner, ENV_NOT_INPUT=tuple(
            n for n in runner.ENV_NOT_INPUT if n != "SOS_LOCK_WAITED_S")):
        _must_fail("the wait for the lock an input of a build",
                   "`SOS_LOCK_WAITED_S` is no input",
                   lambda: _check_environment(runner))
    spec = runner._build_spec
    def forgets(*a):
        found = spec(*a)
        found["tools"] = {k: v for k, v in found["tools"].items()
                          if " of sawc for " not in k}
        return found
    with _with(runner, _build_spec=forgets):
        _must_fail("the clang that sawc runs left out of the key",
                   "the clang that sawc runs changes `tools`",
                   lambda: _check_glue(runner, scratch))
    with _with(runner, ENV_NOT_INPUT=()):
        _must_fail("every variable an input", "is no input of a build",
                   lambda: _check_environment(runner))
    for what, rule, edit in (
            ("the key asked for after the build",
             "asks for the key before the build and holds the image after",
             lambda t: re.sub(r"_build_asked\(", "None(", t)
             + "\n    _build_asked(case, carch, profile)\n"
             "    _build_asked(case, case_arch(case),\n"
             "                 profiles[variant(case)])"),
            ("the held build's image another file",
             "holds a case's build to the table once, by",
             lambda t: re.sub(r"_built\(case, (\w+)\)",
                              "_built(case, netpeer)", t)),
            ("the image never held to the table",
             "holds a case's build to the table once",
             lambda t: re.sub(r"_built\(case, \w+\)", "None", t)),
            ("the key never asked for", "asks for the key of a case once",
             lambda t: re.sub(r"_build_asked\(", "None(", t)),
            ("the read lists not held to the keys",
             "holds the builds' read lists to their keys",
             lambda t: t.replace("failed += _check_reads()", "pass")),
            ("the kernels of every case", "builds the kernels of the cases it "
             "builds",
             lambda t: t.replace("[*build_cases, {", "[*cases, {").replace(
                 "c in built_cases", "c in built")),
            ("the packages of every case", "builds the packages of the cases "
             "it builds",
             lambda t: t.replace("_case_builds(build_cases)",
                                 "_case_builds(cases)").replace(
                 "_case_builds(process_cases)", "_case_builds(built)")),
            ("the decision after the kernels", "decides before",
             lambda t: t.replace("_decide_builds(", "None(")
             + "\n    _decide_builds(\n"),
            ("no decision", "decides which cases are built once",
             lambda t: t.replace("_decide_builds(", "None(")),
            ("two decisions", "decides which cases are built once",
             lambda t: t + "\n    _decide_builds(\n"),
            ("the peer after the decision", "has the network peer before it "
             "decides",
             lambda t: t.replace("netpeer = _netpeer_binary(",
                                 "peer = _netpeer_binary(")
             + "\n    netpeer = _netpeer_binary(blade_bin)"),
            ("the copies made at the first reading", "reads every case for "
             "its key without a copy",
             lambda t: t.replace("trees=False", "trees=True")),
            ("the copies made before the decision", "copies the tree after "
             "the decision",
             lambda t: "_resolve_built(\n" + t.replace("_resolve_built(",
                                                        "None(")),
            ("no look at a case not built", "asks whether a case was not "
             "built once", lambda t: t.replace("_skipped(", "None(")),
            ("the look at a case not built after its key",
             "asks whether a case was not built before its key",
             lambda t: t.replace("_skipped(", "None(")
             + "\n    _skipped(case, carch)"
             "\n    _skipped(case, case_arch(case))"),
            ("the end of the profile never held", "holds how its cases ended "
             "to the profile, once",
             lambda t: t.replace("_ended_wrong(", "None(")),
            ("the end of the profile held before its cases",
             "does so after its last case",
             lambda t: "_ended_wrong(\n" + t.replace("_ended_wrong(",
                                                      "None(")),
            ("the cases linked told from the run's own list",
             "says which cases it links from its profile alone",
             lambda t: re.sub(r"_(gate|smoke)_linked_names\(", "set(", t)),
            ("a profile that ended wrong let by", "fails the profile that "
             "ended wrong",
             lambda t: t.replace("failed += 1\n", "pass\n")),
            ("the gate's boots of its own", "takes what it boots from the "
             "profile's rule",
             lambda t: t.replace("return _gate_boots(case, smoke)",
                                 "return False")),
            ("the smoke's boots of its own", "takes what it boots from the "
             "board",
             lambda t: t.replace("boots = (lambda name: True) if esp32 else "
                                 "_s3_boots", "boots = lambda name: False")),
            ("the row of a case not built as a booted one", "keeps the row of "
             "a case not built apart",
             lambda t: t.replace('rec.get("skipped")', 'rec.get("never")')),
            ("the packages of every case built", "builds the packages of the "
             "cases it builds",
             lambda t: t.replace("processes_of(build_cases)",
                                 "processes_of(cases)")),
            ("the cases of a package not held to the build", "builds the "
             "cases of a package that is built",
             lambda t: t.replace("not in unbuilt]", "not in []]")),
            ("the image held after the verdict was asked for",
             "holds the image before it asks for the verdict",
             lambda t: re.sub(r"_built\(case, \w+\)", "None", t)
             + "\n_passed_before()\n_built(case, "
             + re.search(r"_built\(case, (\w+)\)", t).group(1) + ")")):
        _must_fail(what, rule, lambda: _check_callers(
            runner, lambda f: edit(inspect.getsource(f))))


def _must_fail(what, rule, check_it):
    try:
        check_it()
    except CheckError as e:
        if rule in str(e):
            return
        raise CheckError(f"the builds' keys' check with {what} failed, but "
                         f"not by {rule!r}: {e}")
    raise CheckError(f"the builds' keys' check passed {what}")
