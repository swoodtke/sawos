"""The kinds of value a case file holds, and the keys of its tables.

A kind is a function of the reader (`casefiles.Row`, which a refusal goes
through), the key's name for a message and the value TOML gave; it answers
what the runner's row holds. `docs/formats.md` ("Case files") lists every key
of the tables at the end, and `casefiles.check_doc` holds the two together.
"""

import os
import re

# The Xtensa boards, by the profile that builds for each.
BOARDS = {"esp32s3": "xtensa-esp32s3", "esp32s3-r8": "xtensa-esp32s3-r8",
          "esp32": "xtensa-esp32"}
# The platforms that boot a part of their cases (`smoke.toml`).
SMOKES = ("riscv32-flat", *BOARDS)

# The profile names a value written by profile may use, and the word for
# every profile it does not name.
PROFILES = ("riscv32", "riscv32-flat", "arm64", *BOARDS.values())
OTHER = "other"


class CaseError(Exception):
    """A case file that breaks the format, by file and name."""


# =============================================================================
# The values that wait for the run
# =============================================================================


class Fact:
    """A number the kernel decides, as a case names it: `fact`, its place in
    what `_slab_facts` reads out of the kernel, times `times`, plus `add`, and
    held between `at_least` and `at_most`. Calling it with the facts answers
    the number."""

    def __init__(self, fact, times=1, add=0, at_least=None, at_most=None):
        self.fact, self.times, self.add = fact, times, add
        self.at_least, self.at_most = at_least, at_most

    def __call__(self, facts):
        n = lookup(facts, self.fact) * self.times + self.add
        if self.at_least is not None:
            n = max(n, self.at_least)
        return n if self.at_most is None else min(n, self.at_most)

    def __repr__(self):
        return (f"Fact({self.fact!r}, {self.times}, {self.add}, "
                f"{self.at_least}, {self.at_most})")


class FactText:
    """A text that holds a fact between braces: `_sos_hand0 -
    {slabs.waiters.unit}`."""

    def __init__(self, text, fact):
        self.text, self.fact = text, fact

    def __call__(self, facts):
        return self.text.replace("{" + self.fact + "}",
                                 str(lookup(facts, self.fact)))

    def __repr__(self):
        return f"FactText({self.text!r})"


class ByProfile:
    """A value that differs by profile. Calling it with the profile answers
    that one's, or `nothing`."""

    def __init__(self, values, nothing=None):
        self.values, self.nothing = values, nothing

    def __call__(self, arch):
        return self.values.get(arch["name"],
                               self.values.get(OTHER, self.nothing))

    def __repr__(self):
        return f"ByProfile({self.values!r})"


class TableByProfile:
    """A table that holds a `ByProfile` somewhere. Calling it with the profile
    answers the table with each one's value in its place."""

    def __init__(self, table):
        self.table = table

    def __call__(self, arch):
        def at(v):
            if isinstance(v, dict):
                return {k: at(x) for k, x in v.items()}
            return v(arch) if isinstance(v, ByProfile) else v
        return at(self.table)

    def __repr__(self):
        return f"TableByProfile({self.table!r})"


class Given:
    """Texts the runner makes for the profile: what `GIVEN` holds under
    `name`. Calling it with the profile answers them."""

    def __init__(self, name):
        self.name = name

    def __call__(self, arch):
        return GIVEN[self.name](arch)

    def __repr__(self):
        return f"Given({self.name!r})"


# What `{ given = NAME }` may name, which the runner fills. `board-areas` is
# the kernel's lines for the slab areas the board's default limits come to.
GIVEN = {"board-areas": None}

# The numbers that are a sum of the kernel's own: the grant rows an image's
# own leave, and the slots over its floor that bring the thread slab to the
# last thread ID and the pipe slab to the last exchange its chain can hold.
_SUMS = {
    "limits.rows_left":
        lambda f: f["limits"]["budget"] - f["limits"]["image_rows"],
    "limits.thread_room":
        lambda f: (f["limits"]["thread_slab"]
                   - f["slabs"]["threads"]["floor"]),
    "limits.pipe_room":
        lambda f: (f["limits"]["capacity"] // f["limits"]["inflight"]
                   - f["slabs"]["pipes"]["floor"]),
}


def lookup(facts, name):
    """The kernel's number `name`: a dotted place in `facts`, or a sum."""
    if name in _SUMS:
        return _SUMS[name](facts)
    at = facts
    for part in name.split("."):
        if not isinstance(at, dict) or part not in at:
            raise CaseError(f"the kernel states no fact `{name}`")
        at = at[part]
    return at


