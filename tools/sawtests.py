#!/usr/bin/env python3
"""The programs of sawlang's own tests, run here: what the runner needs to
hold them to their headers.

The toolchain's tree holds the programs (`tests/corpus`, `compiler/tests/run`),
and none of them is copied into this one. `tools/sawsort` sorts them and writes
`tests/sawlang/programs.toml`, which says of every program where it runs: the
gate's shard (`gate`), the whole set on demand (`whole`) or not here (`none`,
with the rule that put it there). This module

  - reads that list and holds its names to the toolchain's tree, so a program
    the list lacks, or one it names that is gone, is a failure (`check_names`);
  - reads a program's header (`read_directives`), in both dialects: a corpus
    program's `// EXPECT: ...` lines, and the `// prints:`, `// exits:`,
    `// stderr:` and `// panics:` lines of `compiler/tests/run`;
  - holds a program's run to its header (`judge_program`): its end, its
    standard output, its standard error and its panic;
  - makes what a shard is built from (`materialize`): a package for each
    program, the list `posixrun` reads and the image description;
  - judges a shard's transcript (`judge`), in the shape `posixsuite` judges
    the C library's: a program the guest did not run, one that ended another
    way than its header says, and an expected failure that passes.

A program's package holds the program's text as `src/main.saw`, so the file
name in a panic's text or a task dump is read as `main.saw`: a directive that
names `NAME.saw:LINE` is held to the line and the message, with the program's
own file name taken for `main.saw`.

The headers' compile-time directives (`EXPECT-IR-*`, `EXPECT-WARNING-*`,
`LINT-FLAGS`, `EXPECT-SYMBOL-UNDEFINED`, `EXPECT-OBJECT-MAX-BYTES`) are not
held here: the program runs, and what only the compiler can show is the
toolchain's own lane's.
"""

import os
import re
import shutil
import threading
import tomllib

import posixsuite

LIST = os.path.join("tests", "sawlang", "programs.toml")
EXPECTED = os.path.join("tests", "sawlang", "expected.toml")
GATE_LIST = os.path.join("tests", "sawlang", "gate.list")
GATE_IMAGE = os.path.join("tests", "images", "sawlang_gate_arm64.toml")
# Where a shard's packages are made, under the tree's `.build`.
WORK = os.path.join(".build", "sawlang")
PLACES = ("gate", "whole", "none")
GUARD_S = 40
# The directives a header may state, each as spelled before its colon.
KNOWN = ("EXPECT", "EXPECT-EXIT", "EXPECT-OUTPUT", "EXPECT-OUTPUT-CONTAINS",
         "EXPECT-STDERR-CONTAINS", "EXPECT-PANIC-CONTAINS",
         "EXPECT-ERROR-CONTAINS", "EXPECT-ERROR-RULE", "EXPECT-ERROR-ABSENT",
         "EXPECT-IR-CONTAINS", "EXPECT-IR-ABSENT", "EXPECT-SYMBOL-UNDEFINED",
         "EXPECT-OBJECT-MAX-BYTES", "EXPECT-WARNING-CONTAINS",
         "EXPECT-NO-WARNINGS", "LINT-FLAGS", "COMPILE-FLAGS", "XFAIL")
RUN_LINES = ("prints", "exits", "stderr", "panics")
_SPELLED = re.compile(r"^\s*//\s*((?:EXPECT|XFAIL|COMPILE)[A-Z0-9-]*)(?::|\s*$)")
_RUN = re.compile(r"^//\s*(prints|exits|stderr|panics|due|refuses):\s?(.*)$")
_LOCATION = re.compile(r"[\w./-]+\.saw:\d+(?::\d+)?")


class SawtestsError(Exception):
    pass


# -- the list -----------------------------------------------------------------

