"""The build and test tools in Saw, run beside the Python they replace.

`ROWS` is the one table: a tool, the Python call that is the tool today and the
command of `tools/sostools` that stands beside it. Each row runs on the tree
and on every fixture of its directory, both on the same input, and a
difference in the exit status or in what they say fails the run with both
texts. A tool's Python goes by removing its row and its file.

A fixture is a recipe, `tools/sostools/tests/fixtures/NAME/*.fx`, which the
hosted tests of the package read too:

    # a comment, before the first section
    == base OTHER      (optional: start from the recipe OTHER of the directory)
    == file PATH       (the lines up to the next section are the file's text)
    == drop PATH       (the file is taken out)
    == says            (what the tool says on a refusal, `{tree}` the tree's
                        path; nothing for a tree that passes)
    == says-has        (instead of `says`: the lines are each a text that the
                        tool's words hold, for words that are the compiler's)

A fixture whose says is empty is one both tools must pass.

The Saw tool is built once for a run (`build`), and a tool that does not build
fails the run. What a run holds is held by its own red cases (`check_red`): a
Saw command that passes what the Python refuses, one that says another text,
one that a signal ends and one that says nothing.
"""

import os
import shutil
import tempfile
import time
import tomllib

import libctest
import posixsuite
import seamtags

PACKAGE = "tools/sostools"
FIXTURES = f"{PACKAGE}/tests/fixtures"


class ShadowError(Exception):
    pass


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------

def read_recipe(directory, name, seen=()):
    """The recipe `NAME.fx` of `directory` as (files, drops, says, has): its
    base's first, then its own sections over them. `says` is the exact words,
    or None when `has` lists the texts they hold."""
    if name in seen:
        raise ShadowError(f"{directory}: the recipe {name} is its own base")
    path = os.path.join(directory, name + ".fx")
    try:
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        lines = [line + "\n" for line in text.split("\n")]
        if lines[-1] == "\n":
            lines.pop()
    except OSError as e:
        raise ShadowError(f"{path}: cannot be read: {e}")
    files, drops, says, has = {}, [], "", []
    sections = []
    for line in lines:
        if line.startswith("== "):
            sections.append([line[3:].rstrip("\n"), []])
        elif sections:
            sections[-1][1].append(line)
        elif not line.startswith("#") and line.strip():
            raise ShadowError(f"{path}: text before the first section: "
                              f"{line.strip()!r}")
    for head, body in sections:
        words = head.split(None, 1)
        kind, arg = words[0], (words[1] if len(words) > 1 else "")
        if kind == "base":
            files, drops, says, has = read_recipe(directory, arg,
                                                  (*seen, name))
            files = dict(files)
            drops = list(drops)
        elif kind == "file":
            files[arg] = "".join(body)
            if arg in drops:
                drops.remove(arg)
        elif kind == "drop":
            files.pop(arg, None)
            drops.append(arg)
        elif kind == "says":
            says, has = "".join(body), []
        elif kind == "says-has":
            says, has = None, [line.rstrip("\n") for line in body]
        else:
            raise ShadowError(f"{path}: not a section: {head!r}")
    return files, drops, says, has


def recipe_names(directory):
    """The recipes of `directory`, by name, in byte order."""
    return sorted(n[:-3] for n in os.listdir(directory) if n.endswith(".fx"))


def materialize(files, dest):
    """Write the recipe's files below `dest`."""
    for rel, text in files.items():
        path = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


# ---------------------------------------------------------------------------
# The rows.
# ---------------------------------------------------------------------------

def _seam_tags(ctx, tree):
    seamtags.check(tree)


def _libctest(ctx, tree):
    libctest.check(ctx.clang, os.path.join(tree, "posix"), ctx.shards(tree),
                   os.path.join(ctx.scratch, "libctest"), ctx.jobs)


libctest_expected = "posix/libc-test/expected.toml"