# =============================================================================
# The kinds
# =============================================================================


def spelling(keys, key):
    """What a refusal of `key` adds when `keys` has it written with `-`."""
    kebab = key.replace("_", "-")
    return f": it is `{kebab}`" if kebab != key and kebab in keys else ""


def py(key):
    """The row's word for a file's key."""
    return key.replace("-", "_")


def _want(row, key, ok, what):
    if not ok:
        row.fail(f"`{key}` must be {what}")


def flag(row, key, v):
    _want(row, key, isinstance(v, bool), "true or false")
    return v


def yes(row, key, v):
    """A key that is there or is not."""
    _want(row, key, v is True, "true, or left out")
    return v


def _whole(v):
    return isinstance(v, int) and not isinstance(v, bool)


def integer(row, key, v):
    _want(row, key, _whole(v), "an integer")
    return v


def count(row, key, v):
    _want(row, key, _whole(v) and v >= 0, "a count, an integer from 0 up")
    return v


def some(row, key, v):
    """A count of something the case has no meaning without."""
    _want(row, key, _whole(v) and v >= 1, "an integer from 1 up")
    return v


def text(row, key, v):
    """A text, which holds something: every console holds an empty one."""
    _want(row, key, isinstance(v, str) and v, "a string that is not empty")
    return v


def any_text(row, key, v):
    _want(row, key, isinstance(v, str), "a string")
    return v


def path(row, key, v):
    """A path from the tree's top, answered from the root directory."""
    text(row, key, v)
    _want(row, key, not v.startswith("/") and ".." not in v.split("/"),
          "a path from the tree's top, with no `..`")
    return os.path.join(row.root, *v.split("/"))


def spelled(*words):
    """One of the strings `words`."""
    def read(row, key, v):
        _want(row, key, v in words, "one of " + ", ".join(words))
        return v
    return read


def or_none(kind):
    """`kind`, or the string `"none"`, which is no value."""
    def read(row, key, v):
        return None if v == "none" else kind(row, key, v)
    return read


def either(*kinds):
    """The first of `kinds`, by the type each is for: `(type, kind)`."""
    def read(row, key, v):
        for made, kind in kinds:
            if isinstance(v, made) and not (made is int
                                            and isinstance(v, bool)):
                return kind(row, key, v)
        return kinds[-1][1](row, key, v)
    return read


def listed(kind):
    """An array of `kind`, where an element `{ list = NAME }` stands for the
    elements of the file's `[lists] NAME`."""
    def read(row, key, v):
        _want(row, key, isinstance(v, list), "an array")
        out = []
        for x in v:
            if isinstance(x, dict) and set(x) == {"list"}:
                out += read(row, key, row.shared(key, x["list"]))
            else:
                out.append(kind(row, key, x))
        return out
    return read


def filled(kind):
    """What `listed` reads, of one element at least: where the list says what
    is held, or on what, an empty one would hold nothing."""
    every = listed(kind)

    def read(row, key, v):
        out = every(row, key, v)
        _want(row, key, out, "an array of one element at least")
        return out
    return read


def tuple_of(*kinds):
    """An array of exactly these kinds, answered as a tuple."""
    def read(row, key, v):
        _want(row, key, isinstance(v, list) and len(v) == len(kinds),
              f"an array of {len(kinds)}")
        return tuple(k(row, key, x) for k, x in zip(kinds, v))
    return read


def must(kind):
    """`kind`, for a key its table must have."""
    def read(row, key, v):
        return kind(row, key, v)
    read.must = True
    return read


def table(keys, one_of=()):
    """A table of the keys `keys`, answered as a dict by the row's words. It
    has each one that is a `must`, and one, no more, of the keys `one_of`."""
    required = [k for k, kind in keys.items() if hasattr(kind, "must")]

    def read(row, key, v):
        _want(row, key, isinstance(v, dict), "a table")
        for k in v:
            if k not in keys:
                row.fail(f"`{key}` has no key `{k}`{spelling(keys, k)}")
        for k in required:
            if k not in v:
                row.fail(f"`{key}` needs `{k}`")
        if one_of and sum(k in v for k in one_of) != 1:
            row.fail(f"`{key}` needs one of "
                     + " and ".join(f"`{k}`" for k in one_of))
        return {py(k): keys[k](row, f"{key}.{k}", x) for k, x in v.items()}
    return read


