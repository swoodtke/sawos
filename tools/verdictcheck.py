"""Holds the verdicts the gate keeps (`verdicts.py`) to their rules, with no
emulator: a store in a directory of its own, a clock given by hand, and the
runner's own key over files made here.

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
import stat
import subprocess
import sys
import types

import verdicts

PARTS = {"files": "f", "row": "r", "profile": "p", "code": "c", "tools": "t",
         "run": "e"}
DAY = 24 * 3600
START = 1_700_000_000


class CheckError(Exception):
    pass


def _answer(value):
    """`value`, or raised when it is an exception."""
    if isinstance(value, Exception):
        raise value
    return value


def _need(rule, ok, more=""):
    if not ok:
        raise CheckError(f"the verdicts: {rule}" + (f": {more}" if more
                                                    else ""))


class _Runs:
    """Runs of one suite over a store of their own, a day's part apart."""

    def __init__(self, base):
        self.base, self.now, self.n = base, START, 0

    def run(self, cases, mode="gate", fails=(), end=True, complete=True,
            parts=PARTS, of_all=True, after=3600):
        """One run of the cases named. Returns (the store as the run had it,
        the names it booted)."""
        self.now += after
        self.n += 1
        store = verdicts.Store(self.base, "suite", mode, f"run {self.n}",
                               of_all=of_all, now=self.now)
        booted = []
        for name in cases:
            if store.kept("board", name, parts) is None:
                booted.append(name)
                store.ran("board", name, parts, name not in fails)
        if end:
            store.finish(complete)
        return store, booted

    def files(self, kind):
        return sorted(os.path.join(where, n) for where, _dirs, names in
                      os.walk(os.path.join(self.base, kind)) for n in names)


def _off_turn(count, profile="board"):
    """Names of cases whose turn comes in none of a check's few runs."""
    names, n = [], 0
    while len(names) < count:
        name = f"case_{n}"
        n += 1
        if int(verdicts.digest([profile, name])[:8], 16) % verdicts.TURNS \
                > 30:
            names.append(name)
    return names


def _check_store(scratch):
    a, b = names = _off_turn(2)

    def fresh(name):
        base = os.path.join(scratch, name)
        shutil.rmtree(base, ignore_errors=True)
        return _Runs(base)

    runs = fresh("killed")
    runs.run(names, end=False)
    _need("a run that is killed publishes nothing",
          not os.path.exists(runs.base))

    runs = fresh("kept")
    store, booted = runs.run(names)
    _need("a store no whole run filled boots every case",
          store.mode == "whole" and booted == names, booted)
    store, booted = runs.run(names)
    _need("a case that passed is not booted again",
          booted == [] and store.counts["kept"] == 2, booted)
    found = store.kept("board", a, PARTS)
    _need("a kept case says the run it passed in",
          found["run"] == "run 1" and found["date"]
          == store._date(START + 3600), found)

    for part in PARTS:
        other = {**PARTS, part: "other"}
        store, booted = runs.run([a], parts=other, end=False)
        _need(f"a change of `{part}` boots the case", booted == [a])
        _need("the summary names the part that is new",
              store.counts["new"] == {part: 1}, store.counts["new"])
    probe = verdicts.Store(runs.base, "suite", "gate", "x", now=runs.now)
    _need("a verdict is one case's", probe.kept("board", "z", PARTS) is None)
    _need("a verdict is one profile's", probe.kept("other", a, PARTS) is None)

    runs = fresh("failed")
    runs.run(names, fails=[a])
    _need("a failure is not kept", runs.run(names)[1] == [a])

    # A case that fails with what it had passed with.
    runs = fresh("unsteady")
    runs.run([a])
    store = verdicts.Store(runs.base, "suite", "whole", "later", now=runs.now)
    said = store.ran("board", a, PARTS, False)
    _need("a failure where the case had passed says so",
          "run 1" in said and store.unsteady == [f"{a} on board"], said)
    _need("a failure takes the verdict back", not runs.files("verdicts"))
    times = 0
    while runs.run([a], after=60)[1]:
        times += 1
        _need("an unsteady case that passes is kept in the end",
              times <= verdicts.STEADY)
    _need("an unsteady case is booted until it has passed its runs",
          times == verdicts.STEADY, times)
    runs = fresh("unsteady-whole")
    runs.run([a])
    runs.run([a], mode="whole", fails=[a])
    runs.run([a], mode="whole", fails=[a])
    _need("a failure begins an unsteady case's count again",
          json.load(open(runs.files("unsteady")[0]))["passes"] == 0)

    # The run that boots everything.
    runs = fresh("whole")
    runs.run(names)
    _need("a night run boots every case",
          runs.run(names, mode="whole")[1] == names)
    store, booted = runs.run(names, after=verdicts.WHOLE_S - 60)
    _need("a whole run lasts its two days", booted == [])
    store, booted = runs.run(names, after=61)
    _need("a gate with no whole run in two days is one",
          booted == names and "the last run" in store.why)
    _need("a gate that booted every case counts as a whole run",
          runs.run(names)[1] == [])
    runs.now -= 10 * DAY
    _need("a whole run in the time to come is none",
          runs.run(names)[1] == names)
    runs = fresh("part")
    runs.run(names, mode="whole", complete=False)
    _need("a run cut short is not a whole one", runs.run(names)[1] == names)

    # The turn: every kept case is booted once in as many runs.
    runs = fresh("turn")
    many = [f"case_{n}" for n in range(80)]
    runs.run(many)
    seen = {}
    for _n in range(verdicts.TURNS):
        for name in runs.run(many, after=60)[1]:
            seen[name] = seen.get(name, 0) + 1
    _need("each kept case has its turn, and one",
          seen == {n: 1 for n in many}, len(seen))

    runs = fresh("off")
    runs.run(names)
    before = runs.files("")
    _need("`off` reads nothing", runs.run(names, mode="off")[1] == names)
    _need("`off` writes nothing", runs.files("") == before)

    _check_damage(fresh, a)

    runs = fresh("unused")
    runs.run(names)
    old = START - 2 * verdicts.UNUSED_S
    for path in runs.files("verdicts"):
        os.utime(path, (old, old))
    runs.run([], mode="whole")
    _need("a verdict nothing asks for is dropped",
          not runs.files("verdicts"))