def read_list(path):
    """The list: [{place, rule, paths}], in the file's order. A group of
    another place, one without a rule, a path twice and an unknown key are
    refused."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    if doc.get("format") != 1 or set(doc) - {"format", "group"}:
        raise SawtestsError(f"{path}: `format = 1` and `[[group]]` tables are "
                            f"all it holds")
    seen = {}
    groups = []
    for n, group in enumerate(doc.get("group", []), 1):
        where = f"{path}: group {n}"
        if set(group) != {"place", "rule", "paths"}:
            raise SawtestsError(f"{where}: a group has `place`, `rule` and "
                                f"`paths`, not {sorted(group)}")
        if group["place"] not in PLACES:
            raise SawtestsError(f"{where}: place {group['place']!r} is not "
                                f"one of {PLACES}")
        if not isinstance(group["rule"], str) or not group["rule"].strip():
            raise SawtestsError(f"{where}: a group states the rule that put "
                                f"it there")
        for p in group["paths"]:
            if p in seen:
                raise SawtestsError(f"{where}: {p!r} is also in group "
                                    f"{seen[p]}")
            seen[p] = n
        groups.append(group)
    return groups


def placed(groups):
    """{path: (place, rule)}."""
    return {p: (g["place"], g["rule"]) for g in groups for p in g["paths"]}


def tree_programs(toolchain):
    """The programs of the toolchain's tree, as paths from its top, sorted:
    every `.saw` of `tests/corpus` outside a directory that holds modules, and
    each `.saw` of `compiler/tests/run` itself. `sawsort` reads the same."""
    out = []
    corpus = os.path.join(toolchain, "tests", "corpus")
    for root, _dirs, files in os.walk(corpus):
        rel = "/" + os.path.relpath(root, corpus).replace(os.sep, "/") + "/"
        if "/modules/" in rel or "/module_tests/" in rel:
            continue
        for name in files:
            if name.endswith(".saw"):
                out.append(os.path.relpath(os.path.join(root, name),
                                           toolchain).replace(os.sep, "/"))
    run = os.path.join(toolchain, "compiler", "tests", "run")
    for name in os.listdir(run):
        if name.endswith(".saw") and os.path.isfile(os.path.join(run, name)):
            out.append(f"compiler/tests/run/{name}")
    return sorted(out)


def check_names(groups, toolchain):
    """The list's names are the toolchain's programs, by names alone: a
    program the tree has and the list lacks, and one the list names that the
    tree has not, each refused by its path. Anything about a program's
    contents is the sorter's, run again."""
    listed = set(placed(groups))
    tree = set(tree_programs(toolchain))
    missing = sorted(tree - listed)
    gone = sorted(listed - tree)
    if missing or gone:
        lines = [f"the list of tests/sawlang does not hold the toolchain's "
                 f"programs; run `sawsort sort` again"]
        lines += [f"  on no list: {p}" for p in missing[:20]]
        lines += [f"  listed and gone: {p}" for p in gone[:20]]
        if len(missing) > 20 or len(gone) > 20:
            lines.append(f"  ({len(missing)} on no list, {len(gone)} gone)")
        raise SawtestsError("\n".join(lines))


def check_expected(expected, groups):
    """Every expected failure is of a program the list runs: an entry for one
    that is gone, or that is not run here, would never be asked for."""
    places = placed(groups)
    for path in expected:
        if places.get(path, ("none",))[0] == "none":
            raise SawtestsError(f"{path} is expected to fail, and the list of "
                                f"tests/sawlang does not run it: its entry "
                                f"must go")


# -- the headers ----------------------------------------------------------------

class Directives:
    def __init__(self):
        self.expect = None
        self.exit = None
        self.output = []
        self.output_contains = []
        self.stderr_contains = []
        self.panic_contains = []
        self.prints = None
        self.exits = None
        self.stderr = None
        self.panics = None
        self.unknown = []
        self.xfail = False
        self.flags = False

    @property
    def panic(self):
        return self.expect == "panic" or self.panics is not None