def _fixture_shards(tree):
    """The shards of a fixture tree, as `tests/cases/gate/*.toml` of it name
    them: a case that has a suite against libc-test's `expected.toml` and no
    `red-by`, each case as what it is `like`, its own keys over those."""
    cases = {}
    gate = os.path.join(tree, "tests", "cases", "gate")
    order = []
    for name in sorted(os.listdir(gate)):
        with open(os.path.join(gate, name), "rb") as f:
            for case in tomllib.load(f).get("case", []):
                cases[case["name"]] = case
                order.append(case["name"])

    def whole(name):
        case = cases[name]
        out = whole(case["like"]) if "like" in case else {}
        out = {k: v for k, v in out.items() if k not in case.get("without", ())}
        out.update((k, v) for k, v in case.items() if k not in ("name", "like",
                                                                 "without"))
        return out

    shards = []
    for name in order:
        case = whole(name)
        if case.get("suite", {}).get("expected") == libctest_expected \
                and "red-by" not in case:
            shard = (os.path.join(tree, case["suite"]["list"]),
                     os.path.join(tree, "tests", "images",
                                  case["image-file"]["arm64"]))
            if shard not in shards:
                shards.append(shard)
    return shards


class Row:
    """A tool: its name, the Python call and the exceptions that are its
    refusals, the Saw command's words for a tree, the directory of its
    fixtures, and the command that says what the Saw read of a tree (every
    number it prints is more than none, so that a tree both pass is not one
    that was never read)."""

    def __init__(self, tool, python, catches, saw, fixtures, count):
        self.tool = tool
        self.python = python
        self.catches = catches
        self.saw = saw
        self.fixtures = fixtures
        self.count = count


ROWS = [
    Row("seam-tags", _seam_tags, (seamtags.SeamsError,),
        lambda tree: ["seam-tags", tree], "seam-tags",
        lambda tree: ["seam-tags", "--count", tree]),
    Row("libctest", _libctest,
        (libctest.LibctestError, posixsuite.SuiteError),
        lambda tree: ["libctest", tree], "libctest",
        lambda tree: ["libctest", "--count", tree]),
]


# ---------------------------------------------------------------------------
# Judging one input.
# ---------------------------------------------------------------------------

def python_says(row, ctx, tree):
    """What the Python says of `tree`: (exit status, text as the Saw command
    writes it, with its last line end)."""
    try:
        row.python(ctx, tree)
    except row.catches as e:
        text = str(e)
        return 1, text + "\n"
    return 0, ""


def judge(row, name, python, saw):
    """Raise unless the Saw command ended as the Python did: the same exit
    status and the same words. `python` is (status, text), `saw` the finished
    process."""
    said = saw.stdout + saw.stderr
    if saw.returncode < 0:
        how = f"was ended by signal {-saw.returncode}"
    else:
        how = f"exited {saw.returncode}"
    if python[0] == saw.returncode and python[1] == said:
        return
    raise ShadowError(
        f"{row.tool} on {name}: the Python exited {python[0]} and the Saw "
        f"command {how}"
        f"{'' if python[1] == said else ', and they say different words'}\n"
        f"python said:\n{python[1] or '(nothing)'}\n"
        f"saw said:\n{said or '(nothing)'}")


def judge_count(row, done):
    """Raise unless the Saw command passed and said what it read, each of it
    more than nothing."""
    numbers = [int(w) for w in done.stdout.split() if w.isdigit()]
    if done.returncode != 0 or not numbers or 0 in numbers:
        raise ShadowError(
            f"{row.tool} on the tree: the Saw command read nothing, or too "
            f"little: it exited {done.returncode} and said "
            f"{done.stdout + done.stderr!r}")


def _expected(row, name, says, has, tree, python):
    """The recipe's says held to what the Python said: the fixture is what it
    claims to be before the two are compared."""
    if says is None:
        lost = [h for h in has if h.replace("{tree}", tree) not in python[1]]
        if python[0] != 1 or lost:
            raise ShadowError(
                f"{row.tool} on {name}: the Python says {python[1]!r}, which "
                f"does not hold {lost or 'a refusal'}")
        return
    want = says.replace("{tree}", tree)
    if python != (1 if want else 0, want):
        raise ShadowError(
            f"{row.tool} on {name}: the Python says {python[1]!r}, which is "
            f"not the fixture's {want!r}")


