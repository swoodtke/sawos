#!/usr/bin/env python3
"""The host side of the single-boot runner (`posix/runner`, `posixrun`).

A suite case boots one image whose first program, `posixrun`, runs every test
of a shard and prints a line for each step:

    @posixrun ready shard=NAME tests=N
    @posixrun START NAME
      (the test's output, each line indented by two blanks)
    @posixrun SUB NAME PASS|FAIL testcase     (a testcase the output named)
    @posixrun ERR LINE                        (a line of standard error, with
                                              `streams separate`)
    @posixrun CUT [err]                       (the output, or the standard
                                              error, was cut short)
    @posixrun RESULT NAME exit=N | signal=NAME | hung | error=WHAT
    @posixrun LEFT NAME                       (what it left is still there)
    @posixrun UNKNOWN WORD                    (a name it was typed and lacks)
    @posixrun END run=N

This module reads a console transcript into that structure, holds it to the
suite's `expected.toml` and to the shard's list, and answers each way the run
or the results disagree with them as a problem, by name, with the output lines
of the test it is about. It also checks that every test the expected file names
lies in exactly one shard of its suite.

The list of a shard (`/etc/posixrun.list` in its image) is one directive to a
line: `shard NAME`, `guard SECONDS`, `streams separate` (a test's standard error
is kept apart from its standard output), `test NAME PROGRAM [ARG...]`; blank lines
and lines starting with `#` are skipped.

The expected file is TOML, a `[[test]]` array of entries:

    name = "sed"              the test
    sub = "regex backref"     optional: one testcase the test reports
    outcome = "fail"          `fail` or `hung`; a test not named passes
    reason = "..."            a `fail`'s reason
    construction = "..."      what keeps a `hung` test from ending
    end = "exit=1"            how a `fail`'s test ends, `exit=N` or
                              `signal=NAME`; a `hung` test's outcome says it
    line = "..."              text that a line of the test's output holds, or
                              "" for a test that prints nothing

An entry is met only by a test that ends as it says and prints what it says,
so a test that fails for another reason is reported. A test the runner could
not run (`error=`) meets no entry; the suite's case names one that is to end
so (`errors`).

A test that reports testcases is judged by them: its own status may be a
failure only when it has a failing testcase and every failing testcase is
expected to fail.
"""

import collections
import os
import re
import tomllib

PREFIX = "@posixrun "
READY = "@posixrun ready"
OUTCOMES = ("fail", "hung")
# The ends a `fail` entry may state.
ENDS = re.compile(r"exit=[1-9]\d*|signal=\w+")
# One entry of an expected file: `why` is its reason or its construction, and
# `end` the RESULT it is met by.
Entry = collections.namedtuple("Entry", "outcome why end line")
# How many argv entries a test has, its program included: `ARGS_MAX` of
# posix/runner/main.c, which refuses a longer line by the same number.
ARGS_MAX = 16


class SuiteError(Exception):
    pass


# -- the shard's list and the expected file -----------------------------------

def read_list(path):
    """The shard's list: (shard, guard seconds, [(test, argv)])."""
    shard, guard, tests = None, None, []
    with open(path) as f:
        for n, line in enumerate(f, 1):
            words = line.split()
            if not words or words[0].startswith("#"):
                continue
            where = f"{path}:{n}"
            if words[0] == "shard" and len(words) == 2:
                shard = words[1]
            elif words[0] == "guard" and len(words) == 2 and words[1].isdigit():
                guard = int(words[1])
            elif words[0] == "streams" and words == ["streams", "separate"]:
                pass
            elif words[0] == "test" and len(words) >= 3:
                if any(words[1] == t for t, _ in tests):
                    raise SuiteError(f"{where}: test {words[1]!r} twice")
                if "/" in words[1] or words[1] in (".", "..", "*"):
                    raise SuiteError(f"{where}: {words[1]!r} is not a test "
                                     f"name: one path component, and not "
                                     f"`.`, `..` or `*`")
                if len(words) - 2 > ARGS_MAX:
                    raise SuiteError(f"{where}: test {words[1]!r} has "
                                     f"{len(words) - 2} argv entries, more "
                                     f"than the guest's {ARGS_MAX}")
                tests.append((words[1], words[2:]))
            else:
                raise SuiteError(f"{where}: not a directive: {line.strip()!r}")
    if shard is None:
        raise SuiteError(f"{path}: a list names its `shard`")
    if not guard:
        raise SuiteError(f"{path}: a list has a nonzero `guard`")
    return shard, guard, tests


def separate_streams(path):
    """Whether the shard's list says `streams separate`."""
    with open(path) as f:
        return any(line.split() == ["streams", "separate"] for line in f)