def read_directives(path):
    """The directives of the program at `path`. The header ends at the first
    line that is neither blank nor a comment."""
    d = Directives()
    in_output = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if line and not line.strip().startswith("//"):
                break
            if not line.strip():
                in_output = False
                continue
            run = _RUN.match(line)
            spelled = _SPELLED.match(line)
            if run:
                in_output = False
                word, text = run.groups()
                if word == "prints":
                    d.prints = (d.prints or []) + [text]
                elif word == "stderr":
                    d.stderr = (d.stderr or []) + [text]
                elif word == "exits":
                    d.exits = int(text)
                elif word == "panics":
                    d.panics = text
                continue
            name = spelled.group(1) if spelled else None
            body = line.split(":", 1)[1] if ":" in line else ""
            if name == "EXPECT":
                d.expect = body.strip()
                in_output = False
            elif name == "EXPECT-EXIT":
                d.exit = int(body.strip())
                in_output = False
            elif name == "EXPECT-OUTPUT":
                in_output = True
                if body.strip():
                    d.output.append(body.strip())
            elif name == "EXPECT-OUTPUT-CONTAINS":
                text = body.rstrip()
                d.output_contains.append(text[1:] if text.startswith(" ")
                                         else text)
                in_output = False
            elif name == "EXPECT-STDERR-CONTAINS":
                d.stderr_contains.append(body.strip())
                in_output = False
            elif name == "EXPECT-PANIC-CONTAINS":
                d.panic_contains.append(body.strip())
                in_output = False
            elif name == "XFAIL":
                d.xfail = True
                in_output = False
            elif name == "COMPILE-FLAGS":
                d.flags = True
                in_output = False
            elif name is not None and name not in KNOWN:
                d.unknown.append(name)
                in_output = False
            elif name is not None:
                in_output = False
            elif in_output and line.strip().startswith("//"):
                text = line.strip()[2:].strip()
                if text or d.output:
                    d.output.append(text)
    return d


# -- a run held to its header ---------------------------------------------------

def _first_difference(got, want):
    k = next(i for i in range(max(len(got), len(want)))
             if (got[i] if i < len(got) else None)
             != (want[i] if i < len(want) else None))
    return (f"output line {k + 1} is "
            f"{got[k] if k < len(got) else '<end>'!r}, expected "
            f"{want[k] if k < len(want) else '<end>'!r}")


def judge_program(d, base, result, out, err):
    """None when a run of the program whose header is `d` and whose file is
    named `base` (`NAME.saw`), which ended `result` (`exit=N` or
    `signal=NAME`) and printed the lines `out` on standard output and `err`
    on standard error, is the one the header states; else the first way it
    is not. A directive that names `base:LINE` is read as `main.saw:LINE`."""
    def own(text):
        return text.replace(base + ":", "main.saw:")

    if d.unknown:
        return f"its header states {d.unknown[0]}, which the runner does not know"
    if d.panic:
        if result != "signal=SIGABRT":
            return f"expected a panic, it ended {result}"
        every = "\n".join(out + err)
        if not any(l.startswith("panic at ") for l in err + out):
            return "ended SIGABRT with no `panic at` line"
        bare = _LOCATION.sub("", every)
        for want in d.panic_contains + ([d.panics] if d.panics else []):
            want = own(want)
            if want not in (every if ".saw:" in want else bare):
                return f"the panic does not contain {want!r}"
        if d.prints is not None:
            lines = [l for l in out if not l.startswith("panic at ")]
            if lines != [own(t) for t in d.prints]:
                return _first_difference(lines, [own(t) for t in d.prints])
        return _held_to_streams(
            d, own, [l for l in out if not l.startswith("panic at ")], err)
    want_exit = d.exit if d.exit is not None else (d.exits or 0)
    if result != f"exit={want_exit}":
        return f"it ended {result}, the header says exit={want_exit}"
    return _held_to_streams(d, own, out, err)


def _held_to_streams(d, own, out, err):
    """None when the lines `out` and `err` a program printed hold what its
    header states of its standard output and standard error, whether it ended
    or panicked; else the first way they do not."""
    cursor = 0
    body = "\n".join(out)
    for want in d.output_contains:
        want = own(want)
        found = body.find(want, cursor)
        if found < 0:
            return f"the output does not contain {want!r}"
        cursor = found + len(want)
    cursor = 0
    errs = "\n".join(err)
    for want in d.stderr_contains:
        found = errs.find(own(want), cursor)
        if found < 0:
            return f"standard error does not contain {want!r}"
        cursor = found + len(own(want))
    if d.output:
        got = body.strip().split("\n")
        want = [own(t) for t in d.output]
        if got != want:
            return _first_difference(got, want)
    if d.prints is not None and not d.panic:
        want = [own(t) for t in d.prints]
        if out != want:
            return _first_difference(out, want)
    if d.stderr is not None and err != [own(t) for t in d.stderr]:
        return ("standard error differs: "
                + _first_difference(err, [own(t) for t in d.stderr]))
    return None