# ---------------------------------------------------------------------------
# Building and running.
# ---------------------------------------------------------------------------

def binary_path(root):
    return os.path.join(root, PACKAGE, ".build", "host", "sostools")


def build(root, blade_bin, env, run):
    """Build `tools/sostools` and answer its binary. A package that does not
    build, or builds and leaves no binary, is an error, and never a skip.
    The binary is removed first, so a failed build leaves nothing to run."""
    binary = binary_path(root)
    if os.path.exists(binary):
        os.remove(binary)
    done = run([blade_bin, "build", "--force"],
               cwd=os.path.join(root, PACKAGE), env=env)
    if done.returncode != 0:
        raise ShadowError(f"{PACKAGE} does not build ({done.returncode}):\n"
                          f"{done.stdout}{done.stderr}")
    if not os.path.exists(binary):
        raise ShadowError(f"blade built {PACKAGE} and left no {binary}")
    return binary


def _saw(run, binary, env, root, args):
    """Run the Saw command; answers (process, seconds)."""
    began = time.monotonic()
    done = run([binary, *args], cwd=root, env=env)
    return done, time.monotonic() - began


def run_row(row, root, binary, env, run, ctx):
    """Run `row` on the tree and on each fixture of its directory; answers a
    line for the summary with the time of each side. The first difference is
    raised."""
    py_s = saw_s = 0.0
    inputs = 0

    def one(name, tree, recipe=None):
        nonlocal py_s, saw_s, inputs
        began = time.monotonic()
        python = python_says(row, ctx, tree)
        py_s += time.monotonic() - began
        if recipe is not None:
            _expected(row, name, recipe[2], recipe[3], tree, python)
        done, seconds = _saw(run, binary, env, root, row.saw(tree))
        saw_s += seconds
        inputs += 1
        judge(row, name, python, done)

    one("the tree", root)
    done, seconds = _saw(run, binary, env, root, row.count(root))
    saw_s += seconds
    judge_count(row, done)
    directory = os.path.join(root, FIXTURES, row.fixtures)
    passing = refusing = 0
    for name in recipe_names(directory):
        recipe = read_recipe(directory, name)
        if recipe[2] == "":
            passing += 1
        else:
            refusing += 1
        with tempfile.TemporaryDirectory(prefix="shadow-") as tmp:
            tree = os.path.join(tmp, "tree")
            materialize(recipe[0], tree)
            one(f"the fixture {name}", tree, recipe)
    if not passing or not refusing:
        raise ShadowError(
            f"{row.tool}: its fixtures hold {passing} that pass and "
            f"{refusing} that are refused: a row is held to a tree both "
            f"leave alone and to one both refuse")
    return (f"shadow {row.tool}: python {py_s:.1f}s, saw {saw_s:.1f}s, "
            f"{inputs} inputs")


def check(root, blade_bin, env, run, clang, jobs, shards, red=False,
          binary=None):
    """Build the Saw tools (unless `binary` is given), run every row, and
    answer the lines of the time of both sides. With `red`, run the run's own
    red cases instead."""
    if red:
        return check_red(root, blade_bin, env, run)
    binary = binary or build(root, blade_bin, env, run)
    with tempfile.TemporaryDirectory(prefix="shadow-scratch-") as scratch:
        ctx = _Context(clang, jobs, scratch,
                       lambda tree: shards() if tree == root
                       else _fixture_shards(tree))
        return [run_row(row, root, binary, env, run, ctx) for row in ROWS]


class _Context:
    def __init__(self, clang, jobs, scratch, shards):
        self.clang = clang
        self.jobs = jobs
        self.scratch = scratch
        self.shards = shards


# ---------------------------------------------------------------------------
# The run's own red cases.
# ---------------------------------------------------------------------------

_RED_ROW = Row("probe", None, (), None, "", None)

# A stand-in for the Saw command, by what it does; each is run as the command.
_STAND_INS = [
    ("a Saw command that passes what the Python refuses",
     "exit 0", "exited 0"),
    ("a Saw command that says another text",
     "echo other words >&2; exit 1", "say different words"),
    ("a Saw command that a signal ends",
     "kill -9 $$", "ended by signal 9"),
    ("a Saw command that says nothing",
     "exit 1", "say different words"),
    ("a Saw command that says the same and passes",
     "echo python refuses >&2; exit 0", "exited 0"),
    ("a Saw command that says more on its standard output",
     "echo more; echo python refuses >&2; exit 1", "say different words"),
]

