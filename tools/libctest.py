"""The host's checks of the vendored libc-test (`posix/libc-test`): that every
test upstream has is run or says why not, that a test that runs is in its
program and in its image, and that the header tests compile.

`not-run.toml` lists what no shard runs. A `[[test]]` entry names a test
(`DIR/NAME`) and its `reason`. An `[[api]]` entry names a header test of
`src/api`, which is compiled and never run, that does not compile against
musl's headers: its `reason`, and `says`, texts the compiler's errors must
hold, so that an entry never covers a failure of another kind.

`check` holds these:
  - each C file of `src/functional`, `src/math` and `src/regression` is in
    exactly one of the shards' lists or in `not-run.toml`, and each entry of
    either is one of those files;
  - the tests of a shard's list, the C sources of its program's `Saw.toml` and
    the links of its image to that program are the same tests, each once, and
    the image's `/etc/posixrun.list` is that list: a test that is not there
    ends in a failure of its own, which no reason is about. No two tests of a
    program have one file name, by which `common/main.c` knows them;
  - a program compiles the patched form of each file that has one;
  - no test that a shard runs does nothing on this target: a math test whose
    table of rows is empty (libc-test has none for aarch64's `long double`), or
    a test whose `main` is empty. Either passes whatever the C library does. A
    math test is in `not-run.toml` for no other reason;
  - each header test compiles, but for the `[[api]]` entries, which do not.
"""

import fnmatch
import os
import re
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor

import posixsuite

DIRS = ("functional", "math", "regression")
# Where an image links the tests, each at `DIR/NAME` below.
TOP = "/libc-test/"
# What the options.h of the header tests starts after, in `options.h.in`.
OPTIONS_MARK = "optiongroups_unistd_end"


class LibctestError(Exception):
    pass