# -- what a shard is made of -----------------------------------------------------

def test_name(path):
    """The name of a program's test, and of its package and its file in the
    archive: one path component, as `posixrun` takes it."""
    base = re.sub(r"\.saw$", "", path)
    base = base.replace("tests/corpus/", "c-").replace("compiler/tests/run/",
                                                         "r-")
    return re.sub(r"[^A-Za-z0-9]+", "-", base).strip("-").lower()


def gate_paths(groups):
    return sorted(p for g in groups if g["place"] == "gate"
                  for p in g["paths"])


def list_text(shard, paths, separate=True):
    """The list `posixrun` reads for the programs `paths`."""
    lines = [f"# Programs of sawlang's own tests, run by `tools/sawtests.py`.",
             f"shard {shard}", f"guard {GUARD_S}"]
    if separate:
        lines.append("streams separate")
    lines += [f"test {test_name(p)} /bin/sawlang/{test_name(p)}"
              for p in paths]
    return "\n".join(lines) + "\n"


def image_text(base_text, shard, paths, list_path):
    """The image description of a shard: `base_text`, the description of the
    single-boot runner's suite image, with its archive replaced by the
    runner, the shard's list and one package for each program."""
    text = base_text.replace('name = "posix_suite"', f'name = "{shard}"')
    for pool, now, new in (("images", "0x100000", "0x1000000"),
                           ("users", "0x1800000", "0x4000000")):
        old = f'[[pool]]\nname = "{pool}"\nlen = {now}'
        if old not in text:
            raise SawtestsError(f"the suite image has no pool {pool} of "
                                f"{now}: the shard's image cannot be made")
        text = text.replace(old, f'[[pool]]\nname = "{pool}"\nlen = {new}')
    head = text[:text.index("[archive]")]
    lines = ["[archive]", "files = [",
             '  { path = "/bin/posixrun", package = "sawos:posix/runner" },',
             f'  {{ path = "/etc/posixrun.list", file = "sawos:{list_path}" }},']
    for p in paths:
        n = test_name(p)
        lines.append(f'  {{ path = "/bin/sawlang/{n}", package = '
                     f'"sawos:{WORK}/{shard}/pkgs/{n}", std = true }},')
    lines += ['  { path = "/dev", dir = true, mode = 0o755 },',
              '  { path = "/tmp", dir = true },', "]", ""]
    return "# Generated by tools/sawtests.py from tests/sawlang/programs.toml.\n" \
        + head + "\n".join(lines)


# Blade's lock for a package with no dependency (`manifest_hash` is the empty
# hash).
LOCK = b'[lock]\nmanifest_hash = "5381"\n'

# The files a built package has, which a made one has before it is built.
PACKAGE_FILES = ("Saw.toml", "Saw.lock", os.path.join("src", "main.saw"))


def materialize(toolchain, tree, shard, paths):
    """Makes the packages of the programs `paths` of the toolchain's tree
    under the tree's `.build/sawlang/SHARD/pkgs`: `Saw.toml` and the program's
    text as `src/main.saw`, and the directory of modules a program imports
    beside it. Nothing of the toolchain's is kept in the repository."""
    root = os.path.join(tree, WORK, shard, "pkgs")
    wanted = {test_name(p) for p in paths}
    if os.path.isdir(root):
        for name in os.listdir(root):
            if name not in wanted:
                shutil.rmtree(os.path.join(root, name))
    for p in paths:
        n = test_name(p)
        pkg = os.path.join(root, n)
        source = os.path.join(toolchain, p)
        with open(source, encoding="utf-8") as f:
            modules = re.search(r"^import modules\.", f.read(), re.M)
        # What is there already and the same is left alone: the packages are
        # made before the build's key is asked for, and again when it is
        # built, and a file written again is a file the key reads again.
        _put(os.path.join(pkg, "Saw.toml"),
             f'[package]\nname = "{n}"\nversion = "0.1.0"\n'.encode())
        # What Blade writes beside a package with no dependency at its first
        # build. The build's key digests the whole package, so one written
        # only by the build would give the next run another key.
        _put(os.path.join(pkg, "Saw.lock"), LOCK)
        with open(source, "rb") as f:
            _put(os.path.join(pkg, "src", "main.saw"), f.read())
        if modules:
            below = os.path.join(os.path.dirname(source), "modules")
            for where, _dirs, files in os.walk(below):
                for name in files:
                    with open(os.path.join(where, name), "rb") as f:
                        _put(os.path.join(pkg, "src", "modules",
                                          os.path.relpath(os.path.join(
                                              where, name), below)), f.read())