# A tool of three fixtures for the run of a whole row: `a` must hold `ok` and
# `b` must be there.
_RED_FIXTURES = {
    "clean": "== file a\nok\n== file b\nb\n",
    "bad": "== base clean\n== file a\nbad\n== says\na is bad\n",
    "gone": "== base clean\n== drop b\n== says-has\nb is gone\n",
}
_RED_SAW = """if [ "$1" = count ]; then echo "2 files"; exit 0; fi
[ -e "$2/b" ] || { echo "b is gone" >&2; exit 1; }
[ "$(cat "$2/a")" = ok ] || { echo "a is bad" >&2; exit 1; }
"""


def _red_python(ctx, tree):
    if not os.path.exists(os.path.join(tree, "b")):
        raise ValueError("b is gone")
    with open(os.path.join(tree, "a"), encoding="utf-8") as f:
        if f.read() != "ok\n":
            raise ValueError("a is bad")


def _check_row_red(env, run):
    """A row runs on the tree and on each fixture, and each is held to what it
    must be: the Python to the fixture, the Saw to the Python, and the count
    to more than none."""
    row = Row("probe", _red_python, (ValueError,),
              lambda tree: ["check", tree], "probe",
              lambda tree: ["count", tree])

    def ran(saw=_RED_SAW, fixtures=_RED_FIXTURES):
        with tempfile.TemporaryDirectory(prefix="shadow-red-") as tmp:
            materialize({"a": "ok\n", "b": "b\n", "saw": "#!/bin/sh\n" + saw,
                         **{f"{FIXTURES}/probe/{name}.fx": text
                            for name, text in fixtures.items()}}, tmp)
            os.chmod(os.path.join(tmp, "saw"), 0o755)
            return run_row(row, tmp, os.path.join(tmp, "saw"), env, run, None)

    line = ran()
    if "4 inputs" not in line:
        raise ShadowError(f"a row of three fixtures ran as {line!r}")
    for what, word, kw in (
            ("a row whose Saw command passes a bad fixture", "the fixture bad",
             {"saw": _RED_SAW.replace("a is bad\" >&2; exit 1", "\"; exit 0")}),
            ("a row whose Saw command refuses the tree", "on the tree",
             {"saw": "[ -e \"$2/saw\" ] && exit 1\n" + _RED_SAW}),
            ("a row whose Saw command read nothing", "read nothing",
             {"saw": _RED_SAW.replace("2 files", "0 files")}),
            ("a fixture that says other words than the tool", "not the fixture",
             {"fixtures": {"bad": "== file a\nbad\n== file b\nb\n"
                                  "== says\na is odd\n"}}),
            ("a fixture that names words the tool does not say",
             "does not hold",
             {"fixtures": {"gone": "== file a\nok\n== says-has\nb is lost\n"}})):
        try:
            ran(**kw)
        except ShadowError as e:
            if word not in str(e):
                raise ShadowError(f"{what} was refused without saying "
                                  f"{word!r}: {e}")
        else:
            raise ShadowError(f"{what} was not refused")


def _check_floor_red(env, run):
    """A row whose fixtures are all clean, or all refused, or none, holds the
    tools to less than they are for, and is a failure."""
    row = Row("probe", _red_python, (ValueError,),
              lambda tree: ["check", tree], "probe",
              lambda tree: ["count", tree])
    for what, fixtures in (
            ("a row with no fixture", {}),
            ("a row of fixtures that all pass",
             {"clean": _RED_FIXTURES["clean"]}),
            ("a row of fixtures that are all refused",
             {"bad": "== file a\nbad\n== file b\nb\n== says\na is bad\n"})):
        with tempfile.TemporaryDirectory(prefix="shadow-red-") as tmp:
            materialize({"a": "ok\n", "b": "b\n", "saw": "#!/bin/sh\n" + _RED_SAW,
                         **{f"{FIXTURES}/probe/{name}.fx": text
                            for name, text in fixtures.items()}}, tmp)
            os.chmod(os.path.join(tmp, "saw"), 0o755)
            os.makedirs(os.path.join(tmp, FIXTURES, "probe"), exist_ok=True)
            try:
                run_row(row, tmp, os.path.join(tmp, "saw"), env, run, None)
            except ShadowError as e:
                if "its fixtures hold" not in str(e):
                    raise ShadowError(f"{what} was refused without saying "
                                      f"so: {e}")
            else:
                raise ShadowError(f"{what} was not refused")