def read_expected(path):
    """The expected file: {(test, sub or None): Entry}."""
    with open(path, "rb") as f:
        doc = tomllib.load(f)
    if set(doc) - {"test"}:
        raise SuiteError(f"{path}: only `[[test]]` entries are known, not "
                         f"{sorted(set(doc) - {'test'})}")
    out = {}
    for entry in doc.get("test", []):
        name = entry.get("name")
        sub = entry.get("sub")
        outcome = entry.get("outcome")
        who = f"{path}: {name!r}" + (f" testcase {sub!r}" if sub else "")
        extra = set(entry) - {"name", "sub", "outcome", "reason",
                              "construction", "end", "line"}
        if not isinstance(name, str):
            raise SuiteError(f"{who}: an entry has a `name`")
        if extra:
            raise SuiteError(f"{who}: an entry has `sub`, `outcome`, "
                             f"`reason`, `construction`, `end` and `line` "
                             f"besides its `name`, not {sorted(extra)}")
        if outcome not in OUTCOMES:
            raise SuiteError(f"{who}: outcome {outcome!r} is not one of "
                             f"{OUTCOMES}; a test that passes has no entry")
        key = "reason" if outcome == "fail" else "construction"
        other = "construction" if outcome == "fail" else "reason"
        why = entry.get(key)
        if not isinstance(why, str) or not why.strip() or other in entry:
            raise SuiteError(f"{who}: a `{outcome}` entry says its `{key}` "
                             f"and nothing of `{other}`")
        if outcome == "hung" and sub:
            raise SuiteError(f"{who}: a testcase is never `hung`")
        end, line = entry.get("end"), entry.get("line")
        if outcome == "hung":
            if end is not None:
                raise SuiteError(f"{who}: a `hung` entry states no `end`: its "
                                 f"outcome is one")
            end = "hung"
        elif not isinstance(end, str) or not ENDS.fullmatch(end):
            raise SuiteError(f"{who}: a `fail` entry states its `end`, "
                             f"`exit=N` above 0 or `signal=NAME`, not {end!r}")
        if not isinstance(line, str) or "\n" in line or (
                line and not line.strip()):
            raise SuiteError(f"{who}: an entry states a `line` of the test's "
                             f"output, or \"\" for a test that prints "
                             f"nothing, not {line!r}")
        if (name, sub) in out:
            raise SuiteError(f"{who}: named twice")
        out[(name, sub)] = Entry(outcome, why, end, line)
    return out


# -- the shard check ----------------------------------------------------------

def check_shards(suites, expected_of=read_expected, list_of=read_list):
    """Every test an expected file names lies in exactly one shard of its
    suite. `suites` is [(expected path, [list path of each shard])]."""
    for expected_path, lists in suites:
        names = {t for t, _sub in expected_of(expected_path)}
        held = {}
        for path in lists:
            for test, _argv in list_of(path)[2]:
                held.setdefault(test, []).append(path)
        for test in sorted(names):
            where = held.get(test, [])
            if len(where) != 1:
                raise SuiteError(
                    f"{expected_path} names the test {test!r}, which lies in "
                    + (f"no shard (of {len(lists)})" if not where else
                       f"{len(where)} shards: {', '.join(where)}"))


# -- the transcript -----------------------------------------------------------

def parse(text):
    """The transcript as a dict: `ready` (shard, tests) or None, `tests` (in
    the order they started: name, out, subs, result), `end` (the run count or
    None), `unknown` and `problems` (what the lines themselves got wrong)."""
    run = {"ready": None, "tests": [], "end": None, "unknown": [],
           "problems": [], "open": None}
    problems = run["problems"]
    started = False
    for raw in text.replace("\r", "").split("\n"):
        if raw.startswith(PREFIX):
            started = started or raw.startswith(READY)
            if not started:
                continue
            _line(run, raw[len(PREFIX):])
        elif started and raw.startswith("  ") and run["open"] is not None:
            run["open"]["out"].append(raw[2:])
    if not started:
        problems.append("the guest never printed its ready line")
    if run["open"] is not None:
        problems.append(f"the boot ended during the test "
                        f"{run['open']['name']!r}")
    return run


def _line(run, line):
    problems = run["problems"]
    word, _, rest = line.partition(" ")
    cur = run["open"]
    if word == "ready":
        found = re.fullmatch(r"shard=(\S+) tests=(\d+)", rest)
        if found is None or run["ready"] is not None:
            problems.append(f"a ready line that is malformed or a second "
                            f"one: {line!r}")
        else:
            run["ready"] = (found.group(1), int(found.group(2)))
    elif word == "START":
        if cur is not None:
            problems.append(f"START {rest} while {cur['name']!r} had no "
                            f"RESULT")
        if any(t["name"] == rest for t in run["tests"]):
            problems.append(f"the test {rest!r} started twice")
        cur = {"name": rest, "out": [], "err": [], "subs": [],
               "result": None, "cut": False, "cut_err": False}
        run["tests"].append(cur)
        run["open"] = cur
    elif word == "SUB":
        found = re.fullmatch(r"(\S+) (PASS|FAIL) (.+)", rest)
        if found is None or cur is None or found.group(1) != cur["name"]:
            problems.append(f"a SUB line outside its test: {line!r}")
        else:
            cur["subs"].append((found.group(2), found.group(3)))
    elif word == "RESULT":
        found = re.fullmatch(
            r"(\S+) (exit=\d+|signal=\w+|hung|error=\S+)", rest)
        if found is None or cur is None or found.group(1) != cur["name"]:
            problems.append(f"a RESULT line outside its test: {line!r}")
        else:
            cur["result"] = found.group(2)
            run["open"] = None
    elif word == "ERR":
        if cur is None:
            problems.append("an ERR line outside a test")
        else:
            cur["err"].append(rest)
    elif word == "CUT":
        if cur is None or rest not in ("", "err"):
            problems.append(f"a CUT line outside a test or malformed: "
                            f"{line!r}")
        elif rest == "err":
            cur["cut_err"] = True
        else:
            cur["cut"] = True
    elif word == "LEFT":
        problems.append(f"{rest}: the guest could not remove all the test left "
                        f"in its directory, which the tests after it share "
                        f"the room of")
    elif word == "UNKNOWN":
        run["unknown"].append(rest)
    elif word == "END":
        found = re.fullmatch(r"run=(\d+)", rest)
        if found is None or run["end"] is not None:
            problems.append(f"an END line that is malformed or a second "
                            f"one: {line!r}")
        else:
            run["end"] = int(found.group(1))
    else:
        problems.append(f"a line the runner does not know: {line!r}")