def table_of(kind, names=None):
    """A table from any name (or one of `names`) to `kind`, by the names as
    they are."""
    def read(row, key, v):
        _want(row, key, isinstance(v, dict), "a table")
        for k in v:
            if names is not None and k not in names:
                row.fail(f"`{key}` has no key `{k}`")
        return {k: kind(row, f"{key}.{k}", x) for k, x in v.items()}
    return read


def numbered(kind):
    """A table whose keys are numbers, a register's address for one."""
    def read(row, key, v):
        _want(row, key, isinstance(v, dict), "a table")
        out = {}
        for k, x in v.items():
            if not re.fullmatch(r"0x[0-9a-fA-F_]+|[0-9]+", k):
                row.fail(f"`{key}` has `{k}` where a number belongs")
            out[int(k, 0)] = kind(row, f"{key}.{k}", x)
        return out
    return read


def as_written(row, key, v):
    """A table the image builder reads: it is passed on with its own keys, and
    the builder refuses one it does not know. A number in it may be a table by
    profile."""
    _want(row, key, isinstance(v, dict), "a table")
    found = []

    def at(x):
        if isinstance(x, dict):
            if x and set(x) <= {*PROFILES, OTHER}:
                found.append(x)
                return ByProfile(dict(x))
            return {k: at(y) for k, y in x.items()}
        return [at(y) for y in x] if isinstance(x, list) else x
    out = at(v)
    return TableByProfile(out) if found else out


def expected(row, key, v):
    """The texts a transcript is held to, in order. An element is a text, or
    a table that stands for several: `{ lines = TEXT }`, a text for each line
    of `TEXT` with its line break; `{ list = NAME }`; `{ given = NAME }`, the
    runner's own; or one array for each profile it names, and `other` for the
    rest."""
    _want(row, key, isinstance(v, list), "an array")
    out = []
    for x in v:
        if isinstance(x, str):
            out.append(text(row, key, x))
            continue
        names = set(x) if isinstance(x, dict) else set()
        if names == {"lines"}:
            lines = text(row, key, x["lines"])
            _want(row, key, lines.endswith("\n"),
                  "`lines` that end with a line break")
            out += [line + "\n" for line in lines[:-1].split("\n")]
        elif names == {"list"}:
            out += expected(row, key, row.shared(key, x["list"]))
        elif names == {"given"}:
            _want(row, key, x["given"] in tuple(GIVEN),
                  "texts, or `given` one of " + ", ".join(GIVEN))
            out.append(Given(x["given"]))
        elif names and names <= {*PROFILES, OTHER}:
            out.append(ByProfile({
                p: listed(text)(row, f"{key}.{p}", t)
                for p, t in x.items()}, []))
        else:
            row.fail(f"`{key}` holds {x!r}, which is neither a text nor a "
                     "table of `lines`, `list`, `given` or profiles")
    return out


FACT_KEYS = {"fact": must(text), "times": integer, "add": integer,
             "at-least": integer, "at-most": integer}

# A number, or a `Fact`.
number = either((dict, lambda row, key, v:
                 Fact(**table(FACT_KEYS)(row, key, v))),
                (int, count))


def place(row, key, v):
    """A number, or a symbol expression, which may hold one fact."""
    if not isinstance(v, str):
        return number(row, key, v)
    if "{" not in v:
        return v
    return FactText(v, v[v.index("{") + 1:v.index("}")])


# A boot region row's kinds, by the numbers the table holds.
REGION_KINDS = {"ram": 0, "device": 1, "pool": 2}


def region_kind(row, key, v):
    """A region's kind by name, or any number."""
    if isinstance(v, int):
        return count(row, key, v)
    _want(row, key, v in tuple(REGION_KINDS),
          "`ram`, `device`, `pool` or a number")
    return REGION_KINDS[v]


REGION_ROW_KEYS = {"base": place, "root-offset": integer,
                   "len": must(number),
                   "kind": region_kind, "times": some}


def region_rows(row, key, v):
    """A count of rows of no bytes, or the rows."""
    if isinstance(v, int):
        return count(row, key, v)
    out = []
    for x in listed(table(
            REGION_ROW_KEYS, ("base", "root-offset")))(row, key, v):
        times = x.pop("times", 1)
        out += [x] * times
    return out