def read_not_run(path):
    """`not-run.toml`: ({test: reason}, {header test: (reason, says)})."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    if set(doc) - {"test", "api"}:
        raise LibctestError(f"{path}: only `[[test]]` and `[[api]]` entries "
                            f"are known, not {sorted(set(doc))}")
    out = {"test": {}, "api": {}}
    for kind, keys in (("test", {"name", "reason"}),
                       ("api", {"name", "reason", "says"})):
        for entry in doc.get(kind, []):
            name = entry.get("name")
            if set(entry) != keys or not str(entry["reason"]).strip():
                raise LibctestError(f"{path}: {kind} {name!r}: an entry has "
                                    f"{sorted(keys)}, not {sorted(entry)}, "
                                    f"and a reason that says something")
            if name in out[kind]:
                raise LibctestError(f"{path}: {kind} {name!r} is named twice")
            out[kind][name] = ((entry["reason"], entry["says"])
                               if kind == "api" else entry["reason"])
    return out["test"], out["api"]


def cover_problems(sources, listed, not_run):
    """How the tests of the shards (`listed`, one entry a test and shard) and
    `not_run` together are not `sources`, each once."""
    out = []
    for test in sorted(set(listed) | set(not_run) | set(sources)):
        times = listed.count(test) + (test in not_run)
        if test not in sources:
            out.append(f"{test} is listed, and upstream has no such test")
        elif times == 0:
            out.append(f"{test} is in no shard, and not-run.toml does not "
                       f"say why")
        elif times > 1:
            out.append(f"{test} is listed {times} times, in the shards and "
                       f"not-run.toml together")
    return out


def empty_problems(empty, listed, not_run):
    """How `not_run` is wrong about the tests that do nothing on this target,
    `empty`: one that a shard runs, and a math test said not to run that has
    rows."""
    return ([f"{t} does nothing on this target, so it passes whatever the C "
             f"library does: it goes in not-run.toml"
             for t in sorted(set(empty) & set(listed))]
            + [f"{t} has rows for this target: it goes in a shard"
               for t in sorted(not_run)
               if t.startswith("math/") and t not in empty])


def program_sources(manifest):
    """The tests a program's `Saw.toml` (its text) compiles, one entry a
    source, and the files of `upstream/` it compiles as they are."""
    native = tomllib.loads(manifest)["native"]["aarch64-unknown-none-elf"]
    tests, plain = [], []
    for source in native["c-sources"]:
        found = re.fullmatch(r"\.\./(upstream|patched)/(src/(\w+)/([^/]+)\.c)",
                             source)
        if found is None:
            continue
        if found.group(1) == "upstream":
            plain.append(found.group(2))
        if found.group(3) in DIRS:
            tests.append(f"{found.group(3)}/{found.group(4)}")
    return tests, plain


def image_program(image):
    """What the archive of an image description (its text) holds of libc-test:
    the directory of its program under `posix/libc-test`, the tests it links to
    that program, one entry a link, those it links to anything else, and the
    file its `/etc/posixrun.list` is."""
    files = tomllib.loads(image)["archive"]["files"]
    top = "sawos:posix/libc-test/"
    held = [f for f in files if f.get("package", "").startswith(top)]
    if len(held) != 1:
        raise LibctestError(f"an image of libc-test holds one of its programs, "
                            f"not {[f['package'] for f in held]}")
    links, astray = [], []
    for entry in files:
        if entry["path"].startswith(TOP):
            to = links if entry.get("link") == held[0]["path"] else astray
            to.append(entry["path"].removeprefix(TOP))
    lists = [f.get("file") for f in files if f["path"] == "/etc/posixrun.list"]
    return (held[0]["package"].removeprefix(top), links, astray,
            lists[0] if lists else None)


def part_problems(shard, listed, sources, links, astray):
    """How a shard's list, its program's sources and its image's links are not
    the same tests, each once."""
    out = [f"{shard}: {t} is linked in the image to something that is not the "
           f"shard's program" for t in sorted(astray)]
    parts = (("the list", listed), ("the program's sources", sources),
             ("the image's links", links))
    for name, held in parts:
        out += [f"{shard}: {t} is twice in {name}"
                for t in sorted({t for t in held if held.count(t) > 1})]
    files = {}
    for test in sorted(set(sources)):
        files.setdefault(test.rpartition("/")[2], []).append(test)
    out += [f"{shard}: {' and '.join(tests)} have one file name, by which the "
            f"program knows a test" for tests in files.values()
            if len(tests) > 1]
    for test in sorted(set(listed) | set(sources) | set(links)):
        lost = [name for name, held in parts if test not in held]
        if lost:
            has = [name for name, held in parts if test in held]
            out.append(f"{shard}: {test} is in {' and '.join(has)} and not in "
                       f"{' or '.join(lost)}")
    return out


def unpatched_problems(program, plain, patched):
    """The files of `patched` that `program` compiles as upstream has them,
    named in its sources or matched by a `*` there."""
    return [f"{program}/Saw.toml compiles {f} as upstream has it, and "
            f"patched/{f} is there" for f in sorted(patched)
            if any(fnmatch.fnmatchcase(f, p) for p in plain)]


def api_problems(errors, expected):
    """How the header tests' compiles (`errors`, {name: the compiler's errors,
    or ""}) are not as `expected` says."""
    out = []
    for name in sorted(set(errors) | set(expected)):
        said = errors.get(name)
        if said is None:
            out.append(f"not-run.toml names the header test {name}, which "
                       f"upstream does not have")
        elif name not in expected:
            if said:
                out.append(f"the header test {name} does not compile:\n{said}")
        elif not said:
            out.append(f"the header test {name} compiles now: its entry in "
                       f"not-run.toml must go")
        else:
            lost = [s for s in expected[name][1] if s not in said]
            other = [line for line in said.splitlines() if " error: " in line
                     and not any(s in line for s in expected[name][1])]
            if lost or other:
                out.append(f"the header test {name} fails otherwise than "
                           f"not-run.toml says: {lost or other}")
    return out


def _clang(clang, posix, *args, **kw):
    musl = os.path.join(posix, "musl")
    return subprocess.run(
        [clang, "--target=aarch64-unknown-none-elf", "-nostdinc", "-std=c99",
         "-fno-builtin", "-D_POSIX_C_SOURCE=200809L", "-D_FILE_OFFSET_BITS=64",
         *(f"-I{os.path.join(musl, d)}" for d in (
             "upstream/arch/aarch64", "upstream/arch/generic", "generated",
             "upstream/include")), *args],
        capture_output=True, text=True, **kw)


def has_no_rows(text):
    """Whether a preprocessed math test's table `t` is empty."""
    return re.search(r"\bt\s*\[\s*\]\s*=\s*\{\s*\}", text) is not None