def _status(result):
    if result == "exit=0":
        return "pass"
    return "hung" if result == "hung" else "fail"


def _shown(test):
    lines = test["out"] or ["(no output)"]
    return [f"      | {line}" for line in lines]


# -- the judgement ------------------------------------------------------------

def judge(suite, selected, text, timed_out, expected=None, listing=None):
    """The problems of one boot's transcript, as a list of strings (empty when
    it is as the suite says). `suite` holds the paths `list` and `expected`,
    and may hold `unknown`, the typed words that are no test, `cut`, the tests
    whose output is longer than the guest keeps, and `errors`, what the guest
    says of each test it is to be unable to run ({name: WHAT}); `selected` is
    the test names typed, in list order."""
    listing = listing if listing is not None else read_list(suite["list"])
    expected = expected if expected is not None else read_expected(
        suite["expected"])
    shard, _guard, tests = listing
    run = parse(text)
    problems = list(run["problems"])
    if run["ready"] is not None and run["ready"] != (shard, len(tests)):
        problems.append(f"the guest's ready line says shard {run['ready'][0]!r}"
                        f" with {run['ready'][1]} tests; the list in the tree "
                        f"says {shard!r} with {len(tests)}")
    typed_unknown = suite.get("unknown", [])
    for word in run["unknown"]:
        if word not in typed_unknown:
            problems.append(f"the guest has no test {word!r}")
    for word in typed_unknown:
        if word not in run["unknown"]:
            problems.append(f"no UNKNOWN line for {word!r}, which was typed "
                            f"and is no test")
    results = [t for t in run["tests"] if t["result"] is not None]
    if run["end"] is None:
        problems.append("no END line: " + (
            "the boot hit the harness's timeout" if timed_out
            else "the boot ended without it"))
    elif run["end"] != len(results):
        problems.append(f"END says {run['end']} tests ran, and the transcript "
                        f"holds {len(results)} RESULT lines")
    ran = [t["name"] for t in run["tests"]]
    if ran != selected[:len(ran)]:
        problems.append(f"the tests ran as {ran}, not in the list's order "
                        f"from {selected[:len(ran)]}")
    unfinished = [t["name"] for t in run["tests"] if t["result"] is None]
    missing = [n for n in selected if n not in ran]
    if unfinished or missing:
        problems.append("not run: " + ", ".join(
            [f"{n} (running when the boot ended)" for n in unfinished]
            + missing))
    errors = suite.get("errors", {})
    for test in results:
        if test["name"] in errors:
            want = f"error={errors[test['name']]}"
            if test["result"] != want:
                problems.append(
                    f"{test['name']}: the suite says the guest cannot run it "
                    f"({want}), and it ended {test['result']}\n"
                    + "\n".join(_shown(test)))
        else:
            problems += _judge_test(test, expected)
        cut = test["name"] in suite.get("cut", [])
        if cut != test["cut"]:
            problems.append(f"{test['name']}: " + (
                "no CUT line, for output longer than the guest keeps" if cut
                else "the output was cut short"))
    return problems


def _judge_test(test, expected):
    name = test["name"]
    actual = _status(test["result"])
    own = expected.get((name, None))
    want = own.outcome if own else "pass"
    subs = {sub: entry for (t, sub), entry in expected.items()
            if t == name and sub is not None}
    out = []
    seen = {}
    for verdict, sub in test["subs"]:
        if sub in seen:
            out.append(f"{name}: testcase {sub!r} reported twice")
        seen[sub] = verdict
    failing = [s for s, v in seen.items() if v == "FAIL"]
    # Only a test that ended by itself with a failing status is explained by
    # its failing testcases; a signal, a spawn error or a hang is not.
    ended_failing = re.fullmatch(r"exit=[1-9]\d*", test["result"]) is not None
    explained = (ended_failing and bool(failing)
                 and all(s in subs for s in failing))
    if own is None and explained:
        pass
    elif actual != want:
        out.append(_mismatch(name, want, own, actual, test, test["result"]))
    elif own is not None:
        out += _unmet(name, own, test)
    for sub, verdict in seen.items():
        got = "pass" if verdict == "PASS" else "fail"
        entry = subs.get(sub)
        exp = entry.outcome if entry else "pass"
        if got != exp:
            out.append(_mismatch(f"{name}: testcase {sub!r}", exp, entry, got,
                                 test, verdict))
        elif entry is not None:
            out += _unmet(f"{name}: testcase {sub!r}", entry, test)
    for sub in subs:
        if sub not in seen:
            out.append(f"{name}: testcase {sub!r} is expected to fail and "
                       f"was not reported at all (the test's result is "
                       f"{test['result']})\n" + "\n".join(_shown(test)))
    return out