def check_red(root, blade_bin, env, run):
    """Each way the Saw command can differ from the Python is refused, by the
    words that name it, and a command that is the same is not."""
    row = _RED_ROW
    refused = (1, "python refuses\n")
    same = run(["sh", "-c", "echo python refuses >&2; exit 1"], env=env)
    judge(row, "the same", refused, same)
    for what, script, word in _STAND_INS:
        done = run(["sh", "-c", script], env=env)
        try:
            judge(row, what, refused, done)
        except ShadowError as e:
            if word not in str(e):
                raise ShadowError(f"{what} was refused without saying "
                                  f"{word!r}: {e}")
        else:
            raise ShadowError(f"{what} was not refused")
    passes = (0, "")
    done = run(["sh", "-c", "echo found something >&2; exit 1"], env=env)
    try:
        judge(row, "a Saw command that refuses what the Python passes",
              passes, done)
    except ShadowError:
        pass
    else:
        raise ShadowError("a Saw command that refuses what the Python passes "
                          "was not refused")
    for said, code, refused_ in (("3 exports in 2 files\n", 0, False),
                                 ("0 exports in 2 files\n", 0, True),
                                 ("", 0, True), ("3 exports in 2 files\n", 1,
                                                 True)):
        try:
            judge_count(row, _Done(code, said))
        except ShadowError:
            if not refused_:
                raise ShadowError(f"a count of {said!r} was refused")
        else:
            if refused_:
                raise ShadowError(f"a count of {said!r} (exit {code}) was "
                                  f"not refused")
    _check_row_red(env, run)
    _check_floor_red(env, run)
    _check_build_red(root, blade_bin, env, run)
    return []


class _Done:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _check_build_red(root, blade_bin, env, run):
    """A tool that does not build, or builds and leaves no binary, is a
    failure. Each is a tree of its own: a build begins by removing the binary,
    and the tree's may be at work beside this."""
    for what, done, word in (
            ("a build that fails", _Done(1, "", "no way"), "does not build"),
            ("a build that leaves no binary", _Done(0), "left no")):
        with tempfile.TemporaryDirectory(prefix="shadow-red-") as tmp:
            old = binary_path(tmp)
            os.makedirs(os.path.dirname(old))
            with open(old, "w") as f:
                f.write("an older build's\n")
            try:
                build(tmp, blade_bin, env, lambda cmd, **kw: done)
            except ShadowError as e:
                if word not in str(e):
                    raise ShadowError(f"{what} was refused without saying "
                                      f"{word!r}: {e}")
            else:
                raise ShadowError(f"{what} was not refused")
    # The real thing: a copy of the package with a text that is no Saw.
    with tempfile.TemporaryDirectory(prefix="shadow-red-") as tmp:
        package = os.path.join(tmp, PACKAGE)
        shutil.copytree(os.path.join(root, PACKAGE), package,
                        ignore=shutil.ignore_patterns(".build"))
        link = os.path.join(root, ".sawlang")
        if os.path.lexists(link):
            os.symlink(os.path.realpath(link), os.path.join(tmp, ".sawlang"))
        with open(os.path.join(package, "src", "main.saw"), "a") as f:
            f.write("\nthis is not Saw\n")
        try:
            build(tmp, blade_bin, env, run)
        except ShadowError as e:
            if "does not build" not in str(e):
                raise ShadowError(f"a package that does not compile was "
                                  f"refused without saying so: {e}")
        else:
            raise ShadowError("a package that does not compile was built")