def has_empty_main(text):
    """Whether a preprocessed test's `main` does nothing."""
    return re.search(r"\bint\s+main\s*\([^)]*\)\s*\{\s*(return\s+0\s*;)?\s*\}",
                     text) is not None


def _does_nothing(clang, posix, name):
    top = os.path.join(posix, "libc-test")
    ran = _clang(clang, posix, f"-I{top}/upstream/src/common",
                 f"-I{top}/upstream/src/functional", f"-I{top}/absent",
                 "-E", "-P", os.path.join(top, "upstream", "src", name + ".c"))
    if ran.returncode != 0:
        raise LibctestError(f"{name} does not preprocess:\n{ran.stderr}")
    return (has_empty_main(ran.stdout)
            or name.startswith("math/") and has_no_rows(ran.stdout))


def _write_options(clang, posix, scratch):
    """The `options.h` the header tests include, as libc-test's Makefile makes
    it: the names of the options musl's `unistd.h` says it has."""
    with open(os.path.join(posix, "libc-test", "upstream", "src", "common",
                           "options.h.in")) as f:
        ran = _clang(clang, posix, "-E", "-P", "-", input=f.read())
    text = ran.stdout.partition(OPTIONS_MARK)[2].split()
    if ran.returncode != 0 or not text or len(text) % 2:
        raise LibctestError(f"options.h could not be made: {ran.stderr}")
    with open(os.path.join(scratch, "options.h"), "w") as f:
        for name, value in zip(text[::2], text[1::2]):
            f.write(f"#define {name} {value}\n")


def _api_errors(clang, posix, scratch, name):
    """What the compiler says of a header test, "" when it compiles.

    libc-test's own flags (its Makefile's for `api`), less the warnings clang
    has and the compilers it was written for do not: a definition with no
    prototype, a `switch` on a comparison and a type defined in `offsetof`."""
    top = os.path.join(posix, "libc-test", "upstream", "src")
    ran = _clang(clang, posix, f"-I{scratch}", f"-I{top}/common",
                 "-D_XOPEN_SOURCE=700", "-pedantic-errors", "-Werror",
                 "-Wno-unused", "-Wno-strict-prototypes", "-Wno-switch-bool",
                 "-Wno-c23-extensions", "-fsyntax-only",
                 os.path.join(top, "api", name + ".c"))
    return ran.stderr if ran.returncode != 0 else ""


def _names(posix, sub):
    path = os.path.join(posix, "libc-test", "upstream", "src", sub)
    return sorted(f[:-2] for f in os.listdir(path) if f.endswith(".c"))


def listed_tests(lists):
    """The tests the shards run, by `DIR/NAME`, from the program each line
    names, which is the test's own path in the archive."""
    out = []
    for path in lists:
        for name, argv in posixsuite.read_list(path)[2]:
            test = argv[0].removeprefix(TOP)
            if len(argv) != 1 or name != test.replace("/", "."):
                raise LibctestError(f"{path}: the test {name} is run as "
                                    f"{' '.join(argv)}, not as "
                                    f"/libc-test/DIR/NAME")
            out.append(test)
    return out


def _read(path):
    with open(path) as f:
        return f.read()


def _patched(posix):
    top = os.path.join(posix, "libc-test", "patched")
    return [os.path.relpath(os.path.join(d, f), top)
            for d, _dirs, files in os.walk(top) for f in files]