def _unmet(who, entry, test):
    """What of `entry` the test, which has the entry's outcome, does not
    meet: its end, and the line of its output."""
    out = []
    if test["result"] != entry.end:
        out.append(f"{who}: its entry says it ends {entry.end}, and it ended "
                   f"{test['result']}")
    if entry.line and not any(entry.line in line for line in test["out"]):
        out.append(f"{who}: no line of its output holds {entry.line!r}, "
                   f"which its entry says")
    if not entry.line and test["out"]:
        out.append(f"{who}: its entry says it prints nothing, and it did")
    return [head + "\n" + "\n".join(_shown(test)) for head in out]


def _mismatch(who, want, entry, actual, test, detail):
    if want != "pass" and actual == "pass":
        head = (f"{who}: newly passes (expected {want}: {entry.why!r}); "
                f"its entry must go")
    else:
        head = f"{who}: expected {want}, got {actual} ({detail})"
    return head + "\n" + "\n".join(_shown(test))


# -- selecting tests ----------------------------------------------------------

def selection(suite, names):
    """The names typed for a run of the shard, in list order: the whole shard
    when `names` is None, else those of `names` the shard holds."""
    tests = [t for t, _ in read_list(suite["list"])[2]]
    if names is None:
        return tests
    return [t for t in tests if t in names]


def typed_line(names):
    """What is typed at the guest's console for `names` (None: all)."""
    return "*\n" if names is None else " ".join(names) + "\n"


# -- the checks the runner holds over fixtures ---------------------------------

_LIST = ("shard demo\nguard 5\ntest a /bin/t a\ntest b /bin/t b\n"
         "test c /bin/t c\ntest d /bin/t d\n")
_EXPECTED = """
[[test]]
name = "b"
outcome = "fail"
reason = "r"
end = "exit=1"
line = "broken"

[[test]]
name = "c"
sub = "second"
outcome = "fail"
reason = "r"
end = "exit=1"
line = "FAIL: second"

[[test]]
name = "d"
outcome = "hung"
construction = "blocks on a pipe nothing writes"
line = ""
"""
_GOOD = """\
SOS: some kernel line
@posixrun ready shard=demo tests=4
@posixrun START a
  fine
@posixrun RESULT a exit=0
@posixrun START b
  broken
@posixrun RESULT b exit=1
@posixrun START c
  PASS: first
  FAIL: second
@posixrun SUB c PASS first
@posixrun SUB c FAIL second
@posixrun RESULT c exit=1
@posixrun START d
@posixrun RESULT d hung
@posixrun END run=4
"""