SLAB_AREA_KEYS = {
    "kind": text, "kind-raw": count, "slots": number, "len": number,
    "extra": count, "storage": count, "pad": number, "skew": count,
    "place": spelled("bss", "data"), "at": place, "base": count,
    "reserve": number}

SLAB_BLOCK_KEYS = {
    "version": count, "table-magic": count, "table-flags": count,
    "row-count": count, "table-bytes": count, "rows": region_rows,
    "quotas": table_of(number), "root-blocks": number,
    "areas": listed(table(SLAB_AREA_KEYS, ("kind", "kind-raw"))),
    "count": count, "magic": count,
    "header-only": flag, "tail": count}

EDIT_KEYS = {"package": text, "module": spelled("hal", "sosabi", "sosstatspage"),
             "file": must(text), "old": text, "new": any_text, "whole": path}


def edits(row, key, v):
    """The edits of `[[case.mutate]]`, as the runner's tuples: `(file, old,
    new)` in the kernel's core, `(module, file, old, new)` in another module
    of the kernel, `("package", PACKAGE, file, old, new)` in a package."""
    _want(row, key, isinstance(v, list), "an array of tables")
    out = []
    for i, x in enumerate(v):
        at = f"{key}[{i}]"
        x = table(EDIT_KEYS)(row, at, x)
        if "package" in x and "module" in x:
            row.fail(f"`{at}` names a package and a module")
        if "whole" in x:
            # The file as it is becomes the file `whole` names.
            if "old" in x or "new" in x or "package" not in x:
                row.fail(f"`{at}`: `whole` takes a package and no `old` or "
                         "`new`")
            old = row.read(at, os.path.join(row.root, x["package"],
                                            x["file"]))
            new = row.read(at, x["whole"])
        else:
            if "old" not in x or "new" not in x:
                row.fail(f"`{at}` needs `old` and `new`")
            old, new = x["old"], x["new"]
        head = (("package", x["package"]) if "package" in x
                else (x["module"],) if "module" in x else ())
        out.append((*head, x["file"], old, new))
    return out


def one_or(several):
    """A text, or an array of them that `several` reads."""
    def read(row, key, v):
        return (text if isinstance(v, str) else several)(row, key, v)
    return read


def native_edits(row, key, v):
    """The edits of a HAL's own sources, C and assembly."""
    return [(x["file"], x["old"], x["new"]) for x in listed(table(
        NATIVE_EDIT_KEYS))(row, key, v)]


NATIVE_EDIT_KEYS = {"file": must(text), "old": must(text),
                    "new": must(any_text)}


def input_file(row, key, v):
    """A build input: a path, `"env"`, or a table of paths by profile."""
    if v == "env":
        return v
    if isinstance(v, dict):
        got = table_of(input_file, (*PROFILES, OTHER))(row, key, v)
        return {"default" if p == OTHER else p: x for p, x in got.items()}
    path(row, key, v)
    return v


def no_value(row, key, v):
    """A value of any kind, passed on."""
    return v


# =============================================================================
# The keys
# =============================================================================

# The keys of a `[[case]]` that say how the row is made and are not in it.
MAKING_KEYS = {"name": must(text), "like": text, "without": listed(text),
               "timeout-red": text}

DIALOGUE_KEYS = {"after": must(text), "type": must(text)}

_QMP = tuple_of(text, no_value)

CONSOLE_KEYS = {"text": must(text), "qmp": _QMP, "peer": text}

NET_KEYS = {
    "script": must(text), "device": text, "props": text, "legacy": yes,
    "stall-ms": count, "before-cont": listed(_QMP),
    "on-console": listed(table(CONSOLE_KEYS))}

SUITE_KEYS = {
    "list": must(path), "expected": must(path), "cut": listed(text),
    "errors": table_of(text), "only": listed(text), "unknown": listed(text),
    "programs": path}

SAME_AS_HOST_KEYS = {
    "package": must(path), "args": listed(text), "files": table_of(path),
    "dirs": listed(text), "prefix": must(text), "then": must(text),
    "after": text, "status": count, "stdin": text}