def shard_problems(posix, shards):
    """How the parts of the shards, a list file and an image description each,
    do not agree with one another, and what a program compiles unpatched."""
    top = os.path.join(posix, "libc-test")
    out, patched = [], _patched(posix)
    programs = {"common"}
    for path, image in shards:
        name = os.path.basename(path)
        program, links, astray, held = image_program(_read(image))
        programs.add(program)
        if held != f"sawos:posix/libc-test/{name}":
            out.append(f"{os.path.basename(image)}: /etc/posixrun.list is "
                       f"{held}, not the shard's {name}")
        sources, _plain = program_sources(
            _read(os.path.join(top, program, "Saw.toml")))
        out += part_problems(name, listed_tests([path]), sources, links,
                             astray)
    for program in sorted(programs):
        _tests, plain = program_sources(
            _read(os.path.join(top, program, "Saw.toml")))
        out += unpatched_problems(program, plain, patched)
    return out


def check(clang, posix, shards, scratch, jobs):
    """Every check of the module's header. `shards` is the list file and the
    image description of each shard."""
    not_run, api = read_not_run(os.path.join(posix, "libc-test",
                                             "not-run.toml"))
    listed = listed_tests([path for path, _image in shards])
    sources = [f"{d}/{n}" for d in DIRS for n in _names(posix, d)]
    os.makedirs(scratch, exist_ok=True)
    _write_options(clang, posix, scratch)
    headers = _names(posix, "api")
    with ThreadPoolExecutor(jobs) as pool:
        empty = [t for t, none in zip(sources, pool.map(
            lambda t: _does_nothing(clang, posix, t), sources)) if none]
        errors = dict(zip(headers, pool.map(
            lambda n: _api_errors(clang, posix, scratch, n), headers)))
    problems = (cover_problems(sources, listed, not_run)
                + shard_problems(posix, shards)
                + empty_problems(empty, listed, not_run)
                + api_problems(errors, api))
    if problems:
        raise LibctestError("\n".join(problems))


_MANIFEST = """
[native.aarch64-unknown-none-elf]
c-sources = ["../upstream/src/functional/a.c", "../patched/src/math/b.c",
             "../upstream/src/common/c.c", "main.c"]
"""
_IMAGE = """
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/t" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/math/b", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/t.list" },
]
"""


def _part_rows():
    """Fixtures of the check of a shard's parts: a list, a manifest and an
    image that agree, and each with one test missing, added or twice, read as
    the real files are."""
    def parts(listed=("functional/a", "math/b"), manifest=_MANIFEST,
              image=_IMAGE):
        program, links, astray, held = image_program(image)
        if (program, held) != ("t", "sawos:posix/libc-test/t.list"):
            raise LibctestError(f"the fixture image is read as {program}, "
                                f"{held}")
        return part_problems("t", list(listed), program_sources(manifest)[0],
                             links, astray)

    def cut(text, old, new=""):
        assert text.count(old) == 1, old
        return text.replace(old, new)

    a_source = '"../upstream/src/functional/a.c", '
    a_link = '  { path = "/libc-test/functional/a", link = "/bin/t" },\n'
    here, away = "functional/a is in ", " and not in "
    lst, src, lnk = "the list", "the program's sources", "the image's links"
    return [
        ("a shard whose parts agree", parts(), None),
        ("a test the list lacks", parts(listed=["math/b"]),
         f"{here}{src} and {lnk}{away}{lst}"),
        ("a test the program lacks", parts(manifest=cut(_MANIFEST, a_source)),
         f"{here}{lst} and {lnk}{away}{src}"),
        ("a test the image lacks", parts(image=cut(_IMAGE, a_link)),
         f"{here}{lst} and {src}{away}{lnk}"),
        ("a test only the list has", parts(
            manifest=cut(_MANIFEST, a_source), image=cut(_IMAGE, a_link)),
         f"{here}{lst}{away}{src} or {lnk}"),
        ("a test only the program has", parts(
            listed=["math/b"], image=cut(_IMAGE, a_link)),
         f"{here}{src}{away}{lst} or {lnk}"),
        ("a test only the image has", parts(
            listed=["math/b"], manifest=cut(_MANIFEST, a_source)),
         f"{here}{lnk}{away}{lst} or {src}"),
        ("a source twice", parts(manifest=cut(
            _MANIFEST, a_source, a_source * 2)),
         "functional/a is twice in the program's sources"),
        ("two tests of one file name", parts(
            listed=["functional/a", "math/a"],
            manifest=cut(_MANIFEST, "math/b", "math/a"),
            image=cut(_IMAGE, "math/b", "math/a")),
         "functional/a and math/a have one file name"),
        ("a link to another program", parts(image=cut(
            _IMAGE, a_link, a_link.replace("/bin/t", "/bin/toybox"))),
         "functional/a is linked in the image to something"),
        ("programs that compile what is patched", unpatched_problems(
            "t", program_sources(_MANIFEST)[1], ["src/math/b.c"]), None),
        ("a program that compiles a test unpatched", unpatched_problems(
            "t", program_sources(_MANIFEST)[1], ["src/functional/a.c"]),
         "compiles src/functional/a.c as upstream has it"),
        ("a program that compiles a helper unpatched", unpatched_problems(
            "t", program_sources(_MANIFEST)[1], ["src/common/c.c"]),
         "compiles src/common/c.c as upstream has it"),
        ("a program that compiles one unpatched by a pattern",
         unpatched_problems("t", ["src/common/*.c"], ["src/common/c.c"]),
         "compiles src/common/c.c as upstream has it"),
    ]