def _fixtures():
    """(label, transcript, timed out, selected, the text or texts every
    problem list must hold, or None for none[, the suite's `unknown`, `cut`
    and `errors`]). The suite is `_LIST` with `_EXPECTED`."""
    names = ["a", "b", "c", "d"]

    def swap(old, new, text=_GOOD):
        assert text.count(old) == 1, old
        return text.replace(old, new)

    rows = [
        ("as expected", _GOOD, False, names, None),
        ("a crash mid-test: the boot ends inside d",
         _GOOD[:_GOOD.index("@posixrun RESULT d")], True, names,
         ("running when the boot ended", "the boot ended during the test 'd'",
          "no END line: the boot hit the harness's timeout")),
        ("a hung test that is not expected to hang",
         swap("@posixrun START a\n  fine\n@posixrun RESULT a exit=0",
              "@posixrun START a\n@posixrun RESULT a hung"), False, names,
         "a: expected pass, got hung"),
        ("an END count above the results", swap("END run=4", "END run=5"),
         False, names, "END says 5 tests ran"),
        ("an END count that disagrees",
         swap("END run=4", "END run=3"), False, names,
         "END says 3 tests ran"),
        ("no END line", swap("@posixrun END run=4\n", ""), False, names,
         "no END line"),
        ("a SUB line the file does not expect to fail",
         swap("  PASS: first\n", "  FAIL: first\n").replace(
             "SUB c PASS first", "SUB c FAIL first"), False, names,
         "testcase 'first'"),
        ("a testcase expected to fail that passes",
         swap("SUB c FAIL second", "SUB c PASS second"), False, names,
         ("c: testcase 'second': newly passes",
          "c: expected pass, got fail (exit=1)")),
        ("a crash after a testcase that is expected to fail",
         swap("@posixrun RESULT c exit=1", "@posixrun RESULT c signal=SIGSEGV"),
         False, names, "c: expected pass, got fail (signal=SIGSEGV)"),
        ("a test that newly passes",
         swap("@posixrun RESULT b exit=1", "@posixrun RESULT b exit=0"),
         False, names, "b: newly passes"),
        ("a signal ends a test that is expected to pass",
         swap("@posixrun RESULT a exit=0", "@posixrun RESULT a signal=SIGSEGV"),
         False, names, "a: expected pass, got fail (signal=SIGSEGV)"),
        ("a test the typed line did not name",
         swap("@posixrun START b\n  broken\n@posixrun RESULT b exit=1\n", ""
              ).replace("END run=4", "END run=3"), False, names, "not run: b"),
        ("tests out of the list's order",
         swap("@posixrun START a\n  fine\n@posixrun RESULT a exit=0\n"
              "@posixrun START b\n  broken\n@posixrun RESULT b exit=1\n",
              "@posixrun START b\n  broken\n@posixrun RESULT b exit=1\n"
              "@posixrun START a\n  fine\n@posixrun RESULT a exit=0\n"),
         False, names, "not in the list's order"),
        ("a ready line for another shard",
         swap("shard=demo tests=4", "shard=demo tests=5"), False, names,
         "ready line says shard"),
        ("a name the guest lacks",
         swap("@posixrun END", "@posixrun UNKNOWN zz\n@posixrun END"), False,
         names, "no test 'zz'"),
        ("a RESULT with no START",
         swap("@posixrun START d\n", ""), False, names,
         "a RESULT line outside its test"),
        ("a test started twice",
         swap("@posixrun START d\n", "@posixrun START a\n@posixrun START d\n"),
         False, names, "started twice"),
        ("no ready line", "SOS: nothing\n", True, names,
         "never printed its ready line"),
        ("a subset: only b", "@posixrun ready shard=demo tests=4\n"
         "@posixrun START b\n  broken\n@posixrun RESULT b exit=1\n"
         "@posixrun END run=1\n", False, ["b"], None),
        ("a second ready line",
         swap("@posixrun START a\n", "@posixrun ready shard=demo tests=4\n"
              "@posixrun START a\n"), False, names,
         "a second one"),
        ("a malformed ready line",
         swap("shard=demo tests=4", "shard=demo"), False, names,
         "malformed"),
        ("a ready line for another shard's name",
         swap("shard=demo tests=4", "shard=other tests=4"), False, names,
         "ready line says shard 'other'"),
        ("a test started while another had no RESULT",
         swap("@posixrun RESULT a exit=0\n", ""), False, names,
         "had no RESULT"),
        ("a SUB line before any test",
         swap("@posixrun START a\n",
              "@posixrun SUB a PASS x\n@posixrun START a\n"), False, names,
         "a SUB line outside its test"),
        ("a SUB line with no testcase",
         swap("@posixrun SUB c PASS first\n", "@posixrun SUB c PASS \n"),
         False, names, "a SUB line outside its test"),
        ("a failing testcase of a test whose own entry says it hangs",
         _GOOD, False, names, "c: expected hung, got fail (exit=1)",
         {"expected_more": '\n[[test]]\nname = "c"\noutcome = "hung"\n'
                           'construction = "x"\nline = "x"\n'}),
        ("a second END line", _GOOD + "@posixrun END run=4\n", False, names,
         "a second one"),
        ("a malformed END line", swap("END run=4", "END run=x"), False, names,
         "malformed"),
        ("a SUB line naming another test",
         swap("@posixrun SUB c PASS first", "@posixrun SUB a PASS first"),
         False, names, "a SUB line outside its test"),
        ("a RESULT line naming another test",
         swap("@posixrun RESULT b exit=1", "@posixrun RESULT a exit=1"),
         False, names, "a RESULT line outside its test"),
        ("a word the runner does not know",
         swap("@posixrun END", "@posixrun BOGUS x\n@posixrun END"), False,
         names, "does not know"),
        ("an expected failure that ends by a signal",
         swap("@posixrun RESULT b exit=1", "@posixrun RESULT b signal=SIGSEGV"),
         False, names,
         "b: its entry says it ends exit=1, and it ended signal=SIGSEGV"),
        ("an expected failure that ends with another status",
         swap("@posixrun RESULT b exit=1", "@posixrun RESULT b exit=2"),
         False, names, "b: its entry says it ends exit=1, and it ended exit=2"),
        ("an expected failure that says something else",
         swap("  broken\n", "  No space left on device\n"), False, names,
         "b: no line of its output holds 'broken'"),
        ("an expected failure that says nothing", swap("  broken\n", ""),
         False, names, "b: no line of its output holds 'broken'"),
        ("an expected failure the runner could not run",
         swap("@posixrun RESULT b exit=1", "@posixrun RESULT b error=spawn:12"),
         False, names,
         "b: its entry says it ends exit=1, and it ended error=spawn:12"),
        ("an expected hang that prints where its entry says nothing",
         swap("@posixrun RESULT d hung", "  stuck early\n"
              "@posixrun RESULT d hung"), False, names,
         "d: its entry says it prints nothing"),
        ("an expected hang that ends", swap("@posixrun RESULT d hung",
                                            "@posixrun RESULT d exit=1"),
         False, names, "d: expected hung, got fail (exit=1)"),
        ("an expected testcase in a test that ends otherwise",
         swap("@posixrun RESULT c exit=1", "@posixrun RESULT c exit=3"),
         False, names, "c: testcase 'second': its entry says it ends exit=1"),
        ("an expected testcase whose line is not there",
         swap("  FAIL: second\n", ""), False, names,
         "c: testcase 'second': no line of its output holds"),
        ("a test the suite says cannot be run",
         swap("@posixrun RESULT a exit=0", "@posixrun RESULT a error=spawn:2"),
         False, names, None, {"errors": {"a": "spawn:2"}}),
        ("a test the suite says cannot be run, for another reason",
         swap("@posixrun RESULT a exit=0", "@posixrun RESULT a error=mkdir"),
         False, names, "a: the suite says the guest cannot run it",
         {"errors": {"a": "spawn:2"}}),
        ("a test the suite says cannot be run, which ran", _GOOD, False, names,
         "a: the suite says the guest cannot run it",
         {"errors": {"a": "spawn:2"}}),
        ("a testcase reported twice",
         swap("@posixrun SUB c PASS first\n",
              "@posixrun SUB c PASS first\n@posixrun SUB c PASS first\n"),
         False, names, "testcase 'first' reported twice"),
        ("a testcase expected to fail and not reported",
         swap("@posixrun SUB c FAIL second\n", ""), False, names,
         "testcase 'second' is expected to fail and was not reported"),
        ("failing testcases, one expected and one not",
         swap("  PASS: first\n", "  FAIL: first\n").replace(
             "SUB c PASS first", "SUB c FAIL first"), False, names,
         ("c: expected pass, got fail (exit=1)", "testcase 'first'")),
        ("a spawn error",
         swap("@posixrun RESULT a exit=0", "@posixrun RESULT a error=spawn:2"),
         False, names, "a: expected pass, got fail (error=spawn:2)"),
        ("output cut short, as the suite says",
         swap("  broken\n", "  broken\n@posixrun CUT\n"), False, names,
         None, {"cut": ["b"]}),
        ("output cut short, which the suite does not say",
         swap("  broken\n", "  broken\n@posixrun CUT\n"), False, names,
         "b: the output was cut short"),
        ("output the suite says is cut, with no CUT line", _GOOD, False,
         names, "b: no CUT line", {"cut": ["b"]}),
        ("a CUT line outside a test",
         swap("@posixrun START a\n", "@posixrun CUT\n@posixrun START a\n"),
         False, names, "a CUT line outside a test"),
        ("a test whose files the guest could not remove",
         swap("@posixrun START b\n", "@posixrun LEFT a\n@posixrun START b\n"),
         False, names, "a: the guest could not remove all the test left"),
        ("a typed name that is no test, as the suite says",
         swap("@posixrun END", "@posixrun UNKNOWN zz\n@posixrun END"), False,
         names, None, {"unknown": ["zz"]}),
        ("a typed name that is no test, with no UNKNOWN line", _GOOD, False,
         names, "no UNKNOWN line for 'zz'", {"unknown": ["zz"]}),
    ]
    return rows