# The gate's keys, in the groups `docs/formats.md` lists them in.
CASE_KEYS = {
    # what is built
    "stats": text,
    "src": or_none(path),
    "root-pkg": path,
    "children": listed(path),
    "asm": text,
    "asm-set": table_of(count),
    "child-asm": text,
    "image-file": table_of(text, PROFILES),
    "arches": filled(spelled(*PROFILES)),
    "tier": spelled("isolated", "flat"),
    "tier-reason": text,
    "cpu": table_of(text, PROFILES),
    "inputs": table_of(input_file),
    "devices": listed(text),
    "limits": either((str, spelled("board")), (dict, as_written)),
    "root-plan": as_written,
    "input-env": table_of(any_text),
    "ambient-env": table_of(any_text),
    "sawc-cache": yes,
    "caches-on": yes,
    "needs-espressif": yes,
    # the boot region rows and the pool
    "tick": flag,
    "pool": flag,
    "pool-bytes": count,
    "pool-head": count,
    "pool-skew": count,
    "pool-short-top": count,
    "pool-blobs": listed(count),
    "page-blobs": listed(count),
    "pool-destinations": listed(count),
    "off-grain-destinations": yes,
    "heap-pools": listed(either((int, count),
                                (str, spelled("growth pool",
                                              "one growth")))),
    "device": flag,
    "spare-rows": count,
    "odd-regions": yes,
    "wrapping-region": yes,
    "empty-region": yes,
    "slab-block": table(SLAB_BLOCK_KEYS),
    "script-without-slab-gathering": yes,
    # what is broken in it
    "mutate": edits,
    "native-mutate": native_edits,
    "mutant-kernel": text,
    "red-by": listed(text),
    "transcript-mutant": text,
    # how it runs
    "timeout-s": some,
    "boots": some,
    "qemu-args": listed(text),
    "stdin": text,
    "stdin-at-once": yes,
    "dialogue": listed(table(DIALOGUE_KEYS)),
    "net": table(NET_KEYS),
    "net-bus": table_of(count, PROFILES),
    # what it must show
    "expect-out": expected,
    "expect-groups": listed(listed(text)),
    "expect-absent": one_or(listed(text)),
    "expect-regex": listed(text),
    "expect-tail": text,
    "expect-clean-exit": flag,
    "expect-status": count,
    "expect-peer": listed(text),
    "differ": text,
    "differ-peer": text,
    "strip-kernel-lines": yes,
    "overlapping-matches": yes,
    "stack-peak": yes,
    "expect-stack-peak": numbered(tuple_of(count, count)),
    "expect-over-margin": yes,
    "startup-frame": yes,
    "fault-pc-in": tuple_of(text, text, spelled("ra", "caller")),
    "suite": table(SUITE_KEYS),
    "same-as-host": table(SAME_AS_HOST_KEYS),
    # what its build must show
    "expect-build-error": one_or(filled(text)),
    "expect-error-absent": listed(text),
    "expect-builder-says": listed(text),
    "expect-leak": text,
    "secrets": listed(text),
    "wifi-module": text,
    "process-symbols-absent": listed(tuple_of(text, text)),
    # the split check
    "split-check": yes,
    "split-fixture": text,
    "split-floor": yes,
    "expect-text": filled(text),
}

# What a row holds when its case and what it is like say nothing.
DEFAULTS = {"src": "kernel/main.saw", "expect_clean_exit": True}

# The keys a case needs beside one it has, whichever case it takes them from.
# Without them the one would hold nothing, or the runner would stop on it.
NEEDS = {
    "without": ("like",),
    "timeout-red": ("red-by",),
    "tier": ("tier-reason",),
    "tier-reason": ("tier",),
    "stdin-at-once": ("stdin|dialogue",),
    "stdin-after": ("stdin",),
    "expect-peer": ("net",),
    "differ": ("boots",),
    "differ-peer": ("boots", "net"),
    "expect-error-absent": ("expect-build-error",),
    "wifi-module": ("secrets",),
    "expect-leak": ("secrets",),
    "split-fixture": ("split-check", "expect-text"),
    "split-floor": ("split-fixture",),
    "expect-gap": ("expect-root-region",),
    "pure-modules": ("read-only-probe",),
    "link": ("clock-mutant",),
    "isa-mutant": ("isa-checks",),
    "isa-checks": ("isa-mutant",),
    "radio-mutant": ("radio-link", "expect-check", "expect-text"),
    "expect-check": ("radio-mutant",),
    "radio-config": ("radio-link", "expect-text"),
    "radio-stage": ("radio-link", "expect-text"),
    "radio-env": ("radio-link",),
    "radio-efuse": ("radio-link",),
    "espressif": ("radio-link",),
}

