"""The test runner's cases, read from the tree's files.

A family of cases is one TOML file: `tests/cases/gate/FAMILY.toml` holds cases
of the gate and `tests/cases/xtensa/FAMILY.toml` cases of the ESP32-S3 and
ESP32 smokes. `tests/cases/smoke.toml` says which cases a smoke builds and
boots, and `PACKAGE/mutants.toml` holds the mutants of a hosted package's
tests. `docs/formats.md` ("Case files") states the format, and `casekinds` has
the keys and what each takes.

`load(root)` reads every file and answers a `Cases`, whose rows are dicts in
the shape the runner builds, boots and judges, a key's `-` an `_` there. It
answers nothing half read: the first file, key or value it does not know is a
`CaseError` that names the file and the case.
"""

import ast
import os
import re
import subprocess
import tomllib

import casekinds
from casekinds import (BOARDS, CASE_KEYS, DEFAULTS, INSTEAD, KERNEL_KEYS,
                       MAKING_KEYS, MUTANT_KEYS, NEEDS, SMOKE_KEYS, SMOKES,
                       TABLES, UNBOOTED, XTENSA_KEYS, XTENSA_MAKING_KEYS,
                       CaseError, py, spelling, table, text)

FORMAT = 1
SUITES = ("gate", "xtensa")
CASES_DIR = "tests/cases"
SMOKE_FILE = CASES_DIR + "/smoke.toml"
MUTANTS_FILE = "mutants.toml"
# The directories a hosted package's mutants may lie under.
PACKAGE_DIRS = ("drivers", "posix", "rt", "tools")

# The keys of a suite's `[[case]]`, apart by whether they are the row's own.
SUITE_MAKING = {"gate": MAKING_KEYS,
                "xtensa": {**MAKING_KEYS, **XTENSA_MAKING_KEYS}}
SUITE_KEYS = {"gate": CASE_KEYS, "xtensa": {**CASE_KEYS, **XTENSA_KEYS}}

# What a gate's case is named on the PSRAM board, and what a case of both S3
# boards is there.
R8_SUFFIX = "_r8"