def _check_damage(fresh, name):
    """A verdict that is not what was written is named, removed and not
    trusted."""
    def cut(path, text):
        with open(path, "w") as f:
            f.write(text[:len(text) // 2])

    def empty(path, _text):
        open(path, "w").close()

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
            ("empty", empty, "cannot be read"),
            ("no table", lambda p, _t: open(p, "w").write("[]"),
             "holds no table"),
            ("changed", changed(lambda b: b.update(run="another")),
             "its sum differs"),
            ("of another version",
             changed(lambda b: b.update(format=verdicts.FORMAT + 1), True),
             "is of format"),
            ("another key's", changed(lambda b: b.update(key="0"), True),
             "is of key"),
            ("another case's", changed(lambda b: b.update(case="z"), True),
             "is of case"),
            ("of other parts",
             changed(lambda b: b.update(parts={**PARTS, "tools": "o"}), True),
             "is of parts")):
        runs = fresh("damage")
        runs.run([name])
        path, = runs.files("verdicts")
        with open(path) as f:
            text = f.read()
        damage(path, text)
        store, booted = runs.run([name], end=False)
        _need(f"a verdict that is {what} is not trusted", booted == [name])
        _need(f"a verdict that is {what} is named",
              any(path in t and says in t for t in store.troubles),
              store.troubles)
        _need(f"a verdict that is {what} is removed", not os.path.exists(path))
    runs = fresh("damage")
    runs.run([name])
    for kind in ("whole", "turn"):
        path, = runs.files(kind)
        empty(path, "")
    store, booted = runs.run([name], end=False)
    _need("a whole run's record that is damaged is none",
          booted == [name] and len(store.troubles) == 2, store.troubles)
    runs = fresh("damage")
    runs.run([name])
    path, = runs.files("verdicts")
    with open(path) as f:
        text = f.read()
    with open(f"{path}.0.new", "w") as f:
        f.write(text[:20])
    _need("a write that was cut off does not touch the verdict",
          runs.run([name], end=False)[1] == [])


# ---------------------------------------------------------------------------
# The runner's key
# ---------------------------------------------------------------------------

def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


@contextlib.contextmanager
def _with(owner, **values):
    saved = {k: getattr(owner, k) for k in values}
    for k, v in values.items():
        setattr(owner, k, v)
    try:
        yield
    finally:
        for k, v in saved.items():
            setattr(owner, k, v)


def _check_key(runner, scratch):
    """Each thing a verdict rests on changes the part of the key it is in, and
    that alone."""
    at = os.path.join(scratch, "key")
    shutil.rmtree(at, ignore_errors=True)
    qemu = _write(os.path.join(at, "bin", "qemu-stand-in"), "#!/bin/sh\n"
                  f"echo '{at}/share/one'; echo '{at}/share/two'\n")
    os.chmod(qemu, os.stat(qemu).st_mode | stat.S_IXUSR)
    rom = _write(os.path.join(at, "share", "one", "deep", "rom.bin"), "rom")
    _write(os.path.join(at, "share", "two", "x"), "x")
    image = _write(os.path.join(at, "image"), "image")
    peer = _write(os.path.join(at, "peer"), "peer")
    listed = _write(os.path.join(at, "list"), "list")
    expected = _write(os.path.join(at, "expected"), "expected")
    code = [_write(os.path.join(at, "code", n), n) for n in ("a.py", "b.py")]
    judge = _write(os.path.join(at, "code", "suite.py"), "suite")
    programs_judge = _write(os.path.join(at, "code", "programs.py"), "programs")
    programs = _write(os.path.join(at, "programs"), "programs")
    program = _write(os.path.join(at, "toolchain", "one.saw"), "// prints: 1")
    library = _write(os.path.join(at, "lib"), "library")
    arch = runner.ARCHES[0]
    base = {"name": "it", "expect_out": ["{banner}", "x"], "red_by": ["y"],
            "expect_clean_exit": True}

    class Judge:
        __file__ = judge

    class ProgramsJudge:
        __file__ = programs_judge

    def parts(case=None, profile=arch, stall=0, words=("os",), red=(),
              pc=(0, 1), host=(0, ["a"])):
        with _with(verdicts, libraries=lambda _p: [library],
                   host_words=lambda: list(words)), \
                _with(runner, _fault_pc_range=lambda _c, _a: pc,
                      _host_output=lambda _c: _answer(host),
                      _tree_cases=lambda: types.SimpleNamespace(
                          timeouts=dict.fromkeys(red, "why"))):
            tools = verdicts.Tools([(os.path.basename(qemu), qemu,
                                     verdicts.emulator_files(qemu)),
                                    ("the runner", code[0],
                                     [*code, judge, programs_judge])])
            with _with(runner, VERDICT_CODE=code, posixsuite=Judge,
                       sawtests=ProgramsJudge, _TOOLS=tools,
                       tc=lambda: types.SimpleNamespace(
                           root=os.path.join(at, "toolchain")),
                       NET_STALL_ENV_MS=stall):
                return runner._verdict_parts({**base, **(case or {})}, profile,
                                             qemu, {"image": image,
                                                    "peer": peer})

    was = parts()
    suite = {"suite": {"list": listed, "expected": expected}}
    was_suite = parts(suite)

    def moves(what, part, now, before=was):
        diff = sorted(p for p in before if before[p] != now[p])
        _need(f"{what} changes `{part}` of the key and no more",
              diff == [part], diff)

    def edited(path, make):
        with open(path) as f:
            text = f.read()
        _write(path, text + "#")
        try:
            return make()
        finally:
            _write(path, text)

    _need("one case has one key", parts() == was)
    for path, what, part in (
            (image, "the image", "files"), (peer, "the network peer", "files"),
            (code[0], "the runner", "code"),
            (code[1], "a file the runner is made of", "code"),
            (qemu, "the emulator", "tools"),
            (library, "a library of the emulator", "tools"),
            (rom, "a firmware file", "tools")):
        moves(what, part, edited(path, parts))
    for path, what, part in ((listed, "a suite's list", "row"),
                             (expected, "a suite's expected file", "row"),
                             (judge, "the suites' judge", "code"),
                             (programs_judge, "the programs' judge", "code")):
        moves(what, part, edited(path, lambda: parts(suite)), was_suite)
    # A suite of the toolchain's own programs is judged by their headers.
    run = {"suite": {**suite["suite"], "programs": programs},
           "_sawlang_paths": ["one.saw"]}
    was_run = parts(run)
    for path, what in ((programs, "the list of the toolchain's programs"),
                       (program, "a program the toolchain's tree holds")):
        moves(what, "row", edited(path, lambda: parts(run)), was_run)
    _need("the suites' judge is no part of another case's key",
          edited(judge, parts) == was)
    for name in ("new.rom", os.path.join("..", "..", "etc", "qemu.conf"),
                 os.path.join("..", "..", "etc", "qemu", "qemu.conf")):
        path = os.path.normpath(os.path.join(at, "share", "one", name))
        _write(path, "new")
        now = parts()
        os.remove(path)
        moves(f"a new {os.path.basename(path)}", "tools", now)
    moves("another build of the system", "tools", parts(words=["new"]))
    moves("the peer's stall", "run", parts(stall=5))
    # What the case reader keeps out of the row, and the boot or the judge
    # reads from elsewhere, is in `row` beside what the build gives.
    moves("a case's name on the list of those red by their timeout", "row",
          parts(red=("it",)))
    same = {"same_as_host": {"package": "p", "prefix": "x", "then": "y"}}
    moves("the output of the host's program", "row",
          parts(same, host=(0, ["b"])), parts(same))
    moves("the host's program's status", "row",
          parts(same, host=(1, ["a"])), parts(same))
    # A host's program that fails is the judge's to tell, and no case without
    # a key: some cases are there to see it told.
    failed = runner.ToolError("the host's program printed nothing")
    moves("the failure of the host's program", "row",
          parts(same, host=failed), parts(same))
    moves("another failure of the host's program", "row",
          parts(same, host=runner.ToolError("it ended with status 1")),
          parts(same, host=failed))
    moves("the line the host's program follows in the guest's", "row",
          parts({"same_as_host": {**same["same_as_host"], "after": "z"}}),
          parts(same))
    _need("the host's output is no part of the key of a case that has no host",
          parts(host=(0, ["b"])) == was)
    called = {"fault_pc_in": ("p", "f", "x")}
    moves("the range of the function a case calls from", "row",
          parts(called, pc=(2, 3)), parts(called))
    for case in ({"expect_out": ["{banner}", "z"]}, {"red_by": []},
                 {"timeout_s": 90}, {"boots": 2}, {"qemu_args": ["-x"]},
                 {"stdin": "a"}, {"expect_status": 1},
                 {"mutate": [("kcore", "a.saw", "b", "c")]}):
        moves(f"the row's {next(iter(case))}", "row", parts(case))
    for key, value in (("qemu_args", [*arch["qemu_args"], "-x"]),
                       ("root_entry", arch["root_entry"] + 4)):
        moves(f"the profile's {key}", "profile",
              parts(profile={**arch, key: value}))
    moves("Python", "code", _under_python(parts))
    _need("a key does not hold where the tree is",
          verdicts.plain(os.path.join(runner.REPO_ROOT, "a"), arch,
                         runner.REPO_ROOT)
          == verdicts.plain("/other/place/a", arch, "/other/place"))
    try:
        parts({"expect_out": [object()]})
    except verdicts.VerdictError:
        pass
    else:
        raise CheckError("the verdicts: a row with a value nobody knows is "
                         "refused")


def _under_python(make):
    with _with(sys, version="another"):
        return make()


def _check_run(runner, scratch):
    """The runner's own use of the store: what a run says at its end is what
    the next one boots by."""
    at = os.path.join(scratch, "run")
    shutil.rmtree(at, ignore_errors=True)
    qemu = _write(os.path.join(at, "qemu"), "emulator")
    image = _write(os.path.join(at, "image"), "image")
    peer = _write(os.path.join(at, "peer"), "peer")
    arch, base = runner.ARCHES[0], os.path.join(at, "store")
    case = {"name": _off_turn(1, runner._profile_name(arch))[0],
            "expect_out": ["x"], "expect_clean_exit": True}
    said = io.StringIO()

    def run(mode="gate", ok=True, groups=("g",), during=lambda: None,
            refusal=None, narrowed=False, case=case):
        """One run of the case; returns whether it was booted and whether the
        run's tools held."""
        tools = verdicts.Tools([("qemu", qemu, [qemu]),
                                ("the runner", qemu,
                                 runner._verdict_code(True))])
        store = verdicts.Store(base, "suite", mode, "a run")
        rec = {}
        with _with(runner, _VERDICTS=store, _TOOLS=tools, _ENDED={"g"}):
            runner._TIMING_LOCAL.rec = rec
            try:
                before = runner._passed_before(case, arch, qemu, image, peer)
                runner._note_verdict(rec, case, ok, refusal)
            finally:
                runner._TIMING_LOCAL.rec = None
            during()
            with contextlib.redirect_stdout(said):
                held = runner._end_verdicts(groups, narrowed)
        return before is None, held

    _need("a run whose case failed keeps nothing",
          run(ok=False) == (True, True) and run()[0])
    _need("a run whose case passed is what the next one goes by",
          run() == (False, True))
    shutil.rmtree(base)
    _need("a run whose tool changed fails",
          run(during=lambda: _write(qemu, "another")) == (True, False)
          and f"qemu ({qemu})" in said.getvalue(), said.getvalue())
    _need("a run whose tool changed keeps nothing", run()[0])
    shutil.rmtree(base)
    run(groups=("g", "h"))
    _need("a run with a group that did not end is not a whole one", run()[0])
    shutil.rmtree(base)
    run(refusal="it ran out its timeout")
    _need("a pass the timeout's refusal turned is not kept", run()[0])
    shutil.rmtree(base)
    run(narrowed=True, mode="whole")
    _need("a run that names cases is not a whole one",
          verdicts.Store(base, "suite", "gate", "x").mode == "whole")
    shutil.rmtree(base)
    net = {**case, "net": {"script": "ping"}}
    run(case=net)
    _need("a network case is kept", not run(case=net)[0])
    _write(peer, "another peer")
    _need("the network peer is in a network case's key", run(case=net)[0])
    run()
    _write(peer, "a third peer")
    _need("the network peer is in no other case's key", not run()[0])


def _check_start(runner, scratch):
    """A run that names cases boots them and keeps its verdicts in a store of
    its own or none."""
    at = os.path.join(scratch, "start")
    shutil.rmtree(at, ignore_errors=True)
    own, stock = os.path.join(at, "own"), os.path.join(at, "stock")
    tools = verdicts.Tools([])
    for what, narrowed, base, mode, where in (
            ("names cases and has no store of its own", True, None, "off",
             None),
            ("names cases and has a store of its own", True, own, "gate", own),
            ("is a whole one", False, own, "whole", own),
            ("is a whole one with the stock store", False, None, "whole",
             stock)):
        env = {verdicts.MODE_ENV: "gate",
               **({verdicts.DIR_ENV: base} if base else {})}
        with _with(os, environ={**os.environ, **env}), \
                _with(verdicts, DIR=stock), \
                _with(runner, _say_tools=lambda *_a: tools,
                      _VERDICTS=None, _TOOLS=None):
            runner._start_verdicts("suite", narrowed, [], None, None)
            store = runner._VERDICTS
            _need(f"a run that {what} is in mode `{mode}`",
                  store.mode == mode, store.mode)
            _need(f"a run that {what} keeps its verdicts where it should",
                  where is None or store.base == where, store.base)


def _check_callers(runner, source=inspect.getsource):
    """The two runs that boot cases, the gate's and the boards', put their
    cases through `_passed_before` and `_note_verdict`, and a case that is to
    boot alone waits for the board where it boots. Their bodies are closures,
    which a check cannot call, so this one reads their text."""
    for what, run, image, boots in (
            ("the gate's", runner._run_arch, "elf", False),
            ("the boards'", runner._xtensa_smoke, "flash", True)):
        text = source(run)
        asked = re.findall(r"_passed_before\(case, [^,]+, qemu, (\w+)"
                           r"(?:,\s*(\w+))?\)", text)
        _need(f"{what} run asks `_passed_before` once, by the image it boots",
              [a[0] for a in asked] == [image], asked)
        _need(f"{what} run asks `_passed_before` with the peer",
              asked[0][1] == "netpeer", asked)
        _need(f"{what} run notes whether the case passed",
              re.search(r"_note_verdict\(rec, case, "
                        + (r"not result\[0\]" if boots else r"result\[0\]")
                        + ",", text))
        _need(f"{what} run notes its result with the timeout's refusal",
              re.search(r"_note_verdict\(rec, case, [^,]+, refusal,", text))
        if boots:
            _need("a case that is to boot alone takes the board once it is "
                  "to be booted",
                  0 <= text.find("_passed_before(") < text.find(
                      "place.boot()"))


def _check_place(runner):
    """A case's place at the gate: beside the others, and from `boot` on alone
    when it is to run so."""
    for alone in (False, True):
        gate, rec = runner._SharedOrAlone(), {}
        runner._TIMING_LOCAL.rec = rec
        try:
            with runner._Place(gate, alone) as place:
                _need("a case is beside the others from the start",
                      gate._shared == 1 and not gate._alone)
                place.boot()
                _need("a case that is to boot alone has the board once it "
                      "boots", gate._alone == alone and gate._shared
                      == (0 if alone else 1))
            _need("a case gives its place back",
                  gate._shared == 0 and not gate._alone)
        finally:
            runner._TIMING_LOCAL.rec = None


def _check_rows(runner):
    """Every row that boots has a key, and no two rows of one suite and profile
    one."""
    suites = [(arch, runner._gate_cases()) for arch in runner.ARCHES]
    suites += [(runner.ESP32S3_ARCH, runner._board_cases("esp32s3")),
               (runner.ESP32_ARCH, runner._board_cases("esp32"))]
    for arch, cases in suites:
        seen = {}
        for case in cases:
            if case.get("esptool_refusals"):
                continue                        # which boots nothing
            row = verdicts.digest(verdicts.plain(case, arch,
                                                 runner.REPO_ROOT))
            _need("two rows are told apart", row not in seen,
                  f"{case['name']} and {seen.get(row)}")
            seen[row] = case["name"]


# A value of the caller's environment that no failure of the check may say: a
# real one may be a token, and the gate's log is read by all.
PROBE = "a-value-of-the-callers"


def _check_environment(runner, scratch):
    """An emulator and a peer are started with `EMULATOR_ENV` and nothing of
    the caller's. A failure names the variables and none of their values."""
    said = os.path.join(scratch, "environment")
    program = _write(os.path.join(scratch, "stand-in"),
                     f"#!/bin/sh\nenv > '{said}'\necho 'port 1'\n")
    quiet = _write(os.path.join(scratch, "quiet"), "#!/bin/sh\necho 'port 1'\n")
    for path in (program, quiet):
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    arch = runner.ARCHES[0]

    def net():
        # The peer says nothing of its own; the emulator ends when it
        # has no one to speak QMP to.
        try:
            runner._run_net_qemu(program, arch, "elf", {"script": "ping"},
                                 quiet, 0, command=lambda _p, _fd: [program])
        except Exception:
            pass

    def peer():
        started, _port = runner._start_peer(program, "ping")
        started.communicate()
    step = [{"after": "port 1", "type": "x"}]
    # What a shell adds of its own.
    own = {"PWD", "SHLVL", "_", "OLDPWD"}
    os.environ["SOS_VERDICTS_PROBE"] = PROBE
    try:
        for what, start in (
                ("the gate's emulator",
                 lambda: runner._run_qemu(program, arch, "elf")),
                ("the gate's emulator with input",
                 lambda: runner._run_qemu(program, arch, "elf", "x")),
                ("the gate's emulator with a dialogue",
                 lambda: runner._run_qemu(program, arch, "elf",
                                          case={"dialogue": step})),
                ("the Xtensa boards' emulator",
                 lambda: runner._boot_esp32s3(program, "flash", 20)),
                ("the network emulator", net), ("the network peer", peer)):
            if os.path.exists(said):
                os.remove(said)
            start()
            with open(said) as f:
                have = dict(line.rstrip("\n").split("=", 1) for line in f
                            if "=" in line)
            want = dict(verdicts.EMULATOR_ENV or {})
            other = [k for k in sorted({*have, *want} - own)
                     if have.get(k) != want.get(k)]
            _need(f"{what} has an environment of its own", not other,
                  "it is not so in " + ", ".join(other))
    finally:
        del os.environ["SOS_VERDICTS_PROBE"]
        if os.path.exists(said):
            os.remove(said)


def _check_tools(scratch):
    path = _write(os.path.join(scratch, "tool"), "one")
    gone = os.path.join(scratch, "not-there")
    tools = verdicts.Tools([("a", path, [path]), ("b", gone, [gone])])
    _need("tools that are as they were have not changed",
          tools.changed() == [])
    _write(path, "two")
    _write(gone, "new")
    changed = tools.changed()
    _need("a tool that changes during a run is named",
          changed == [f"a ({path})", f"b ({gone})"], changed)
    os.remove(gone)
    qemu = shutil.which("qemu-system-riscv32")
    _need("the emulator's libraries are among its files",
          any(os.path.basename(p).startswith("libglib")
              for p in verdicts.libraries(qemu)))


def _store_rules(scratch):
    """`_check_store`, which waits for no disk."""
    with _with(os, fsync=lambda _fd: None):
        _check_store(scratch)


def check(runner, scratch):
    os.makedirs(scratch, exist_ok=True)
    _store_rules(scratch)
    _check_tools(scratch)
    _check_key(runner, scratch)
    _check_run(runner, scratch)
    _check_start(runner, scratch)
    _check_place(runner)
    _check_callers(runner)
    _check_rows(runner)
    _check_environment(runner, scratch)


# ---------------------------------------------------------------------------
# Red
# ---------------------------------------------------------------------------

def check_red(runner, scratch):
    """`check` refuses a store or a key with one rule broken, by that rule."""
    os.makedirs(scratch, exist_ok=True)
    real_opened, real_store = verdicts._opened, verdicts.Store
    real_parts, real_files = runner._verdict_parts, verdicts.emulator_files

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

    class NoTurn(real_store):
        def kept(self, *a):
            self.turn = -1 if self.mode == "gate" else self.turn
            with _with(verdicts, TURNS=10 ** 9):
                return super().kept(*a)

    class KeepsFailed(real_store):
        def ran(self, profile, name, parts, ok, *a):
            said = super().ran(profile, name, parts, ok, *a)
            if not ok:
                super().ran(profile, name, parts, True, *a)
            return said

    class AtOnce(real_store):
        def ran(self, *a):
            said = super().ran(*a)
            for path, text in self.pending:
                if text is not None:
                    verdicts._place(path, text)
            return said

    class NeverOld(real_store):
        def __init__(self, *a, **kw):
            with _with(verdicts, WHOLE_S=10 ** 9):
                super().__init__(*a, **kw)

    class Steady(real_store):
        def ran(self, *a):
            with _with(verdicts, STEADY=1):
                return super().ran(*a)

    def unfound(name):
        """`digest` with what the build gives (`found`) lacking `name`."""
        def digest(v, real=verdicts.digest):
            if isinstance(v, list) and len(v) == 2 and isinstance(v[1], list):
                v = [v[0], [kv for kv in v[1] if not (
                    isinstance(kv, list) and kv[0] == repr(name))]]
            return real(v)
        return digest

    def without(part):
        def make(*a):
            return {**real_parts(*a), part: "the same"}
        return make

    stores = (
        ("its sum differs is not looked at", {"_opened": opened("its sum")},
         "a verdict that is changed is not trusted"),
        ("the format is not looked at", {"_opened": opened("is of format")},
         "a verdict that is of another version is not trusted"),
        ("the key is not looked at", {"_opened": opened("is of key")},
         "a verdict that is another key's is not trusted"),
        ("no turns", {"Store": NoTurn}, "each kept case has its turn"),
        ("a failure is kept", {"Store": KeepsFailed}, "a failure is not kept"),
        ("published at once", {"Store": AtOnce},
         "a run that is killed publishes nothing"),
        ("no age of a whole run", {"Store": NeverOld},
         "a gate with no whole run in two days is one"),
        ("unsteady for one run", {"Store": Steady},
         "an unsteady case is booted until"),
        # The parts stand in the verdict beside its key, so both are broken.
        ("no part of the row's in the key",
         {"_opened": opened("is of parts"),
          "digest": lambda v, real=verdicts.digest: real(
             [*v[:3], {k: x for k, x in v[3].items() if k != "row"}]
             if isinstance(v, list) and len(v) == 4 and isinstance(v[3], dict)
             else v)},
         "a change of `row` boots the case"))
    for what, broken, rule in stores:
        with _with(verdicts, **broken):
            _must_fail(what, rule, lambda: _store_rules(scratch))
    for part, rule in (("files", "the image changes `files`"),
                       ("row", "a suite's list changes `row`"),
                       ("profile", "the profile's qemu_args changes"),
                       ("code", "the runner changes `code`"),
                       ("tools", "the emulator changes `tools`"),
                       ("run", "the peer's stall changes `run`")):
        with _with(runner, _verdict_parts=without(part)):
            _must_fail(f"the key without `{part}`", rule,
                       lambda: _check_key(runner, scratch))
    for name, rule in (("timeout_red", "a case's name on the list of those red"),
                       ("host_output", "the output of the host's program"),
                       ("fault_pc_range", "the range of the function")):
        with _with(verdicts, digest=unfound(name)):
            _must_fail(f"`{name}` left out of the row", rule,
                       lambda: _check_key(runner, scratch))
    with _with(runner, _verdict_parts=lambda c, a, q, files: real_parts(
            c, a, q, {k: v for k, v in files.items() if k != "peer"})):
        _must_fail("the peer left out of the files",
                   "the network peer is in a network case's key",
                   lambda: _check_run(runner, scratch))
    with _with(verdicts, emulator_files=lambda q: real_files(q)[:2]):
        _must_fail("the emulator's own files alone",
                   "a firmware file changes `tools`",
                   lambda: _check_key(runner, scratch))
    note, tools = runner._note_verdict, verdicts.Tools
    with _with(runner, _verdict_parts=real_parts, _note_verdict=lambda rec, c,
               _ok, *a: note(rec, c, True, *a)):
        _must_fail("every result a pass", "a run whose case failed keeps",
                   lambda: _check_run(runner, scratch))

    with _with(runner, _note_verdict=lambda rec, c, ok, _refusal, *a: note(
            rec, c, ok, None, *a)):
        _must_fail("the timeout's refusal not looked at",
                   "a pass the timeout's refusal turned is not kept",
                   lambda: _check_run(runner, scratch))
    start, end = runner._start_verdicts, runner._end_verdicts
    with _with(runner, _start_verdicts=lambda suite, _narrowed, *a: start(
            suite, False, *a)):
        _must_fail("a run that names cases not told from a whole one",
                   "a run that names cases and has no store",
                   lambda: _check_start(runner, scratch))
    with _with(runner, _end_verdicts=lambda groups, _narrowed: end(groups,
                                                                   False)):
        _must_fail("a run that names cases that ends as a whole one",
                   "a run that names cases is not a whole one",
                   lambda: _check_run(runner, scratch))
    with _with(runner._Place, boot=lambda self: None):
        _must_fail("a place that never takes the board", "a case that is to "
                   "boot alone has the board", lambda: _check_place(runner))
    for what, rule, edit in (
            ("the peer left out of the gate's and the boards' ask",
             "run asks `_passed_before` with the peer",
             lambda t: re.sub(r",\s*netpeer\)", ")", t)),
            ("the peer asked by in place of the gate's image",
             "the gate's run asks `_passed_before` once, by the image",
             lambda t: re.sub(r"qemu, elf,\s*netpeer", "qemu, netpeer, netpeer",
                              t)),
            ("the peer asked by in place of the boards' image",
             "the boards' run asks `_passed_before` once, by the image",
             lambda t: re.sub(r"qemu, flash,\s*netpeer",
                              "qemu, netpeer, netpeer", t)),
            ("every result noted as a pass", "run notes whether the case passed",
             lambda t: re.sub(r"(_note_verdict\(rec, case, )(not )?result\[0\]",
                              r"\1True", t)),
            ("the refusal left out of the note",
             "notes its result with the timeout's refusal",
             lambda t: t.replace("refusal,", "None,")),
            ("no wait for the board", "a case that is to boot alone takes",
             lambda t: t.replace("place.boot()", "pass"))):
        _must_fail(what, rule, lambda: _check_callers(
            runner, lambda f: edit(inspect.getsource(f))))

    class Unchanged(tools):
        def changed(self):
            return []
    with _with(verdicts, Tools=Unchanged):
        _must_fail("no look at the tools at the end",
                   "a run whose tool changed fails",
                   lambda: _check_run(runner, scratch))
    def inherits(*a, **kw):
        if kw.get("pass_fds"):
            kw["env"] = None
        return popen(*a, **kw)
    popen = subprocess.Popen
    with _with(subprocess, Popen=inherits):
        _must_fail("the network emulator started with the caller's "
                   "environment", "the network emulator has an environment",
                   lambda: _check_environment(runner, scratch))
    with _with(verdicts, EMULATOR_ENV=None):
        try:
            _check_environment(runner, scratch)
        except CheckError as e:
            if "SOS_VERDICTS_PROBE" not in str(e) or PROBE in str(e):
                raise CheckError("the check of an emulator's environment "
                                 "does not name a variable that is not its "
                                 "own, or says its value")
        else:
            raise CheckError("the verdicts' check passed an emulator that has "
                             "the caller's environment")


def _must_fail(what, rule, check_it):
    try:
        check_it()
    except CheckError as e:
        if rule in str(e):
            return
        raise CheckError(f"the verdicts' check with {what} failed, but not by "
                         f"{rule!r}: {e}")
    raise CheckError(f"the verdicts' check passed {what}")