# The keys that say one thing in two ways: a case has one of them.
INSTEAD = {
    "asm": ("root-pkg",),
    "child-asm": ("children",),
    "image-file": ("root-pkg", "children"),
    "heap-pools": ("pool",),
    "dialogue": ("stdin",),
}

# What a case may be in place of a boot whose transcript is held.
UNBOOTED = ("expect-build-error", "split-check", "radio-link", "iram-mutant",
            "clock-mutant", "clock-registers", "isa-mutant",
            "esptool-refusals")

_PAIR = tuple_of(count, count)

SPAN_KEYS = {"after": must(_PAIR), "before": must(_PAIR),
             "counter": must(count), "at-least": must(count),
             "step-at-most": must(count)}

NUMBER_KEYS = {"after": must(text), "past": text, "at-least": must(count),
               "at-most": must(count)}

FAULT_KEYS = {"step": must(count), "value": must(count), "command": count,
              "addr": count, "count": count}
_FAULT = table(FAULT_KEYS)

EXPECT_KEYS = {"divider": count, "sysclk": count, "cpu-per": count,
               "core-clk-sel": count, "jedec": count}

PSRAM_KEYS = {"fault": _FAULT, "time-which": count,
              "expect": table(EXPECT_KEYS), "expect-at": count,
              "record-at": count, "last-step": count}

FLASH_KEYS = {"misc": or_none(count), "jedec": count, "opcode": count,
              "address": count, "fault": _FAULT, "sweep": count,
              "record-at": count}

SWITCH_KEYS = {"mode": must(text), "part": flag, "misc": count,
               "faults": listed(_FAULT), "expect": table(EXPECT_KEYS),
               "expect-at": count, "record-at": count}

BOOT_EDIT_KEYS = {"at": count, "ram": listed(table_of(count))}
FLASH_EDIT_KEYS = {"bytes": count, "boot": table(BOOT_EDIT_KEYS)}
ESPTOOL_KEYS = {"what": must(text), "says": must(text),
                "flash": must(table(FLASH_EDIT_KEYS))}


class FlashEdit:
    """A change of a profile's `flash` table: calling it with the table makes
    it."""

    def __init__(self, changes):
        self.changes = changes

    def __call__(self, flash):
        changes = dict(self.changes)
        flash["boot"].update(changes.pop("boot", {}))
        flash.update(changes)

    def __repr__(self):
        return f"FlashEdit({self.changes!r})"


def esptool_refusals(row, key, v):
    """The changed profiles the image builder must refuse, each (what it is,
    its edit, what the refusal says)."""
    return [(x["what"], FlashEdit(x["flash"]), x["says"])
            for x in filled(table(ESPTOOL_KEYS))(
                row, key, v)]


ISA_KEYS = {"of": must(spelled("kernel", "process")),
            "board": spelled("esp32", "esp32s3"), "says": text}


def isa_checks(row, key, v):
    """The instruction-set checks a fixture is held to, each (what it checks,
    whether it is the ESP32's, what it must find)."""
    out = []
    for x in filled(table(ISA_KEYS))(row, key, v):
        if (x["of"] == "process") != ("board" in x):
            row.fail(f"`{key}` takes `board` of a process, and of nothing "
                     "else")
        out.append((x["of"], x["board"] == "esp32" if "board" in x else None,
                    x.get("says")))
    return out


_REGISTERS = numbered(count)
_STORES = listed(_PAIR)