_ENTRY = '[[test]]\nname = "a"\n'
_FAIL = 'outcome = "fail"\nreason = "x"\n'
_BAD_EXPECTED = [
    ("a top-level key but `test`", '[other]\nx = 1\n', "only `[[test]]`"),
    ("an entry with a key it does not know",
     _ENTRY + 'outcome = "fail"\nreason = "x"\nextra = 1\n', "besides its"),
    ("an entry with no name",
     '[[test]]\noutcome = "fail"\nreason = "x"\n', "an entry has a `name`"),
    ("an outcome that passes", _ENTRY + 'outcome = "pass"\n',
     "is not one of"),
    ("an outcome that is another word",
     _ENTRY + 'outcome = "slow"\nreason = "x"\n', "is not one of"),
    ("no outcome", _ENTRY + 'reason = "x"\n', "is not one of"),
    ("a fail with no reason", _ENTRY + 'outcome = "fail"\n',
     "says its `reason`"),
    ("a fail with a blank reason",
     _ENTRY + 'outcome = "fail"\nreason = "  "\n', "says its `reason`"),
    ("a fail with a construction too",
     _ENTRY + 'outcome = "fail"\nreason = "x"\nconstruction = "y"\n',
     "says its `reason`"),
    ("a hang with no construction", _ENTRY + 'outcome = "hung"\n',
     "says its `construction`"),
    ("a hang with a reason instead",
     _ENTRY + 'outcome = "hung"\nreason = "slow"\n',
     "says its `construction`"),
    ("a hang with a reason too",
     _ENTRY + 'outcome = "hung"\nconstruction = "y"\nreason = "slow"\n',
     "says its `construction`"),
    ("a hung testcase",
     _ENTRY + 'sub = "s"\noutcome = "hung"\nconstruction = "y"\n',
     "never `hung`"),
    ("a fail with no end", _ENTRY + _FAIL + 'line = "x"\n', "states its `end`"),
    ("a fail that ends well", _ENTRY + _FAIL + 'end = "exit=0"\nline = "x"\n',
     "states its `end`"),
    ("a fail the runner could not run",
     _ENTRY + _FAIL + 'end = "error=spawn:2"\nline = "x"\n',
     "states its `end`"),
    ("a fail that hangs", _ENTRY + _FAIL + 'end = "hung"\nline = "x"\n',
     "states its `end`"),
    ("a fail with no line", _ENTRY + _FAIL + 'end = "exit=1"\n',
     "states a `line`"),
    ("a fail with a blank line",
     _ENTRY + _FAIL + 'end = "exit=1"\nline = "  "\n', "states a `line`"),
    ("a hang with an end",
     _ENTRY + 'outcome = "hung"\nconstruction = "y"\nend = "hung"\n'
     'line = "x"\n', "states no `end`"),
    ("a hang with no line",
     _ENTRY + 'outcome = "hung"\nconstruction = "y"\n', "states a `line`"),
    ("an entry named twice",
     (_ENTRY + _FAIL + 'end = "exit=1"\nline = "x"\n') * 2, "named twice"),
]
_LIST_HEAD = "shard s\nguard 5\n"
_BAD_LISTS = [
    ("a test named twice", _LIST_HEAD + "test a /bin/t\ntest a /bin/t\n",
     "twice"),
    ("no shard", "guard 5\ntest a /bin/t\n", "names its `shard`"),
    ("a guard of 0", "shard s\nguard 0\ntest a /bin/t\n",
     "nonzero `guard`"),
    ("no guard", "shard s\ntest a /bin/t\n", "nonzero `guard`"),
    ("a guard that is no number", "shard s\nguard soon\ntest a /bin/t\n",
     "not a directive"),
    ("a test with no program", _LIST_HEAD + "test a\n", "not a directive"),
    ("a directive nobody knows", _LIST_HEAD + "limit 3\n", "not a directive"),
    ("a shard with two names", "shard s t\nguard 5\ntest a /bin/t\n",
     "not a directive"),
    ("a guard with two numbers", "shard s\nguard 5 6\ntest a /bin/t\n",
     "not a directive"),
    ("a test with more argv entries than the guest holds",
     _LIST_HEAD + "test a " + " ".join(["/bin/t"] * (ARGS_MAX + 1)) + "\n",
     "more than the guest's"),
    ("a name with a slash", _LIST_HEAD + "test a/b /bin/t\n",
     "is not a test name"),
    ("a name that starts with a slash", _LIST_HEAD + "test /a /bin/t\n",
     "is not a test name"),
    ("the name .",_LIST_HEAD + "test . /bin/t\n", "is not a test name"),
    ("the name ..", _LIST_HEAD + "test .. /bin/t\n", "is not a test name"),
    ("the name *", _LIST_HEAD + "test * /bin/t\n", "is not a test name"),
]
_GOOD_LISTS = [
    ("a test with as many argv entries as the guest holds",
     _LIST_HEAD + "test a " + " ".join(["/bin/t"] * ARGS_MAX) + "\n"),
    ("a comment of many words",
     _LIST_HEAD + "# " + " ".join(["word"] * (ARGS_MAX + 9)) + "\ntest a /b\n"),
]