def _put(path, data):
    """Writes `data` to `path` unless the file holds it already. The file is
    put there whole, since another case of the run may be reading it."""
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    whole = f"{path}.{os.getpid()}.{threading.get_ident()}"
    with open(whole, "wb") as f:
        f.write(data)
    os.replace(whole, path)


# -- the expected failures --------------------------------------------------------

def read_expected(path):
    """{program path: reason}: the programs that fail here, each with its
    reason and either `issue`, the number of the issue that holds the fault to
    be mended (SO-N), or `by-design = true`, a difference between this system
    and the one the program was written for that stays. One that says neither
    is refused by name."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    if set(doc) - {"format", "program"}:
        raise SawtestsError(f"{path}: only `[[program]]` entries are known")
    out = {}
    for entry in doc.get("program", []):
        who = f"{path}: {entry.get('path')}"
        if set(entry) - {"path", "reason", "issue", "by-design"}:
            raise SawtestsError(f"{who}: an entry has `path`, `reason` and "
                                f"`issue` or `by-design`, not "
                                f"{sorted(entry)}")
        if ("issue" in entry) == (entry.get("by-design") is True):
            raise SawtestsError(f"{who}: an entry states `issue` (a fault to "
                                f"be mended) or `by-design = true` (a "
                                f"difference that stays), one of them")
        if "by-design" in entry and entry["by-design"] is not True:
            raise SawtestsError(f"{who}: `by-design` is `true` or absent")
        if "issue" in entry and not re.fullmatch(r"SO-\d+", entry["issue"]):
            raise SawtestsError(f"{who}: `issue` is the number of the issue "
                                f"that holds it, SO-N")
        if not str(entry.get("reason", "")).strip():
            raise SawtestsError(f"{who}: a reason is stated")
        if entry["path"] in out:
            raise SawtestsError(f"{who}: twice")
        out[entry["path"]] = entry["reason"]
    return out


# -- the judgement ------------------------------------------------------------------

def judge(paths, toolchain, expected, text, timed_out, selected=None):
    """The problems of a shard's transcript, as a list of strings (empty when
    every program ended as its header says, and every expected failure
    failed). `paths` are the shard's programs, in list order; `expected` the
    expected failures ({path: reason}); `selected` the names typed, or None
    for every one."""
    names = {test_name(p): p for p in paths}
    run = posixsuite.parse(text)
    problems = list(run["problems"])
    ran = {t["name"]: t for t in run["tests"] if t["result"] is not None}
    order = [t["name"] for t in run["tests"]]
    want = [test_name(p) for p in paths
            if selected is None or test_name(p) in selected]
    if run["end"] is None:
        problems.append("no END line: " + (
            "the boot hit the harness's timeout" if timed_out
            else "the boot ended without it"))
    elif run["end"] != len(ran):
        problems.append(f"END says {run['end']} programs ran, and the "
                        f"transcript holds {len(ran)} RESULT lines")
    if order != want[:len(order)]:
        problems.append(f"the programs ran as {order}, not in the list's "
                        f"order from {want[:len(order)]}")
    unfinished = [t["name"] for t in run["tests"] if t["result"] is None]
    missing = [n for n in want if n not in order]
    if unfinished or missing:
        problems.append("not run: " + ", ".join(
            [f"{n} (running when the boot ended)" for n in unfinished]
            + missing))
    for name, test in ran.items():
        path = names.get(name)
        if path is None:
            problems.append(f"{name}: no program of the shard has this name")
            continue
        d = read_directives(os.path.join(toolchain, path))
        why = judge_program(d, os.path.basename(path), test["result"],
                            test["out"], test["err"])
        if path in expected:
            if why is None:
                problems.append(f"{path}: newly passes (expected to fail: "
                                f"{expected[path]!r}); its entry must go")
        elif why is not None:
            problems.append(f"{path}: {why}\n"
                            + "\n".join(f"      | {l}" for l in
                                        (test["out"] + test["err"])[:8]))
    return problems


# -- the fixtures the runner holds the judge to -------------------------------------

# A toolchain's tree of five programs, and the list that places them.
_PROGRAMS = {
    "compiler/tests/run/two_lines.saw": "// prints: a\n// prints: b\nfunc main() {}\n",
    "tests/corpus/panics.saw": ("// EXPECT: panic\n"
                                "// EXPECT-PANIC-CONTAINS: panics.saw:3: boom\n"
                                "// EXPECT-OUTPUT:\n// before\n"
                                "// EXPECT-STDERR-CONTAINS: note\n"
                                "func main() {}\n"),
    "tests/corpus/exits.saw": ("// EXPECT: success\n// EXPECT-EXIT: 3\n"
                               "// EXPECT-OUTPUT:\n// hello\nfunc main() {}\n"),
    "tests/corpus/stderr.saw": ("// EXPECT: success\n"
                                "// EXPECT-STDERR-CONTAINS: warned\n"
                                "func main() {}\n"),
    "tests/corpus/fails.saw": ("// EXPECT: success\n// EXPECT-OUTPUT:\n// x\n"
                               "func main() {}\n"),
}
_LIST = """format = 1

