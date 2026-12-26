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
import types

import buildkey
import buildstore
import verdicts
import verdictcheck

CheckError = verdictcheck.CheckError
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
    "root/Saw.toml": '[package]\nname = "root"\n',
    "hal/x/kernel/lib.saw": "the board", "hal/y/kernel/lib.saw": "another",
    "tests/k/main.saw": "entry", "tests/j/main.saw": "another entry",
    "pkg/leaf/Saw.toml": '[package]\nname = "leaf"\n',
    "pkg/leaf/lib.saw": "leaf",
    "pkg/top/Saw.toml": '[package]\nname = "top"\n[dependencies]\n'
                        'leaf = { path = "../leaf" }\n[native]\n'
                        'c-sources = ["../c/shared.c"]\n'
                        'include-dirs = ["../inc"]\n'
                        'c-flags = ["-w", "-include", "../ahead/first.h"]\n',
    "pkg/inc/i.h": "a header by its directory",
    "pkg/ahead/first.h": "a header ahead of each source",
    "pkg/ahead/other.h": "one beside it that no flag names",
    "pkg/top/main.saw": "top", "pkg/c/shared.c": "int x;", "pkg/c/shared.h": "header",
    "pkg/pin/Saw.toml": '[package]\nname = "pin"\n[native]\nc-sources = ["../../.espressif/e.c"]\n',
    "pkg/solo/Saw.toml": '[package]\nname = "solo"\n',
    "pkg/solo/main.saw": "solo",
    "tests/images/d.toml": 'format = 1\n[root]\npackage = "stock"\n'
                           '[[process]]\nname = "a"\n'
                           'package = "sawos:pkg/top"\n'
                           'inputs = { k = "tests/data.bin" }\n',
    "tests/data.bin": "data",
    "tools/sosimage/src/m.saw": "builder",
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
            ("a header in a directory a manifest names", "packages",
             "pkg/inc/i.h"),
            ("a header a C flag puts ahead of a source", "packages",
             "pkg/ahead/first.h"),
            ("a manifest", "packages", "pkg/top/Saw.toml"),
            ("the kernel's core", "kernel", "kernel/core/a.saw"),
            ("the kernel's numbers", "kernel", "kernel/abi/b.saw"),
            ("the runtime", "kernel", "rt/common/c.saw"),
            ("the stock root", "kernel", "root/d.saw"),
            ("the profile's board", "kernel", "hal/x/kernel/lib.saw"),
            ("the image builder", "tools", "tools/sosimage/src/m.saw"),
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
                      ("a header no flag names", "pkg/ahead/other.h"),
                      ("a package the case is not made of", "pkg/solo/main.saw"),
                      ("another board", "hal/y/kernel/lib.saw"),
                      ("another entry", "tests/j/main.saw"),
                      ("the compiler's own sources", ".sawlang/compiler/c.py")):
        _need(f"{what} changes no part of the key",
              _edit(at, rel, lambda: _key(at)).parts == was.parts)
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
    _write(image, "image")
    shutil.rmtree(base)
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
    _need("the summary says how many would not have been built",
          any("builds: 1 of 1 cases have the key" in line
              for line in run()[1].summary()))
    shutil.rmtree(base)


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
    files that are, so that its key can be made."""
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


def check(runner, scratch):
    os.makedirs(scratch, exist_ok=True)
    with _with(os, fsync=lambda _fd: None):
        _check_key(scratch)
        _check_reads_held(scratch)
        _check_table(scratch)
        _check_run(runner, scratch)
        _check_reads_run(runner, scratch)
    _check_always(runner)
    _check_environment(runner)
    _check_sawc_programs(runner, scratch)
    _check_descriptions(runner)
    _check_callers(runner)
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
    with _with(buildkey, WHOLE=("kernel", "rt")):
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
    real_built, real_asked, real_note = (runner._built, runner._build_asked,
                                         runner._note_verdict)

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