def check_red():
    """Each comparison of `check` refuses what it is for, over tables made
    here, and passes tables that agree."""
    sources = ["functional/a", "math/b", "math/c"]
    said = "x.c:3:1: error: use of undeclared identifier '_SC_X'\n"
    want = {"x": ("no such name", ["_SC_X"])}
    rows = [
        ("a whole suite", cover_problems(sources, ["functional/a", "math/b"],
                                         {"math/c": "r"}), None),
        ("a test in no shard", cover_problems(sources, ["math/b"],
                                              {"math/c": "r"}),
         "functional/a is in no shard"),
        ("a test in two shards", cover_problems(
            sources, ["functional/a", "functional/a", "math/b"],
            {"math/c": "r"}), "functional/a is listed 2 times"),
        ("a test run and said not to be", cover_problems(
            sources, sources, {"math/c": "r"}), "math/c is listed 2 times"),
        ("a test upstream does not have", cover_problems(
            sources, sources + ["math/z"], {}), "no such test"),
        ("rows as they are", empty_problems(["math/c"], ["math/b"],
                                            {"math/c": "r"}), None),
        ("a test that does nothing and that a shard runs", empty_problems(
            ["functional/a"], ["functional/a", "math/b"], {}),
         "functional/a does nothing"),
        ("a test with rows that no shard runs", empty_problems(
            [], ["math/b"], {"math/c": "r"}), "math/c has rows"),
        ("header tests as they are", api_problems({"x": said, "y": ""}, want),
         None),
        ("a header test that does not compile", api_problems(
            {"x": said, "y": said}, want), "y does not compile"),
        ("one that compiles now", api_problems({"x": "", "y": ""}, want),
         "x compiles now"),
        ("one that fails otherwise as well", api_problems(
            {"x": said + "x.c:4:1: error: other\n"}, want),
         "fails otherwise"),
        ("an entry for no header test", api_problems({}, want),
         "does not have"),
        *_part_rows(),
    ]
    for what, problems, need in rows:
        text = "\n".join(problems)
        if (need is None and problems) or (need and need not in text):
            raise LibctestError(f"{what}: the check says {text!r}, not "
                                f"{need!r}")
    for text, none in (("static struct l_l t[] = {\n};\n", True),
                       ('static struct d_d t[] = {\n{"a.h", 1, 0, 1.0},\n};\n',
                        False)):
        if has_no_rows(text) != none:
            raise LibctestError(f"the table of {text!r} is read as "
                                f"{'having' if none else 'lacking'} rows")
    for text, none in (("int main(void)\n{\n return 0;\n}\n", True),
                       ("int main() {}\n", True),
                       ("int main(void)\n{\n return f();\n}\n", False),
                       ("int main(void)\n{\n g();\n return 0;\n}\n", False)):
        if has_empty_main(text) != none:
            raise LibctestError(f"the main of {text!r} is read as doing "
                                f"{'something' if none else 'nothing'}")