[[group]]
place = "gate"
rule = "shard"
paths = [
  "compiler/tests/run/two_lines.saw",
  "tests/corpus/exits.saw",
  "tests/corpus/fails.saw",
  "tests/corpus/panics.saw",
  "tests/corpus/stderr.saw",
]
"""
_EXPECTED = """format = 1

[[program]]
path = "tests/corpus/fails.saw"
reason = "it prints y where its header says x"
issue = "SO-1"

[[program]]
path = "tests/corpus/by_design.saw"
reason = "a difference that stays"
by-design = true
"""
# What the guest prints for each: the lines of the program, then its result.
_RAN = {
    "r-two-lines": (["a", "b"], [], "exit=0"),
    "c-panics": (["before"], ["note", "panic at main.saw:3: boom"],
                 "signal=SIGABRT"),
    "c-exits": (["hello"], [], "exit=3"),
    "c-stderr": ([], ["warned"], "exit=0"),
    "c-fails": (["y"], [], "exit=0"),
}
_ORDER = ["r-two-lines", "c-exits", "c-fails", "c-panics", "c-stderr"]


def _transcript(ran, order=None, end=None):
    lines = ["@posixrun ready shard=sawlang_gate tests=5"]
    order = _ORDER if order is None else order
    for name in order:
        out, err, result = ran[name]
        lines.append(f"@posixrun START {name}")
        lines += [f"  {l}" for l in out]
        lines += [f"@posixrun ERR {l}" for l in err]
        lines.append(f"@posixrun RESULT {name} {result}")
    lines.append(f"@posixrun END run={len(order) if end is None else end}")
    return "\n".join(lines) + "\n"


def _write_tree(scratch):
    tree = os.path.join(scratch, "tree")
    shutil.rmtree(scratch, ignore_errors=True)
    for path, text in _PROGRAMS.items():
        full = os.path.join(tree, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
    os.makedirs(os.path.join(tree, "tests", "corpus", "modules"))
    with open(os.path.join(tree, "tests", "corpus", "modules", "m.saw"),
              "w") as f:
        f.write("func m() {}\n")
    with open(os.path.join(scratch, "programs.toml"), "w") as f:
        f.write(_LIST)
    with open(os.path.join(scratch, "expected.toml"), "w") as f:
        f.write(_EXPECTED)
    return tree


def _fixtures():
    """(label, mutation of the run, what the problems must hold or None)."""
    def with_(name, out=None, err=None, result=None):
        def make():
            ran = dict(_RAN)
            o, e, r = ran[name]
            ran[name] = (o if out is None else out, e if err is None else err,
                         r if result is None else result)
            return _transcript(ran)
        return make

    return [
        ("every program ends as its header says", lambda: _transcript(_RAN),
         None),
        ("a program prints one line less", with_("r-two-lines", out=["a"]),
         "output line 2 is '<end>', expected 'b'"),
        ("a program prints a line more", with_("c-exits", out=["hello", "x"]),
         "output line 2"),
        ("a program ends by another status", with_("c-exits", result="exit=0"),
         "it ended exit=0, the header says exit=3"),
        ("a program that must panic does not", with_(
            "c-panics", err=[], result="exit=0"), "expected a panic"),
        ("a panic at a line that moved", with_(
            "c-panics", err=["panic at main.saw:4: boom"]),
         "the panic does not contain 'main.saw:3: boom'"),
        ("a program that panics prints another line", with_(
            "c-panics", out=["after"]), "output line 1"),
        ("a program that panics says nothing on standard error", with_(
            "c-panics", err=["panic at main.saw:3: boom"]),
         "standard error does not contain 'note'"),
        ("standard error lacks its text", with_("c-stderr", err=["fine"]),
         "standard error does not contain 'warned'"),
        ("an expected failure passes", with_("c-fails", out=["x"]),
         "newly passes"),
        ("a program the guest did not run", lambda: _transcript(
            _RAN, order=_ORDER[:3]), "not run: c-panics, c-stderr"),
        ("the guest says it ran more than it did", lambda: _transcript(
            _RAN, end=9), "END says 9 programs ran"),
    ]


def _materialize_without_lock(toolchain, tree, shard, paths):
    """A `materialize` that leaves the lock for the build to write."""
    materialize(toolchain, tree, shard, paths)
    for p in paths:
        os.remove(os.path.join(tree, WORK, shard, "pkgs", test_name(p),
                               "Saw.lock"))


def check_package(tree, maker=None):
    """A package as `maker` (`materialize`) makes it has every file that a
    built one has, so that building it changes nothing the build's key reads."""
    path = "tests/corpus/fails.saw"
    maker = maker or materialize
    maker(tree, tree, "package-check", [path])
    pkg = os.path.join(tree, WORK, "package-check", "pkgs", test_name(path))
    missing = [f for f in PACKAGE_FILES
               if not os.path.isfile(os.path.join(pkg, f))]
    if missing:
        raise SawtestsError(f"a program's package is made without "
                            f"{', '.join(missing)}, which its build writes")