def _write_fixture_suite(scratch):
    os.makedirs(scratch, exist_ok=True)
    paths = {"list": os.path.join(scratch, "demo.list"),
             "expected": os.path.join(scratch, "expected.toml")}
    with open(paths["list"], "w") as f:
        f.write(_LIST)
    with open(paths["expected"], "w") as f:
        f.write(_EXPECTED)
    return paths


def check_judge(scratch, judger=judge):
    """Holds `judger` to every fixture transcript: the problems it answers
    hold the text the fixture names, and none where it names none. Raises
    SuiteError naming the fixture that is not judged so."""
    suite = _write_fixture_suite(scratch)
    for label, text, timed_out, selected, want, *extra in _fixtures():
        extra = dict(extra[0]) if extra else {}
        more = extra.pop("expected_more", None)
        this = dict(suite, **extra)
        if more is not None:
            this["expected"] = os.path.join(scratch, "expected_more.toml")
            with open(this["expected"], "w") as f:
                f.write(_EXPECTED + more)
        problems = judger(this, selected, text, timed_out)
        joined = "\n".join(problems)
        if want is None and problems:
            raise SuiteError(f"fixture {label!r}: a transcript as expected "
                             f"is refused: {joined}")
        for need in ([] if want is None else
                     [want] if isinstance(want, str) else want):
            if need not in joined:
                raise SuiteError(f"fixture {label!r}: the problems do not "
                                 f"hold {need!r}: {joined!r}")


def _lenient(suite, selected, text, timed_out):
    return []


def _no_end_count(suite, selected, text, timed_out):
    """A parser that takes the RESULT lines as the count."""
    results = len(re.findall(r"^@posixrun RESULT ", text, re.M))
    text = re.sub(r"^@posixrun END run=\d+$", f"@posixrun END run={results}",
                  text, flags=re.M)
    return judge(suite, selected, text, timed_out)


def _no_newly_passing(suite, selected, text, timed_out):
    """A comparison that reads a pass of a test with a `fail` entry as the
    failure the entry expects."""
    for (name, sub), entry in read_expected(suite["expected"]).items():
        if entry.outcome != "fail":
            continue
        if sub is None:
            text = text.replace(f"RESULT {name} exit=0",
                                f"RESULT {name} exit=1")
        else:
            text = text.replace(f"SUB {name} PASS {sub}",
                                f"SUB {name} FAIL {sub}")
    return judge(suite, selected, text, timed_out)


def _crash_forgiven(suite, selected, text, timed_out):
    """A parser that drops the test the boot ended inside, and the rest."""
    cut = text.rfind("@posixrun START")
    if "RESULT" not in text[cut:]:
        text = text[:cut] + "@posixrun END run=%d\n" % len(
            re.findall(r"^@posixrun RESULT ", text[:cut], re.M))
        selected = [n for n in selected if f"START {n}\n" in text]
    return judge(suite, selected, text, timed_out)


def _any_failure_explained(suite, selected, text, timed_out):
    """A judge that explains any failing status by the expected testcase."""
    text = re.sub(r"(RESULT \S+) (?:signal=\w+|error=\S+)", r"\1 exit=1",
                  text)
    return judge(suite, selected, text, timed_out)


def _any_end(suite, selected, text, timed_out):
    """A judge that takes any failing end of a test with a `fail` entry for
    the one the entry states."""
    for (name, _sub), entry in read_expected(suite["expected"]).items():
        if entry.outcome == "fail":
            text = re.sub(rf"(RESULT {name}) (?!exit=0)\S+",
                          rf"\1 {entry.end}", text)
    return judge(suite, selected, text, timed_out)