class Row:
    """One table of a file while it is read: where a refusal points."""

    def __init__(self, root, rel, what, lists=None):
        self.root, self.rel, self.what = root, rel, what
        self.lists = lists or {}
        self.used = set()

    def fail(self, why):
        raise CaseError(f"{self.rel}: {self.what}: {why}")

    def shared(self, key, name):
        text(self, key, name)
        if name not in self.lists:
            self.fail(f"`{key}` names the list `{name}`, which the file's "
                      "`[lists]` has not")
        self.used.add(name)
        return self.lists[name]

    def read(self, key, name):
        try:
            with open(name, encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            self.fail(f"`{key}`: {os.path.relpath(name, self.root)}: "
                      f"{e.strerror}")


class Cases:
    """Every case of the tree.

    `rows`      a suite's rows by name, in the report's order: the files by
                name, then each file's own order
    `own`       the rows of each Xtensa board's own cases, by name
    `files`     the names each file holds, by its path from the tree's top
    `timeouts`  the reason of each case that may be red by its timeout
    `builds`    the gate's cases each Xtensa board builds
    `boots`     the cases each smoke boots, of those it does not boot anyway
    `mutants`   the hosted packages' mutants
    """

    def __init__(self):
        self.rows = {suite: {} for suite in SUITES}
        self.own = {board: {} for board in BOARDS}
        self.files = {}
        self.timeouts = {}
        self.builds = {board: [] for board in BOARDS}
        self.boots = {platform: [] for platform in SMOKES}
        self.mutants = []

    def file_of(self, name, suites=SUITES):
        """The file that holds the case `name`, in the first of `suites` that
        has it; a copy for the PSRAM board is in its original's file."""
        for name in (name, name.removesuffix(R8_SUFFIX)):
            for suite in suites:
                if name in self.rows[suite]:
                    return next(rel for rel, names in self.files.items()
                                if rel.startswith(f"{CASES_DIR}/{suite}/")
                                and name in names)
        return None

    def board_rows(self, board):
        """The rows of the Xtensa board `board`: its own cases, then the
        gate's that it builds."""
        return ([dict(row) for row in self.own[board].values()]
                + [dict(self.rows["gate"][name])
                   for name in self.builds[board]])

    def board_names(self, board):
        """The name each row of `board_rows` runs under. On the PSRAM board a
        case the ESP32-S3 has too is named `NAME_r8`."""
        names = [*self.own[board], *self.builds[board]]
        if board != "esp32s3-r8":
            return names
        both = {*self.own["esp32s3"], *self.builds["esp32s3"]}
        return [n + R8_SUFFIX if n in both else n for n in names]


# =============================================================================
# Reading
# =============================================================================


def parse(root, rel, tables):
    """The document of the file `rel`, whose top level holds `format` and any
    of `tables`."""
    try:
        with open(os.path.join(root, rel), "rb") as f:
            doc = tomllib.loads(f.read().decode("utf-8"))
    except OSError as e:
        raise CaseError(f"{rel}: {e.strerror}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise CaseError(f"{rel}: {e}") from None
    if not doc:
        raise CaseError(f"{rel}: the file is empty")
    if next(iter(doc)) != "format" or doc["format"] != FORMAT:
        raise CaseError(f"{rel}: the first key must be `format = {FORMAT}`")
    for key in doc:
        if key != "format" and key not in tables:
            raise CaseError(f"{rel}: the file has no key `{key}`")
    for key, kind in tables.items():
        if key in doc and not (isinstance(doc[key], kind)
                               and (kind is dict
                                    or all(isinstance(x, dict)
                                           for x in doc[key]))):
            raise CaseError(f"{rel}: `{key}` must be "
                            + ("a table" if kind is dict
                               else "an array of tables"))
    return doc


def _named(rel, what, entries, key="name"):
    """`entries` by their `name`, each held to have one of its own."""
    out = {}
    for i, entry in enumerate(entries):
        name = entry.get(key)
        if not isinstance(name, str) or not name:
            raise CaseError(f"{rel}: [[{what}]] number {i + 1} has no {key}")
        if name in out:
            raise CaseError(f"{rel}: [[{what}]] {name}: the name is used "
                            "twice")
        out[name] = entry
    return out


def _check_places(root):
    """The top of the cases' directory holds the suites and the smokes."""
    for name in sorted(os.listdir(os.path.join(root, CASES_DIR))):
        if name not in SUITES and f"{CASES_DIR}/{name}" != SMOKE_FILE:
            raise CaseError(f"{CASES_DIR}/{name}: a case file lies in "
                            + " or ".join(f"{CASES_DIR}/{s}" for s in SUITES))


def _toml_files(root, rel):
    """The files of the directory `rel`, by name, each a `.toml`."""
    out = []
    for name in sorted(os.listdir(os.path.join(root, rel))):
        if not name.endswith(".toml"):
            raise CaseError(f"{rel}/{name}: not a `.toml` file")
        out.append(f"{rel}/{name}")
    return out


def _read_family(cases, root, rel, suite, raw):
    """Read the file `rel` into `raw`: each case's own keys, converted."""
    doc = parse(root, rel, {"case": list, "kernel": list, "lists": dict})
    entries = _named(rel, "case", doc.get("case", []))
    if not entries:
        raise CaseError(f"{rel}: the file holds no case")
    keys = {**SUITE_MAKING[suite], **SUITE_KEYS[suite]}
    lists, used = doc.get("lists", {}), set()
    kernels = {}
    for name, entry in _named(rel, "kernel", doc.get("kernel", [])).items():
        row = Row(root, rel, f"[[kernel]] {name}", lists)
        kernels[name] = table(KERNEL_KEYS)(row, "kernel", entry)["mutate"]
        used |= row.used
    booted = set()
    for name, entry in entries.items():
        row = Row(root, rel, f"[[case]] {name}", lists)
        got = {}
        for key, value in entry.items():
            if key not in keys:
                row.fail(f"no key `{key}`{spelling(keys, key)}")
            got[py(key)] = keys[key](row, key, value)
        for own in (got, *got.get("on", {}).values()):
            kernel = own.get("mutant_kernel")
            if kernel is None:
                continue
            if kernel not in kernels:
                row.fail(f"`mutant-kernel` names `{kernel}`, which no "
                         "[[kernel]] of the file is")
            if "mutate" in own:
                row.fail("`mutate` and `mutant-kernel` are one or the other")
            own["mutate"] = kernels[kernel]
            booted.add(kernel)
        if name in raw:
            raise CaseError(f"{rel}: [[case]] {name}: the name is used "
                            f"twice, here and in {raw[name][0]}")
        used |= row.used
        raw[name] = (rel, got)
    for name in kernels:
        if name not in booted:
            raise CaseError(f"{rel}: [[kernel]] {name}: no case boots it")
    for name in lists:
        if name not in used:
            raise CaseError(f"{rel}: [lists] {name}: no case uses it")
    cases.files[rel] = list(entries)


def _over(row, of, base, own):
    """The row `base`, which is the case `of`'s, with the keys of `own` in
    place of its own and less the ones `own` is `without`: a key every row has
    is its default again."""
    out = {k: v for k, v in base.items() if k not in ("name", "expect_red")}
    for key in own.get("without", ()):
        if py(key) not in out:
            row.fail(f"`without` names `{key}`, which `{of}` has not")
        if key == "red-by":
            row.fail(f"`without` takes `red-by` from `{of}`: a case that is no "
                     "mutant is like the one it is a mutant of")
        del out[py(key)]
        if py(key) in DEFAULTS:
            out[py(key)] = _default(row.root, py(key))
    if "mutate" in own and "mutant_kernel" not in own:
        out.pop("mutant_kernel", None)
    out.update((k, v) for k, v in own.items() if k != "without")
    if "mutate" not in out:
        out.pop("mutant_kernel", None)
    return out


def _default(root, key):
    value = DEFAULTS[key]
    return os.path.join(root, *value.split("/")) if key == "src" else value


def _whole(row, out, making):
    """Hold the keys of a whole row, and the keys `making` that say how it was
    made, to each other, and state what follows from them."""
    has = {k for k in (*out, *making) if k != "name"}
    for key, needs in NEEDS.items():
        for need in needs if py(key) in has else ():
            ways = need.split("|")
            if not any(py(k) in has for k in ways):
                row.fail(f"`{key}` needs "
                         + " or ".join(f"`{k}`" for k in ways))
    for key, others in INSTEAD.items():
        for other in others if py(key) in has else ():
            if py(other) in has:
                row.fail(f"`{key}` is in place of `{other}`, and the case has "
                         "both")
    if "expect_out" not in out and not any(py(k) in out for k in UNBOOTED):
        row.fail("a case that boots needs `expect-out`")
    if out.get("src", "") is None:
        del out["src"]
    if "red_by" in out:
        out["expect_red"] = True
    return out


def _resolve(root, suite, raw, name, made, gate, above=()):
    """The whole row of the case `name`: what it is like, less what it is
    `without`, then its own keys. An Xtensa case may be like one of `gate`,
    the gate's rows, that has its own name or one no Xtensa case has."""
    if name in made:
        return made[name]
    rel, got = raw[name]
    row = Row(root, rel, f"[[case]] {name}")
    base = got.get("like")
    if base is None:
        if "without" in got:
            row.fail("`without` needs `like`")
        of = {key: _default(root, key) for key in DEFAULTS}
    elif base in gate and (base == name or base not in raw):
        of = gate[base]
    elif base in (name, *above):
        row.fail(f"`like` comes back to it: "
                 f"{' -> '.join((*above, name, base))}")
    elif base in raw:
        of = _resolve(root, suite, raw, base, made, gate, (*above, name))
    else:
        row.fail(f"`like` names `{base}`, which is no case of the {suite} "
                 "suite")
    making = {py(k) for k in SUITE_MAKING[suite]} - {"without"}
    out = _over(row, base, of,
                {k: v for k, v in got.items() if k not in making})
    made[name] = dict(_whole(row, out, making & got.keys()), name=name)
    return made[name]


def _read_boards(cases, root, raw):
    """The row of each Xtensa case on each of its boards: the case's, with
    what it has of its own there, and the image description of the board's
    profile alone."""
    for name, (rel, got) in raw.items():
        row = Row(root, rel, f"[[case]] {name}")
        boards, on = got.get("boards", ["esp32s3"]), got.get("on", {})
        if not boards or len(set(boards)) != len(boards):
            row.fail("`boards` must name each board once, and one at least")
        for board in on:
            if board not in boards:
                row.fail(f"`on` has `{board}`, which `boards` has not")
            if "red_by" in on[board]:
                row.fail(f"`on.{board}` has `red-by`: a case is a mutant on "
                         "every board it has or on none")
        for board in boards:
            out = cases.rows["xtensa"][name]
            if board in on:
                at = Row(root, rel, f"[[case]] {name}: on.{board}")
                out = _whole(at, _over(at, name, out, on[board]),
                             {"timeout_red"} & got.keys())
            images = out.get("image_file")
            if images and BOARDS[board] in images:
                images = {BOARDS[board]: images[BOARDS[board]]}
                out = dict(out, image_file=images)
            cases.own[board][name] = dict(out, name=name)


def _check_board_names(cases):
    """Hold the names of the cases one run of the boards has to one case each:
    a case's files are named for it. The ESP32-S3 and its PSRAM board are one
    run."""
    for run in (("esp32s3", "esp32s3-r8"), ("esp32",)):
        seen = {}
        for board in run:
            own = len(cases.own[board])
            for i, (name, as_named) in enumerate(zip(
                    [*cases.own[board], *cases.builds[board]],
                    cases.board_names(board))):
                rel = cases.file_of(name, ("xtensa" if i < own else "gate",))
                if as_named in seen:
                    raise CaseError(
                        f"{rel}: [[case]] {name}: the name it has on the "
                        f"{board}, `{as_named}`, is that of "
                        f"{seen[as_named]} too")
                seen[as_named] = f"`{name}` of {rel}"


def _read_smoke(cases, root):
    """The smokes' lists: the gate's cases an Xtensa board builds, and the
    cases a smoke boots. Each name must be a case the platform has."""
    rel = SMOKE_FILE
    doc = parse(root, rel, {"smoke": list})
    entries = _named(rel, "smoke", doc.get("smoke", []), "platform")
    for platform in SMOKES:
        if platform not in entries:
            raise CaseError(f"{rel}: no [[smoke]] is for `{platform}`")
    gate = cases.rows["gate"]
    for platform, entry in entries.items():
        row = Row(root, rel, f"[[smoke]] {platform}")
        got = table(SMOKE_KEYS)(row, "smoke", entry)
        for key in ("builds", "boots"):
            names = [n for group in got.get(key, []) for n in group["cases"]]
            for n in names:
                if names.count(n) > 1:
                    row.fail(f"`{key}` names `{n}` twice")
            got[key] = names
        if platform in BOARDS:
            for n in got["builds"]:
                if n not in gate:
                    row.fail(f"`builds` names `{n}`, which is no case of the "
                             "gate")
            like = got.get("like")
            if like is not None:
                if like not in cases.builds or not cases.builds[like]:
                    row.fail(f"`like` names `{like}`, which must come before "
                             "it and build cases")
                left = got.get("without", [])
                for n in left:
                    if n not in cases.builds[like]:
                        row.fail(f"`without` names `{n}`, which `{like}` does "
                                 "not build")
                got["builds"] += [n for n in cases.builds[like]
                                  if n not in left]
            cases.builds[platform] = got["builds"]
        elif {"builds", "like", "without"} & {k for k in got if got[k]}:
            row.fail("a profile of the gate builds every case: it has "
                     "`boots` alone")
        cases.boots[platform] = got["boots"]
    _check_board_names(cases)
    for platform, names in cases.boots.items():
        have = platform_names(cases, platform)
        for n in names:
            if n not in have:
                raise CaseError(f"{rel}: [[smoke]] {platform}: `boots` names "
                                f"`{n}`, which is no case of it")


def platform_names(cases, platform):
    """The names of the cases `platform` has, as its report spells them."""
    if platform not in BOARDS:
        return set(cases.rows["gate"])
    return set(cases.board_names(platform))


def _read_mutants(root, rel):
    """The rows of a package's `mutants.toml`."""
    doc = parse(root, rel, {"mutant": list})
    entries = _named(rel, "mutant", doc.get("mutant", []))
    if not entries:
        raise CaseError(f"{rel}: the file holds no mutant")
    out = []
    for name, entry in entries.items():
        row = Row(root, rel, f"[[mutant]] {name}")
        got = table(MUTANT_KEYS)(row, "mutant", entry)
        out.append(dict(got, package=os.path.join(
            root, *rel.split("/")[:-1])))
    return out


def _mutant_files(root):
    """Every `mutants.toml` beside a package's `Saw.toml`, by path."""
    out = []
    for top in PACKAGE_DIRS:
        for at, dirs, files in os.walk(os.path.join(root, top)):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            if MUTANTS_FILE in files:
                rel = os.path.relpath(at, root).replace(os.sep, "/")
                if "Saw.toml" not in files:
                    raise CaseError(f"{rel}/{MUTANTS_FILE}: no package here")
                out.append(f"{rel}/{MUTANTS_FILE}")
    return sorted(out)


def load(root, suites=SUITES, smoke=True, hosted=True):
    """Every case of the tree at `root`, as a `Cases`."""
    cases = Cases()
    if suites:
        _check_places(root)
    for suite in suites:
        raw = {}
        for rel in _toml_files(root, f"{CASES_DIR}/{suite}"):
            _read_family(cases, root, rel, suite, raw)
        made = {}
        gate = cases.rows["gate"] if suite != "gate" else {}
        cases.rows[suite] = {name: _resolve(root, suite, raw, name, made, gate)
                             for name in raw}
        for name, (rel, got) in raw.items():
            if "timeout_red" in got:
                cases.timeouts[name] = got["timeout_red"]
        if suite == "xtensa":
            _read_boards(cases, root, raw)
    if smoke:
        _read_smoke(cases, root)
    if hosted:
        seen = {}
        for rel in _mutant_files(root):
            for row in _read_mutants(root, rel):
                if row["name"] in seen:
                    raise CaseError(
                        f"{rel}: [[mutant]] {row['name']}: the name is used "
                        f"twice, here and in {seen[row['name']]}")
                seen[row["name"]] = rel
                cases.mutants.append(row)
            cases.files[rel] = [n for n, at in seen.items() if at == rel]
    return cases


# =============================================================================
# The names main has
# =============================================================================


def names_in(rel, body):
    """The names a case file's text holds, or none when it does not parse."""
    try:
        doc = tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return []
    what = "mutant" if rel.endswith("/" + MUTANTS_FILE) else "case"
    entries = doc.get(what, [])
    return [e["name"] for e in entries if isinstance(e, dict) and "name" in e]


def lost(root, cases, ref="main"):
    """A line for each case and mutant that `ref` has and the tree has not,
    found from the files that differ from it."""
    def git(*args):
        proc = subprocess.run(["git", "-C", root, *args], capture_output=True)
        return proc.stdout.decode("utf-8") if proc.returncode == 0 else None
    if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}") is None:
        return [f"no `{ref}` to hold the names of the cases to"]
    changed = git("diff", "--name-only", "--no-renames", ref, "--", CASES_DIR,
                  f"*/{MUTANTS_FILE}")
    out = []
    for rel in (changed or "").split("\n"):
        if not rel or rel == SMOKE_FILE:
            continue
        was = git("show", f"{ref}:{rel}")
        if was is None:
            continue
        suite = rel.split("/")[2] if rel.startswith(CASES_DIR + "/") else None
        have = (cases.rows.get(suite, {}) if suite
                else {m["name"] for m in cases.mutants})
        what = "case" if suite else "hosted mutant"
        out += [f"{ref} has the {what} {name} ({rel}) and this tree has not"
                for name in names_in(rel, was) if name not in have]
    return out


# =============================================================================
# The refusals, each held to a fixture
# =============================================================================

# Each directory of `tests/case-files/` is a tree with one mistake in it, and
# what the refusal must say: the file, the case and the mistake.
FIXTURES = "tests/case-files"
_AT = "tests/cases/gate/timers.toml: "
_XT = "tests/cases/xtensa/clock.toml: "
_SMOKE = SMOKE_FILE + ": "
REFUSALS = {
    "empty_file": "tests/cases/gate/empty.toml: the file is empty",
    "no_format": _AT + "the first key must be `format = 1`",
    "not_toml": _AT + "Illegal character",
    "unknown_table": _AT + "the file has no key `cases`",
    "no_case": _AT + "the file holds no case",
    "no_name": _AT + "[[case]] number 2 has no name",
    "unknown_key": _AT + "[[case]] good: no key `expct-status`",
    "underscore_key": _AT + "[[case]] good: no key `expect_status`: it is "
                            "`expect-status`",
    "unknown_value": _AT + "[[case]] good: `arches` must be one of riscv32, ",
    "wrong_type": _AT + "[[case]] good: `expect-status` must be a count",
    "path_outside": _AT + "[[case]] good: `src` must be a path from the "
                          "tree's top, with no `..`",
    "name_twice": _AT + "[[case]] good: the name is used twice",
    "name_twice_apart": _AT + "[[case]] good: the name is used twice, here "
                              "and in tests/cases/gate/clocks.toml",
    "other_file": "tests/cases/gate/timers.toml.orig: not a `.toml` file",
    "other_place": "tests/cases/timers.toml: a case file lies in "
                   "tests/cases/gate or tests/cases/xtensa",
    "like_nothing": _AT + "[[case]] good_mutant: `like` names `god`, which "
                          "is no case of the gate suite",
    "like_itself": _AT + "[[case]] two: `like` comes back to it: "
                         "one -> two -> one",
    "without_nothing": _AT + "[[case]] bare: `without` names `expect-tail`, "
                             "which `good` has not",
    "timeout_red_alone": _AT + "[[case]] good: `timeout-red` needs `red-by`",
    "edit_half": _AT + "[[case]] good: `mutate[0]` needs `old` and `new`",
    "edit_two_places": _AT + "[[case]] good: `mutate[0]` names a package and "
                             "a module",
    "kernel_unknown": _AT + "[[case]] good: `mutant-kernel` names `nocheck`",
    "kernel_unused": _AT + "[[kernel]] nocheck: no case boots it",
    "list_unknown": _AT + "[[case]] good: `expect-out` names the list `up`",
    "list_unused": _AT + "[lists] up: no case uses it",
    "board_unknown": _XT + "[[case]] good: `boards` must be one of esp32s3, ",
    "board_not_its_own": _XT + "[[case]] good: `on` has `esp32`, which "
                               "`boards` has not",
    "smoke_unknown_case": _SMOKE + "[[smoke]] riscv32-flat: `boots` names "
                                   "`gone`, which is no case of it",
    "smoke_twice": _SMOKE + "[[smoke]] riscv32-flat: `boots` names `good` "
                            "twice",
    "smoke_missing": _SMOKE + "no [[smoke]] is for `esp32`",
    "smoke_builds_unknown": _SMOKE + "[[smoke]] esp32s3: `builds` names "
                                     "`gone`, which is no case of the gate",
    "mutant_unknown_key": "drivers/one/mutants.toml: [[mutant]] open-any: "
                          "`mutant` has no key `red`",
    "mutant_without_test": "drivers/one/mutants.toml: [[mutant]] open-any: "
                           "`mutant` needs `test`",
    "mutant_name_twice": "drivers/two/mutants.toml: [[mutant]] open-any: the "
                         "name is used twice, here and in "
                         "drivers/one/mutants.toml",
    "mutant_no_package": "drivers/one/mutants.toml: no package here",
    "same_as_host_no_prefix":
        _AT + "[[case]] good: `same-as-host` needs `prefix`",
    "same_as_host_args_wrong":
        _AT + "[[case]] good: `same-as-host.args` must be an array",
    "same_as_host_stdin_wrong":
        _AT + "[[case]] good: `same-as-host.stdin` must be a string",
    "same_as_host_after_empty":
        _AT + "[[case]] good: `same-as-host.after` must be a string that is "
        "not empty",
    "count_negative":
        _AT + "[[case]] good: `expect-status` must be a count, an integer "
        "from 0 up",
    "boots_none": _AT + "[[case]] good: `boots` must be an integer from 1 up",
    "integer_wrong":
        _AT + "[[case]] good: `slab-block.rows.root-offset` must be an "
        "integer",
    "flag_wrong": _AT + "[[case]] good: `tick` must be true or false",
    "flag_false": _AT + "[[case]] good: `stack-peak` must be true, or left out",
    "text_empty":
        _AT + "[[case]] good: `expect-tail` must be a string that is not "
        "empty",
    "expect_out_empty_text":
        _AT + "[[case]] good: `expect-out` must be a string that is not empty",
    "red_by_empty_text":
        _AT + "[[case]] good: `red-by` must be a string that is not empty",
    "text_wrong": _AT + "[[case]] good: `input-env.NAME` must be a string",
    "list_wrong": _AT + "[[case]] good: `qemu-args` must be an array",
    "arches_empty":
        _AT + "[[case]] good: `arches` must be an array of one element at "
        "least",
    "expect_text_one": _AT + "[[case]] good: `expect-text` must be an array",
    "array_length": _AT + "[[case]] good: `fault-pc-in` must be an array of 3",
    "table_wrong": _AT + "[[case]] good: `net` must be a table",
    "one_of_two":
        _AT + "[[case]] good: `slab-block.rows` needs one of `base` and "
        "`root-offset`",
    "names_wrong": _AT + "[[case]] good: `cpu` must be a table",
    "name_unknown": _AT + "[[case]] good: `cpu` has no key `riscv`",
    "numbers_wrong": _AT + "[[case]] good: `expect-stack-peak` must be a table",
    "number_wrong":
        _AT + "[[case]] good: `expect-stack-peak` has `root` where a number "
        "belongs",
    "plan_wrong": _AT + "[[case]] good: `root-plan` must be a table",
    "expected_wrong": _AT + "[[case]] good: `expect-out` must be an array",
    "lines_unended":
        _AT + "[[case]] good: `expect-out` must be `lines` that end with a "
        "line break",
    "given_unknown":
        _AT + "[[case]] good: `expect-out` must be texts, or `given` one of "
        "board-areas",
    "expected_unknown":
        _AT + "[[case]] good: `expect-out` holds {'riscv': ['one']}, which is "
        "neither",
    "region_kind_unknown":
        _AT + "[[case]] good: `slab-block.rows.kind` must be `ram`, `device`, "
        "`pool` or",
    "edits_wrong": _AT + "[[case]] good: `mutate` must be an array of tables",
    "edit_whole_and_half":
        _AT + "[[case]] good: `mutate[0]`: `whole` takes a package and no "
        "`old` or",
    "edit_whole_gone":
        _AT + "[[case]] good: `mutate[0]`: tests/one/one.saw: No such file",
    "kernel_and_edits":
        _AT + "[[case]] good: `mutate` and `mutant-kernel` are one or the "
        "other",
    "directory": "tests/cases/gate/timers.toml: Is a directory",
    "tables_wrong": _AT + "`lists` must be a table",
    "without_alone": _AT + "[[case]] good: `without` needs `like`",
    "without_red_by":
        _AT + "[[case]] second: `without` takes `red-by` from `good`",
    "without_red":
        _AT + "[[case]] second: `without` names `expect-red`, which `good` "
        "has not",
    "tier_no_reason": _AT + "[[case]] good: `tier` needs `tier-reason`",
    "needs_from_like": _AT + "[[case]] second: `expect-peer` needs `net`",
    "in_place_and_both":
        _AT + "[[case]] good: `dialogue` is in place of `stdin`, and the case "
        "has both",
    "no_expect_out":
        _AT + "[[case]] good: a case that boots needs `expect-out`",
    "board_twice":
        _XT + "[[case]] good: `boards` must name each board once, and one at "
        "least",
    "board_red_by":
        _XT + "[[case]] good: `on.esp32s3` has `red-by`: a case is a mutant "
        "on every board it has or on none",
    "board_kernel_unknown": _XT + "[[case]] good: `mutant-kernel` names `nope`",
    "board_without_nothing":
        _XT + "[[case]] good: on.esp32s3: `without` names `expect-tial`, "
        "which `good` has not",
    "board_needs":
        _XT + "[[case]] good: on.esp32s3: a case that boots needs "
        "`expect-out`",
    "board_name_twice":
        _AT + "[[case]] good: the name it has on the esp32s3, `good`, is that "
        "of `good` of tests/cases/xtensa/clock.toml too",
    "board_name_copied":
        _AT + "[[case]] good: the name it has on the esp32s3-r8, `good_r8`, "
        "is that of `good_r8` of tests/cases/xtensa/clock.toml too",
    "smoke_like_later":
        _SMOKE + "[[smoke]] esp32s3: `like` names `esp32`, which must come "
        "before it",
    "smoke_without_unknown":
        _SMOKE + "[[smoke]] esp32s3-r8: `without` names `gone`, which "
        "`esp32s3` does not build",
    "smoke_builds_gate":
        _SMOKE + "[[smoke]] riscv32-flat: a profile of the gate builds every "
        "case",
    "mutant_none": "drivers/one/mutants.toml: the file holds no mutant",
    "isa_no_board":
        _XT + "[[case]] good: `isa-checks` takes `board` of a process",
}


def _load_fixture(at):
    """Read as much of the tree at `at` as the fixture has."""
    suites = [s for s in SUITES
              if os.path.isdir(os.path.join(at, CASES_DIR, s))]
    return load(at, suites, os.path.exists(os.path.join(at, SMOKE_FILE)))


def _sources():
    """The text of each file that refuses something, by its path."""
    out = {}
    for module in (__file__, casekinds.__file__):
        with open(module, encoding="utf-8") as f:
            out[os.path.abspath(module)] = f.read()
    return out


def _places(sources):
    """Each place of `sources` that refuses a file, as its first and last line:
    a `raise` of a `CaseError`, and a call of `fail` or `_want` but for the
    ones those two make."""
    out = []

    def walk(at, path):
        for node in ast.iter_child_nodes(at):
            if isinstance(node, ast.FunctionDef) and node.name in ("fail",
                                                                   "_want"):
                continue
            made = node.exc if isinstance(node, ast.Raise) else node
            what = getattr(made, "func", None)
            name = getattr(what, "attr", getattr(what, "id", None))
            if (name == "CaseError" if isinstance(node, ast.Raise)
                    else name in ("fail", "_want")):
                out.append((path, node.lineno, node.end_lineno))
            walk(node, path)
    for path, source in sources.items():
        walk(ast.parse(source), path)
    return out


def _place_of(error, places):
    """The one of `places` the refusal `error` was made at."""
    found, at = None, error.__traceback__
    while at is not None:
        path = os.path.abspath(at.tb_frame.f_code.co_filename)
        found = next(((p, a, b) for p, a, b in places
                      if p == path and a <= at.tb_lineno <= b), found)
        at = at.tb_next
    return found


def check_refusals(root, more=""):
    """Hold each refusal to its fixture, and each place that refuses to have
    one. Answers what was wrong, a line for each: a fixture that was read, a
    refusal that says something else, a fixture or a row with no other half,
    and a place of the reader no fixture ends at. `more` is source the reader
    is taken to have too."""
    out, seen = [], set()
    sources = _sources()
    here = os.path.abspath(__file__)
    places = _places({**sources, here: sources[here] + more})
    top = os.path.join(root, FIXTURES)
    found = sorted(os.listdir(top))

    def refused(name, says, read):
        try:
            read()
        except CaseError as e:
            seen.add(_place_of(e, places))
            if not str(e).startswith(says):
                out.append(f"{name}: refused with {str(e)!r}, not {says!r}")
        else:
            out.append(f"{name}: read, and not refused")
    for name in sorted({*found, *REFUSALS}):
        if name not in found or name not in REFUSALS:
            out.append(f"{name}: a fixture and a row of REFUSALS go together")
            continue
        refused(name, REFUSALS[name],
                lambda: _load_fixture(os.path.join(top, name)))
    # The one refusal that waits for the kernel's numbers.
    refused("a fact the kernel has not", "the kernel states no fact `gone`",
            lambda: casekinds.Fact("gone")({}))
    out += [f"{os.path.basename(path)}:{line}: no fixture of {FIXTURES} is "
            "refused here" for path, line, end in places
            if (path, line, end) not in seen]
    return out


def check_refusals_red(root):
    """Hold `check_refusals` to a reader with one refusal more than it has
    fixtures for. Answers what was wrong, a line for each."""
    more = "\n\ndef _made(row):\n    row.fail(\"made\")\n"
    with open(__file__, encoding="utf-8") as f:
        line = f.read().count("\n") + 4
    want = [f"{os.path.basename(__file__)}:{line}: no fixture of {FIXTURES} "
            "is refused here"]
    got = check_refusals(root, more)
    return [] if got == want else [
        f"a refusal with no fixture is held as {got}, not {want}"]


# What the document says of a key beside its kind: that its table must have it,
# the keys it needs beside it (`NEEDS`) and the ones it is in place of
# (`INSTEAD`).
_KEY = re.compile(r"- `([\w-]+)` -- ")
_REQUIRED = re.compile(r", required(?! (?:but|with|of)\b)")
_WORDS = r"((?:`[\w-]+`(?:, | and | or )?)+)"
_WITH = re.compile(r"\b(?:optional|required),? with " + _WORDS)
_INSTEAD = re.compile(r"in place of " + _WORDS)


def _words(pattern, said):
    """The keys `said` names after `pattern`, two joined by `or` as one."""
    found = pattern.search(said)
    return set() if found is None else {
        part.replace("`", "").strip().replace(" or ", "|")
        for part in re.split(", | and ", found.group(1)) if part}


def _doc_tables(root):
    """The tables of the "Case files" part of `docs/formats.md`: for each, what
    it says of each key, a list of `(key, text)`. A `###` heading that is a
    table's name in backticks starts the table, and an item that begins with a
    word in backticks and a dash is a key of it."""
    with open(os.path.join(root, "docs", "formats.md"),
              encoding="utf-8") as f:
        lines = f.read().split("\n")
    out, inside, at = {}, False, None
    for line in lines:
        if line.startswith("## "):
            inside, at = line == "## Case files", None
        elif inside and line.startswith("### "):
            at = out.setdefault(line[4:].replace("`", ""), [])
        elif inside and at is not None:
            key = _KEY.match(line)
            if key:
                at.append((key.group(1), line[key.end():]))
            elif line.startswith("  ") and at:
                at[-1] = (at[-1][0], f"{at[-1][1]} {line.strip()}")
    return out


def check_doc(root, tables=None, needs=None):
    """Hold the "Case files" part of `docs/formats.md` to `TABLES`, both ways:
    the keys of each, which of them their table must have and, of a case's,
    what each needs beside it and is in place of. Answers each difference, a
    line for each."""
    needs = NEEDS if needs is None else needs
    out, doc = [], _doc_tables(root)
    for name, keys in (TABLES if tables is None else tables).items():
        said = doc.pop(name, None)
        if said is None:
            out.append(f"{name}: docs/formats.md has no such table")
            continue
        have = [k for k, _text in said]
        out += [f"{name}: `{k}` is not in docs/formats.md"
                for k in keys if k not in have]
        out += [f"{name}: docs/formats.md has `{k}`, which is no key"
                for k in have if k not in keys]
        out += [f"{name}: docs/formats.md has `{k}` twice"
                for k in sorted({k for k in have if have.count(k) > 1})]
        for key, what in said if isinstance(keys, dict) else ():
            must = hasattr(keys.get(key), "must")
            if bool(_REQUIRED.search(what)) != must:
                out.append(f"{name}: docs/formats.md has `{key}` as "
                           + ("optional, and it is required" if must
                              else "required, and it is optional"))
            if not name.startswith("[[case]]"):
                continue
            for text_of, table_of in ((_WITH, needs), (_INSTEAD, INSTEAD)):
                has, want = _words(text_of, what), set(table_of.get(key, ()))
                if key == "mutant-kernel":
                    want = {"mutate"} if text_of is _INSTEAD else want
                if has != want:
                    out.append(
                        f"{name}: docs/formats.md has `{key}` "
                        + ("with" if text_of is _WITH else "in place of")
                        + f" {sorted(has)}, and the reader {sorted(want)}")
    out += [f"{name}: docs/formats.md has a table the reader has not"
            for name, have in doc.items() if have]
    return out


def check_lost(scratch):
    """Hold `lost` to a repository of its own in `scratch`: a case and a
    mutant taken out are named, one moved to another file is not, and with
    nothing changed nothing is. Answers what was wrong, a line for each."""
    def write(rel, body):
        path = os.path.join(scratch, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("format = 1\n" + body)

    def git(*args):
        subprocess.run(["git", "-C", scratch, "-c", "user.name=t", "-c",
                        "user.email=t@t", "-c", "commit.gpgsign=false",
                        *args], check=True, capture_output=True)

    def case(name):
        return f'\n[[case]]\nname = "{name}"\nexpect-out = []\n'

    def mutant(name):
        return (f'\n[[mutant]]\nname = "{name}"\nwhy = "w"\ntest = "t"\n'
                'file = "f"\nold = "a"\nnew = "b"\n')

    def said():
        return lost(scratch, load(scratch, ("gate",), smoke=False))
    os.makedirs(scratch, exist_ok=True)
    git("init", "-q", "-b", "main")
    write("tests/cases/gate/one.toml", case("kept") + case("moved")
          + case("gone"))
    write("tests/cases/gate/two.toml", case("other"))
    write("drivers/p/Saw.toml", "")
    write("drivers/p/mutants.toml", mutant("stays") + mutant("leaves"))
    git("add", "-A")
    git("commit", "-q", "-m", "a tree")
    out = [f"with nothing changed: {line}" for line in said()]
    write("tests/cases/gate/one.toml", case("kept"))
    write("tests/cases/gate/two.toml", case("other") + case("moved"))
    write("drivers/p/mutants.toml", mutant("stays"))
    want = ["main has the hosted mutant leaves (drivers/p/mutants.toml) and "
            "this tree has not",
            "main has the case gone (tests/cases/gate/one.toml) and this tree "
            "has not"]
    got = said()
    if sorted(got) != sorted(want):
        out.append(f"the names main has and the tree has not are {got}, not "
                   f"{want}")
    return out


def names_apart(cases, found):
    """Hold the names this reader has to `found`, the lines of another reader
    of the same files, each a file and a name with a tab between. Answers each
    difference, a line for each."""
    mine = {f"{rel}\t{name}" for rel, names in cases.files.items()
            for name in names}
    theirs = {line for line in found if not line.startswith(SMOKE_FILE)}
    return ([f"{line.replace(chr(9), ': ')} is read here alone"
             for line in sorted(mine - theirs)]
            + [f"{line.replace(chr(9), ': ')} is not read here"
               for line in sorted(theirs - mine)])


def check_doc_red(root):
    """Hold `check_doc` to a reader that has drifted: a key the document has
    and the reader has not, one the other way round, one that is required on
    one side alone, one whose needs differ, and a table each way. Answers what
    was wrong, a line for each."""
    drifted = {name: dict(keys) if isinstance(keys, dict) else keys
               for name, keys in TABLES.items() if name != "[[mutant]]"}
    del drifted["[[case]]"]["tick"]
    drifted["[[case]]"]["tock"] = text
    drifted["[case.net]"]["script"] = text
    drifted["[case.gone]"] = ("a",)
    want = {"[[case]]: `tock` is not in docs/formats.md",
            "[[case]]: docs/formats.md has `tick`, which is no key",
            "[case.net]: docs/formats.md has `script` as required, and it is "
            "optional",
            "[[case]]: docs/formats.md has `differ` with ['boots'], and the "
            "reader ['net']",
            "[case.gone]: docs/formats.md has no such table",
            "[[mutant]]: docs/formats.md has a table the reader has not"}
    got = set(check_doc(root, drifted, {**NEEDS, "differ": ("net",)}))
    return [] if got == want else [
        f"a drifted reader is held to the document as {sorted(got)}, not "
        f"{sorted(want)}"]