def check_judge(scratch, judger=None):
    """Holds `judger` (`judge`, but for a fixture's own tree) to the fixture
    transcripts: the problems it answers hold the text the fixture names, and
    none where it names none; and each way the list can differ from the tree,
    and each header that is wrong, is refused by name."""
    tree = _write_tree(scratch)
    groups = read_list(os.path.join(scratch, "programs.toml"))
    expected = read_expected(os.path.join(scratch, "expected.toml"))
    paths = gate_paths(groups)
    check_package(tree)
    judger = judger or judge
    for label, make, want in _fixtures():
        problems = judger(paths, tree, expected, make(), False)
        joined = "\n".join(problems)
        if want is None and problems:
            raise SawtestsError(f"fixture {label!r}: a transcript as the "
                                f"headers say is refused: {joined}")
        if want is not None and want not in joined:
            raise SawtestsError(f"fixture {label!r}: the problems do not "
                                f"hold {want!r}: {joined!r}")
    for what, text, says in (
            ("an entry that says neither issue nor by-design",
             'format = 1\n[[program]]\npath = "a.saw"\nreason = "x"\n',
             "`issue` (a fault"),
            ("an entry that says both",
             'format = 1\n[[program]]\npath = "a.saw"\nreason = "x"\n'
             'issue = "SO-1"\nby-design = true\n', "`issue` (a fault"),
            ("an issue that is no number",
             'format = 1\n[[program]]\npath = "a.saw"\nreason = "x"\n'
             'issue = "soon"\n', "SO-N")):
        bad = os.path.join(scratch, "bad.toml")
        with open(bad, "w") as f:
            f.write(text)
        try:
            read_expected(bad)
        except SawtestsError as e:
            if says not in str(e):
                raise SawtestsError(f"{what}: refused for another reason: {e}")
        else:
            raise SawtestsError(f"{what}: it was read")
    try:
        check_expected(expected, groups)
        raise SawtestsError("an expected failure of a program that is not run "
                            "was not refused")
    except SawtestsError as e:
        if "tests/corpus/by_design.saw is expected to fail" not in str(e):
            raise
    check_expected({"tests/corpus/fails.saw": "x"}, groups)
    check_names(groups, tree)
    extra = os.path.join(tree, "tests", "corpus", "new_program.saw")
    with open(extra, "w") as f:
        f.write("// EXPECT: success\nfunc main() {}\n")
    try:
        check_names(groups, tree)
        raise SawtestsError("a program the list does not hold was not refused")
    except SawtestsError as e:
        if "on no list: tests/corpus/new_program.saw" not in str(e):
            raise
    os.remove(extra)
    os.remove(os.path.join(tree, "tests", "corpus", "fails.saw"))
    try:
        check_names(groups, tree)
        raise SawtestsError("a program gone from the tree was not refused")
    except SawtestsError as e:
        if "listed and gone: tests/corpus/fails.saw" not in str(e):
            raise
    unknown = Directives()
    unknown.unknown = ["EXPECT-OUTPUTS"]
    if "does not know" not in (judge_program(unknown, "x.saw", "exit=0", [],
                                             []) or ""):
        raise SawtestsError("a header with a directive the runner does not "
                            "know was run")
    with_unknown = os.path.join(scratch, "unknown.saw")
    with open(with_unknown, "w") as f:
        f.write("// EXPECT: success\n// EXPECT-OUTPUTS: x\n")
    if read_directives(with_unknown).unknown != ["EXPECT-OUTPUTS"]:
        raise SawtestsError("a directive the runner does not know was read "
                            "as one it does")