# The keys the cases of the Xtensa boards add to those.
XTENSA_KEYS = {
    # the image's build keys and the machine
    "clock": text,
    "flash-key": text,
    "console": text,
    "console-stall": either((bool, yes), (str, spelled("diag"))),
    "prof": text,
    "hot": text,
    "icount": yes,
    "nic": text,
    "efuse": or_none(either((str, text), (dict, _REGISTERS))),
    "stdin-after": text,
    "quiet-halt": yes,
    "hangs": yes,
    "board-only": text,
    "board-image": yes,
    "root-link": text,
    "loader-fixture": yes,
    "pure-modules": table_of(path),
    # the PSRAM's and the flash's command layer
    "psram": table(PSRAM_KEYS),
    "psram-fault": yes,
    "flash": table(FLASH_KEYS),
    "flash-switch": table(SWITCH_KEYS),
    # what the trace must show
    "flash-commands": listed(text),
    "flash-rom-commands": listed(text),
    "device-writes": _REGISTERS,
    "device-stores": _REGISTERS,
    "device-untouched": listed(count),
    "kernel-writes": _REGISTERS,
    "expect-stores": _STORES,
    "expect-spi1-stores": _STORES,
    "expect-switch-stores": _STORES,
    "expect-uart-stores": _STORES,
    "expect-uart-drain": yes,
    "expect-counter-span": table(SPAN_KEYS),
    "expect-number": listed(table(NUMBER_KEYS)),
    # what the linked image must show
    "expect-root-region": flag,
    "expect-gap": yes,
    "read-only-probe": yes,
    "sampler-pc-in": tuple_of(text, text, text),
    "symbols-present": listed(text),
    "symbols-absent": listed(text),
    "symbol-size-at-most": listed(tuple_of(text, count)),
    "iram-hot": yes,
    # the runner's checks that boot nothing
    "iram-mutant": text,
    "clock-registers": or_none(tuple_of(text, text, any_text)),
    "clock-mutant": text,
    "link": tuple_of(count, count),
    "isa-mutant": text,
    "isa-checks": isa_checks,
    "esptool-refusals": esptool_refusals,
    "expect-finding": or_none(text),
    "radio-link": spelled("s3", "r8"),
    "radio-mutant": text,
    "radio-config": path,
    "radio-stage": path,
    "radio-env": table_of(any_text),
    "radio-efuse": yes,
    "espressif": text,
    "expect-check": text,
    "expect-text": text,
}


# The keys that say how an Xtensa case's rows are made: its boards, and what it
# has of its own on one of them.
XTENSA_MAKING_KEYS = {
    "boards": listed(spelled(*BOARDS)),
    "on": table_of(table({"without": listed(text), **CASE_KEYS,
                          **XTENSA_KEYS}), tuple(BOARDS)),
}

KERNEL_KEYS = {"name": must(text), "mutate": must(edits)}

# The keys of a package's `[[mutant]]`.
MUTANT_KEYS = {"name": must(text), "file": must(text), "old": must(text),
               "new": must(any_text), "test": must(text), "why": must(text)}

# The keys of `smoke.toml`'s tables.
GROUP_KEYS = {"why": must(text), "cases": must(listed(text))}
SMOKE_KEYS = {
    "platform": must(spelled(*SMOKES)), "like": spelled(*BOARDS),
    "without": listed(text),
    "builds": listed(table(GROUP_KEYS)),
    "boots": listed(table(GROUP_KEYS))}

# Every table of the format by the name its section of `docs/formats.md` has,
# which lists the table's keys (`casefiles.check_doc`).
TABLES = {
    "(top level)": ("format", "case", "kernel", "lists"),
    "[[case]]": {**MAKING_KEYS, **CASE_KEYS},
    "[[case]] of an Xtensa board": {**XTENSA_MAKING_KEYS, **XTENSA_KEYS},
    "[[case.mutate]]": EDIT_KEYS,
    "[[case.native-mutate]]": NATIVE_EDIT_KEYS,
    "[[kernel]]": KERNEL_KEYS,
    "[[case.dialogue]]": DIALOGUE_KEYS,
    "[case.net]": NET_KEYS,
    "[[case.net.on-console]]": CONSOLE_KEYS,
    "[case.suite]": SUITE_KEYS,
    "[case.same-as-host]": SAME_AS_HOST_KEYS,
    "[case.slab-block]": SLAB_BLOCK_KEYS,
    "[[case.slab-block.rows]]": REGION_ROW_KEYS,
    "[[case.slab-block.areas]]": SLAB_AREA_KEYS,
    "{ fact }": FACT_KEYS,
    "[case.expect-counter-span]": SPAN_KEYS,
    "[[case.expect-number]]": NUMBER_KEYS,
    "[case.psram]": PSRAM_KEYS,
    "[case.flash]": FLASH_KEYS,
    "[case.flash-switch]": SWITCH_KEYS,
    "{ fault }": FAULT_KEYS,
    "{ expect }": EXPECT_KEYS,
    "[[case.isa-checks]]": ISA_KEYS,
    "[[case.esptool-refusals]]": ESPTOOL_KEYS,
    "[case.esptool-refusals.flash]": FLASH_EDIT_KEYS,
    "[case.esptool-refusals.flash.boot]": BOOT_EDIT_KEYS,
    "[[mutant]]": MUTANT_KEYS,
    "[[smoke]]": SMOKE_KEYS,
    "[[smoke.builds]] and [[smoke.boots]]": GROUP_KEYS,
}