def _error_is_failure(suite, selected, text, timed_out):
    """A judge that takes a test the guest could not run for one that failed
    as its entry says."""
    for (name, _sub), entry in read_expected(suite["expected"]).items():
        if entry.outcome == "fail":
            text = re.sub(rf"(RESULT {name}) error=\S+", rf"\1 {entry.end}",
                          text)
    return judge(suite, selected, text, timed_out)


def _any_line(suite, selected, text, timed_out):
    """A judge that does not look for the entries' lines."""
    expected = {key: entry._replace(line="|")
                for key, entry in read_expected(suite["expected"]).items()}
    text = re.sub(r"^(@posixrun RESULT)", r"  |\n\1", text, flags=re.M)
    return judge(suite, selected, text, timed_out, expected=expected)


def _no_errors_rule(suite, selected, text, timed_out):
    """A judge that takes a test the suite says cannot be run however it
    ends."""
    for name, what in suite.get("errors", {}).items():
        text = re.sub(rf"(RESULT {name}) \S+", rf"\1 error={what}", text)
    return judge(suite, selected, text, timed_out)


def _no_cut_rule(suite, selected, text, timed_out):
    """A judge that does not look for the CUT lines."""
    text = text.replace("@posixrun CUT\n", "")
    return judge(dict(suite, cut=[]), selected, text, timed_out)


def _no_left_rule(suite, selected, text, timed_out):
    """A judge that does not look for the LEFT lines."""
    text = re.sub(r"^@posixrun LEFT .*\n", "", text, flags=re.M)
    return judge(suite, selected, text, timed_out)


def _no_unknown_rule(suite, selected, text, timed_out):
    """A judge that lets any UNKNOWN line pass and wants none."""
    text = re.sub(r"^@posixrun UNKNOWN .*\n", "", text, flags=re.M)
    return judge(dict(suite, unknown=[]), selected, text, timed_out)


def check_judge_red(scratch):
    """Each broken judge must be refused by `check_judge`."""
    for broken in (_lenient, _no_end_count, _no_newly_passing, _crash_forgiven,
                   _any_failure_explained, _any_end, _error_is_failure,
                   _any_line, _no_errors_rule, _no_cut_rule,
                   _no_left_rule, _no_unknown_rule):
        try:
            check_judge(scratch, broken)
        except SuiteError:
            continue
        raise SuiteError(f"the judge's fixtures passed {broken.__name__}, "
                         f"{broken.__doc__ or 'a judge that finds nothing'}")


def check_files(scratch, checker=check_shards):
    """The shard check over fixture trees: one that is whole passes; a test
    the expected file names that lies in no shard, or in two, is refused by
    name; a list or an expected file that is malformed is refused."""
    os.makedirs(scratch, exist_ok=True)

    def make(name, text):
        path = os.path.join(scratch, name)
        with open(path, "w") as f:
            f.write(text)
        return path

    expected = make("e.toml", _EXPECTED)
    whole = [make("s1.list", "shard s1\nguard 5\ntest b /bin/t b\n"
                  "test c /bin/t c\n"),
             make("s2.list", "shard s2\nguard 5\ntest d /bin/t d\n"
                  "test a /bin/t a\n")]
    checker([(expected, whole)])
    dropped = [whole[0], make("s3.list", "shard s3\nguard 5\n"
                              "test a /bin/t a\n")]
    twice = [whole[0], whole[1],
             make("s4.list", "shard s4\nguard 5\ntest d /bin/t d\n")]
    for what, lists, text in (
            ("a test in no shard", dropped, "'d', which lies in no shard"),
            ("a test in two shards", twice, "'d', which lies in 2 shards")):
        try:
            checker([(expected, lists)])
        except SuiteError as e:
            if text not in str(e):
                raise SuiteError(f"{what}: refused for another reason: {e}")
            continue
        raise SuiteError(f"{what}: the shard check passed it")
    for what, text, says in _BAD_EXPECTED:
        _refused(what, says, lambda: read_expected(make("bad.toml", text)))
    for what, text, says in _BAD_LISTS:
        _refused(what, says, lambda: read_list(make("bad.list", text)))
    for what, text in _GOOD_LISTS:
        try:
            read_list(make("good.list", text))
        except SuiteError as e:
            raise SuiteError(f"{what}: refused: {e}")


def _refused(what, says, read):
    """`read()` must raise a SuiteError that holds `says`."""
    try:
        read()
    except SuiteError as e:
        if says not in str(e):
            raise SuiteError(f"{what}: refused for another reason: {e}")
        return
    raise SuiteError(f"{what}: it was read")


def _lax_shards(suites, expected_of=read_expected, list_of=read_list):
    """A shard check that asks only that a test lies in a shard."""
    for expected_path, lists in suites:
        names = {t for t, _sub in expected_of(expected_path)}
        held = {t for path in lists for t, _ in list_of(path)[2]}
        for test in sorted(names - held):
            raise SuiteError(f"{expected_path} names the test {test!r}, "
                             f"which lies in no shard (of {len(lists)})")


def check_files_red(scratch):
    """`check_files` must refuse a shard check that lets a test lie in two."""
    try:
        check_files(scratch, _lax_shards)
    except SuiteError:
        return
    raise SuiteError("the shard fixtures passed a check that lets a test lie "
                     "in two shards")