def _lenient(paths, tree, expected, text, timed_out):
    """A judge that finds nothing."""
    return []


def _no_exit(paths, tree, expected, text, timed_out):
    """A judge that reads every end as a clean one."""
    return judge(paths, tree, expected,
                 re.sub(r"(RESULT \S+) (?:exit=\d+|signal=\w+)", r"\1 exit=0",
                        text), timed_out)


def _no_output(paths, tree, expected, text, timed_out):
    """A judge that does not look at what a program printed."""
    lines = [l for l in text.split("\n") if not l.startswith("  ")]
    return judge(paths, tree, expected, "\n".join(lines), timed_out)


def _no_newly_passing(paths, tree, expected, text, timed_out):
    """A judge that does not mind an expected failure that passes."""
    return [p for p in judge(paths, tree, expected, text, timed_out)
            if "newly passes" not in p]


def _no_stderr(paths, tree, expected, text, timed_out):
    """A judge that does not look at standard error."""
    lines = [l for l in text.split("\n")
             if not l.startswith("@posixrun ERR ")]
    return judge(paths, tree, expected, "\n".join(lines), timed_out)


def check_judge_red(scratch):
    """Each broken judge must be refused by `check_judge`."""
    for broken in (_lenient, _no_exit, _no_output, _no_newly_passing,
                   _no_stderr):
        try:
            check_judge(scratch, broken)
        except SawtestsError:
            continue
        raise SawtestsError(f"the judge's fixtures passed {broken.__name__}, "
                            f"{broken.__doc__}")
    tree = _write_tree(scratch)
    try:
        check_package(tree, _materialize_without_lock)
    except SawtestsError:
        return
    raise SawtestsError("a package made without its lock was not refused")


# -- the files the list makes ---------------------------------------------------------

def write_gate(tree):
    """Writes `tests/sawlang/gate.list` and the gate's image description from
    the list, which the runner holds to the same text."""
    groups = read_list(os.path.join(tree, LIST))
    paths = gate_paths(groups)
    with open(os.path.join(tree, GATE_LIST), "w") as f:
        f.write(list_text("sawlang_gate", paths))
    with open(os.path.join(tree, "tests", "images",
                           "posix_suite_arm64.toml")) as f:
        base = f.read()
    with open(os.path.join(tree, GATE_IMAGE), "w") as f:
        f.write(image_text(base, "sawlang_gate", paths, GATE_LIST))


if __name__ == "__main__":
    import sys
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if sys.argv[1:] == ["write"]:
        write_gate(here)
    else:
        sys.exit("usage: sawtests.py write")
