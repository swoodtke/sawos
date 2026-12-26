"""The verdicts of cases that passed, kept from one gate to the next.

A case that boots is judged by what its image prints. When everything that has
a part in that is what it was when the case passed, the case has the verdict it
had and is not booted. What has a part is the case's key (`Store.key`), a
digest of these, each by its bytes:

* `files`: each file the emulator is given or the run reads beside it (the
  image, the network peer);
* `row`: the case as the run holds it, with each value that differs by profile
  worked out, and what the judge reads of the build (`found`);
* `profile`: the profile's table, which holds the emulator's arguments, and the
  words the case's texts are written in;
* `code`: the runner's files that boot and judge, whole, and Python;
* `tools`: the emulator, every library it loads that is not the system's, the
  directories it finds its firmware in, its configuration file, and the
  system's build and the processor's model, which stand for the rest;
* `run`: what the environment has a run do in another way.

The emulator is started with an environment of its own (`EMULATOR_ENV`), so
nothing else of the caller's reaches it.

What is not in the key cannot be: how loaded the host is, how the emulator's
threads take turns, the random words the host gives a guest, and an input
nobody thought of. Against those stand the runs that boot everything (`WHOLE`),
the turn (`TURNS`), by which some kept cases are booted in every run, and the
list of the unsteady, each case that failed with a key it had passed with.

The modes, which `SOS_VERDICTS` names:

* `gate` boots no case the store has a verdict for, and keeps what passes;
* `whole` boots every case and keeps what passes;
* `off`, or none named: every case is booted and nothing is read or kept.

A run publishes what passed when it has come to its end and its tools are what
they were at its start (`Store.finish`, which the runner calls only then). One
that is killed publishes nothing. A failure is never kept, and one with a key
that had passed takes the verdict back at once.

The store holds a second table, from the key of a case's build (`buildkey`) to
the digest of the files the build made and of its image. A build whose key the
table has is held to it (`Store.built`): a different digest is an input the key
does not name, and fails the run. The table is published as the verdicts are,
for the builds of cases that passed.

A `gate` run does not build a case whose build the table knows (`Store.skip`),
unless the build's turn has come (`TURNS`, told from the verdicts' turn) or the
case is to boot and its verdict, made of the table's digest of the image, is
not kept. Every other build of a known case is made and held to the table; a
`whole` run builds all of them.
"""

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import uuid

import casekinds

FORMAT = 1
MODE_ENV = "SOS_VERDICTS"
DIR_ENV = "SOS_VERDICTS_DIR"
DIR = os.path.join("~", ".cache", "sawos-verdicts")
MODES = ("gate", "whole", "off")

# A suite whose last run that booted everything is older than this boots
# everything, whatever its mode: the run at night has not come.
WHOLE_S = 48 * 3600
# One kept case in this many is booted all the same, others in each run, so
# that every one has been after this many runs.
TURNS = 40
# The runs in a row an unsteady case must pass before a verdict of it is taken
# again.
STEADY = 10
# A verdict nothing has asked for in this long is dropped.
UNUSED_S = 30 * 24 * 3600

# The whole environment of an emulator and of a network peer.
EMULATOR_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/var/empty", "LANG": "C"}

PASSED, RED = "passed", "red"

# What `Store._peek` says of a verdict a case is not kept for.
_NOT_KEPT = {"new": "the key is new", "unsteady": "it is unsteady",
             "turn": "its turn to be booted"}


class VerdictError(Exception):
    pass


# ---------------------------------------------------------------------------
# Digests
# ---------------------------------------------------------------------------

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True)
                          .encode()).hexdigest()


def file_digest(path):
    found = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            found.update(block)
    return found.hexdigest()


def plain(value, arch, root):
    """`value` of a case or a profile's table as JSON has it: each value that
    differs by profile is the profile's, and a path below `root` is written
    from there, so that two checkouts have one. A value of a kind that is not
    known here is refused: it could hold what no digest would show."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value.replace(root + os.sep, "<tree>/")
    if isinstance(value, (list, tuple)):
        return [plain(v, arch, root) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(plain(v, arch, root) for v in value)
    if isinstance(value, dict):
        # A key says its type, so that 1 and "1" are two.
        return [[repr(k), plain(v, arch, root)]
                for k, v in sorted(value.items(), key=lambda kv: repr(kv[0]))]
    if isinstance(value, (casekinds.ByProfile, casekinds.TableByProfile,
                          casekinds.Given)):
        return ["by profile", plain(value(arch), arch, root)]
    # A number of the kernel's, which the image holds.
    if isinstance(value, (casekinds.Fact, casekinds.FactText)):
        return ["of the kernel", repr(value)]
    raise VerdictError(f"a case holds a {type(value).__name__}, which the "
                       "verdicts' key cannot tell from another")


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------

def _otool(option, path):
    ran = subprocess.run(["/usr/bin/otool", option, path],
                         capture_output=True, text=True)
    if ran.returncode != 0:
        raise VerdictError(f"otool cannot read {path}: {ran.stderr.strip()}")
    return ran.stdout


def libraries(program):
    """The libraries `program` loads that are not the system's, by every one
    of them in turn. The system's are in a cache of its own, which its build
    number stands for."""
    program = os.path.realpath(program)
    # Each file to read, with the directories `@rpath` stands for in it: its
    # own, and those of what loads it.
    found, todo = set(), [(program, ())]
    while todo:
        path, above = todo.pop()

        def at(name):
            return name.replace("@loader_path", os.path.dirname(path)).replace(
                "@executable_path", os.path.dirname(program))
        own = re.findall(r"cmd LC_RPATH\n.*\n\s*path (.*) \(offset \d+\)",
                         _otool("-l", path))
        places = (*map(at, own), *above)
        for line in _otool("-L", path).splitlines()[1:]:
            name = line.split(" (compatibility")[0].strip()
            if name.startswith(("/usr/lib/", "/System/")):
                continue
            if os.path.basename(name) == os.path.basename(path):
                continue                # a library names itself first
            tried = ([os.path.join(p, name.removeprefix("@rpath/"))
                      for p in places] if name.startswith("@rpath/")
                     else [at(name)])
            real = next((os.path.realpath(p) for p in tried
                         if os.path.exists(p)), None)
            if real is None:
                raise VerdictError(f"{path} loads {name}, which is not found")
            if real not in found:
                found.add(real)
                todo.append((real, places))
    return sorted(found)


def emulator_files(qemu):
    """The files that decide what the emulator `qemu` does: itself, its
    libraries, all it could find in its own data directories and its
    configuration file, which may not be there."""
    files = [os.path.realpath(qemu), *libraries(qemu)]
    ran = subprocess.run([qemu, "-L", "help"], capture_output=True, text=True,
                         env=EMULATOR_ENV)
    places = ran.stdout.split("\n")
    places = [p for p in places if p.strip()]
    if ran.returncode != 0 or not places:
        raise VerdictError(f"{qemu} does not say where its firmware is")
    for place in places:
        for where, dirs, names in os.walk(os.path.realpath(place),
                                          followlinks=True):
            dirs.sort()
            files += [os.path.join(where, n) for n in sorted(names)]
    # The two places a build may have it read its configuration from.
    prefix = os.path.dirname(os.path.dirname(os.path.realpath(qemu)))
    files += [os.path.join(prefix, "etc", "qemu", "qemu.conf"),
              os.path.join(prefix, "etc", "qemu.conf")]
    return files


def host_words():
    """What stands for the system's own part."""
    def said(*argv):
        ran = subprocess.run(argv, capture_output=True, text=True)
        if ran.returncode != 0:
            raise VerdictError(f"{argv[0]} says nothing: {ran.stderr.strip()}")
        return ran.stdout.strip()
    return [platform.system(), said("/usr/bin/sw_vers", "-buildVersion"),
            said("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string")]


class Tools:
    """A run's tools: `programs`, each `(name, path, files)`, `files` being
    those that decide what it does. `known` holds the digest of each program's
    files as they were when this was made, `seen` that of each file, and `host`
    what stands for the system."""

    def __init__(self, programs):
        self.programs = [(name, path, list(files))
                         for name, path, files in programs]
        self.seen = self._read()
        self.host = host_words()
        self.known = {name: digest([[path, self.seen[path]] for path in files])
                      for name, _path, files in self.programs}

    def _read(self):
        return {path: file_digest(path) if os.path.isfile(path) else None
                for _name, _program, files in self.programs
                for path in files}

    def changed(self):
        """The programs whose files are not what they were, each named with
        the first such file."""
        now, out = self._read(), []
        for name, _path, files in self.programs:
            other = [p for p in files if now[p] != self.seen[p]]
            if other:
                out.append(f"{name} ({other[0]})")
        return out


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------

def _sealed(body):
    return json.dumps({**body, "sum": digest(body)}, sort_keys=True,
                      indent=1) + "\n"


def _opened(path, want):
    """What `_sealed` wrote to `path`, or None when there is no such file.
    `want` holds what it must say. Anything else is refused, by the file."""
    try:
        with open(path, encoding="utf-8") as f:
            body = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise VerdictError(f"{path} cannot be read ({e})")
    if not isinstance(body, dict):
        raise VerdictError(f"{path} holds no table")
    if body.get("format") != FORMAT:
        raise VerdictError(f"{path} is of format {body.get('format')!r}, not "
                           f"{FORMAT}")
    total = body.pop("sum", None)
    if total != digest(body):
        raise VerdictError(f"{path} is not what was written: its sum differs")
    for name, value in want.items():
        if body.get(name) != value:
            raise VerdictError(f"{path} is of {name} {body.get(name)!r}, not "
                               f"{value!r}")
    return body


def _place(path, text):
    """Write `path` whole or not at all."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pending = f"{path}.{uuid.uuid4().hex}.new"
    try:
        with open(pending, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(pending, path)
    finally:
        if os.path.exists(pending):
            os.remove(pending)


class Store:
    """The verdicts below `base` as one run of the suite `suite` has them, in
    `mode`. `run` names the run in what it writes and `now` is the time. A run
    that is not `of_all` the suite's cases does not ask when a run last was."""

    def __init__(self, base, suite, mode, run, of_all=True, now=None):
        self.base, self.suite, self.run = os.path.expanduser(base), suite, run
        self.now = time.time() if now is None else now
        self.mode, self.why = mode, ""
        self.lock = threading.Lock()
        self.pending = []       # (path, text) of each verdict to publish
        self.troubles = []      # what was wrong with the store, by file
        self.counts = {"kept": 0, "ran": 0, "turn": 0, "new": {}}
        # The builds: those whose key the table had (`known`, made again by
        # the reason in `again`) and the digests that agreed, those it had not
        # (`new`, by what is new), those never asked for (`always`) or not
        # told (`refused`), by the reason, the cases not built at all
        # (`skipped`, and `linked` of them never booted), and the builds'
        # read lists held to their keys (`reads`).
        self.builds = {"known": 0, "agreed": 0, "new": {}, "always": {},
                       "refused": {}, "reads": 0, "unlisted": 0,
                       "skipped": 0, "linked": 0, "again": {}}
        self.reasons = {}       # (profile, case) -> why a known build is made
        self.unsteady = []      # the cases that are, by name
        self.turn = 0
        if mode == "off":
            return
        found = self._read(self._at("turn", suite), {"suite": suite})
        self.turn = found["turn"] if found else 0
        if mode == "gate" and of_all:
            last = self._read(self._at("whole", suite), {"suite": suite})
            if last is None:
                self.mode, self.why = "whole", "no run has booted every case"
            elif not 0 <= self.now - last["at"] <= WHOLE_S:
                self.mode, self.why = "whole", (
                    "the last run that booted every case was "
                    f"{self._date(last['at'])}")

    def _at(self, *parts):
        return os.path.join(self.base, *parts) + ".json"

    @staticmethod
    def _date(at):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))

    def _read(self, path, want):
        """`_opened`, a file that is refused being named in `troubles` and
        removed: it is as if it had never been."""
        try:
            return _opened(path, want)
        except VerdictError as e:
            with self.lock:
                self.troubles.append(str(e))
            try:
                os.remove(path)
            except OSError:
                pass
            return None

    def _case(self, kind, profile, name):
        return self._at(kind, profile, name)

    @staticmethod
    def key(profile, name, parts):
        return digest([FORMAT, profile, name, parts])

    def _verdict(self, profile, name, parts):
        key = self.key(profile, name, parts)
        path = self._at("verdicts", key[:2], key)
        return path, self._read(path, {
            "key": key, "profile": profile, "case": name, "parts": parts})

    def _peek(self, profile, name, parts):
        """What `kept` decides, with no count and no touch: `(path, found,
        why)`, `found` being the verdict the case may be kept for or None, and
        `why` then `new` (no verdict has the key), `unsteady` or `turn`."""
        path, found = self._verdict(profile, name, parts)
        if found is None:
            return path, None, "new"
        if self._read(self._case("unsteady", profile, name),
                      {"case": name}) is not None:
            return path, None, "unsteady"
        if self._turn_of(profile, name):
            return path, None, "turn"
        return path, found, ""

    def _turn_of(self, profile, name, kind=None):
        """Whether it is the case's turn to be booted, or with `kind` its
        build's turn to be made again. The two are told apart, so that a
        case is not both in one run, and each case's turn comes round once in
        `TURNS` runs."""
        words = [profile, name] if kind is None else [kind, profile, name]
        return (int(digest(words)[:8], 16) % TURNS == self.turn % TURNS)

    def kept(self, profile, name, parts):
        """The verdict the case has and is not booted for, or None when it is
        to be booted."""
        if self.mode != "gate":
            return None
        path, found, why = self._peek(profile, name, parts)
        if why == "new":
            self._say_new(profile, name, parts)
            return None
        if why == "turn":
            with self.lock:
                self.counts["turn"] += 1
        if found is None:
            return None
        os.utime(path)
        with self.lock:
            self.counts["kept"] += 1
        return {**found, "date": self._date(found["at"])}

    def _say_new(self, profile, name, parts):
        """Count which parts of the case's key are not what they were when it
        last passed."""
        last = self._read(self._case("last", profile, name), {"case": name})
        new = ("a case that has not passed before" if last is None else
               ", ".join(sorted(p for p in parts
                                if last["parts"].get(p) != parts[p]))
               or "its verdict is gone")
        with self.lock:
            self.counts["new"][new] = self.counts["new"].get(new, 0) + 1

    def ran(self, profile, name, parts, ok, verdict=PASSED, detail=()):
        """Take note of a case that was booted. A pass is published when the
        run ends. A failure with a key that had passed takes that verdict back
        and makes the case an unsteady one; the answer is what to say of it."""
        with self.lock:
            self.counts["ran"] += 1
        if self.mode == "off":
            return ""
        path, found = self._verdict(profile, name, parts)
        place = self._case("unsteady", profile, name)
        shaky = self._read(place, {"case": name})
        base = {"format": FORMAT, "profile": profile, "case": name}
        if not ok:
            if found is None and shaky is None:
                return ""
            _place(place, _sealed({**base, "at": self.now, "run": self.run,
                                   "passes": 0}))
            with self.lock:
                self.unsteady.append(f"{name} on {profile}")
            if found is None:
                return ""
            os.remove(path)
            return (f"passed before with the same image, judge and tools: "
                    f"{self._date(found['at'])}, {found['run']}")
        parts = dict(parts)
        body = {**base, "key": self.key(profile, name, parts), "parts": parts,
                "verdict": verdict, "detail": list(detail), "at": self.now,
                "run": self.run}
        with self.lock:
            self.pending.append((path, _sealed(body)))
            self.pending.append((self._case("last", profile, name),
                                 _sealed({**base, "parts": parts})))
            if shaky is not None:
                passes = shaky["passes"] + 1
                self.unsteady.append(f"{name} on {profile}")
                self.pending.append((place, _sealed(
                    {**shaky, "passes": passes}) if passes < STEADY else None))
        return ""

    # -- the table of builds -------------------------------------------------

    @staticmethod
    def build_key(profile, name, parts):
        return digest([FORMAT, "build", profile, name, parts])

    def _count(self, kind, why):
        with self.lock:
            self.builds[kind][why] = self.builds[kind].get(why, 0) + 1

    def build_always(self, why):
        """Take note of a build that is made whatever the table says."""
        if self.mode != "off":
            self._count("always", why)

    def build_refused(self, why):
        """Take note of a build whose inputs could not be told."""
        if self.mode != "off":
            self._count("refused", why)

    def _entry(self, profile, name, parts):
        key = self.build_key(profile, name, parts)
        path = self._at("builds", key[:2], key)
        return key, path, self._read(path, {
            "key": key, "profile": profile, "case": name, "parts": parts})

    def build_again(self, profile, name):
        """Whether the build of a case the table knows is to be made again in
        this run, for its turn."""
        return self._turn_of(profile, name, "build")

    def skip(self, profile, name, parts, verdict_of):
        """Decide, before the case is built, whether it is not to be: the
        answer is None for a case that is built, and else `{"verdict": found}`,
        `found` the verdict the case is kept for, or None for a case that is
        not booted.

        A case is not built when the table knows its build and the build is
        not due again; and when it is booted, when the verdict that the build's
        image has (`verdict_of(image)`, which answers `(profile, name,
        parts)`, None for a case that is not booted, and fails with a
        `VerdictError` when a case that is to boot has no key) is kept. Only a `gate`
        run skips anything: `whole` builds every case, and each build is held
        to the table."""
        if self.mode == "off":
            return None
        why = self._why_built(profile, name, parts, verdict_of)
        if isinstance(why, str):
            with self.lock:
                self.reasons[(profile, name)] = why
            return None
        entry, asked = why
        os.utime(entry)
        if asked is None:
            with self.lock:
                self.builds["skipped"] += 1
                self.builds["linked"] += 1
            return {"verdict": None}
        found = self.kept(*asked)
        if found is None:
            # The verdict went between the two looks.
            return None
        with self.lock:
            self.builds["skipped"] += 1
        return {"verdict": found}

    def _why_built(self, profile, name, parts, verdict_of):
        """The reason a case is built, or `(path of the build's entry, what
        the verdict is asked of)` for one that is not."""
        if self.mode != "gate":
            return "the run builds every case"
        _key, path, found = self._entry(profile, name, parts)
        if found is None or not found.get("image"):
            return "its build is not known"
        if self.build_again(profile, name):
            return "its build is made again in its turn"
        try:
            asked = verdict_of(found["image"])
        except VerdictError:
            return "it is booted, and its verdict's key cannot be made"
        if asked is not None:
            _vpath, kept, why = self._peek(*asked)
            if kept is None:
                return (f"it is booted, and its verdict is not kept "
                        f"({_NOT_KEPT[why]})")
        return path, asked

    def built(self, profile, name, parts, files, image=""):
        """Hold the build of a case, whose files digest to `files` and whose
        image to `image`, to the table. Returns `(settled, said)`: `settled`
        is what `built_ok` is given when the case has passed, or None when
        nothing is to be kept, and `said` is why the build is not what the
        table has of its key, or ""."""
        if self.mode == "off":
            return None, ""
        key, path, found = self._entry(profile, name, parts)
        if found is None:
            last = self._read(self._at("lastbuild", profile, name),
                              {"case": name})
            new = ("a case whose build is not known" if last is None else
                   ", ".join(sorted(p for p in parts
                                    if last["parts"].get(p) != parts[p]))
                   or "its entry is gone")
            self._count("new", new)
            return (profile, name, parts, files, image), ""
        os.utime(path)
        with self.lock:
            self.builds["known"] += 1
        why = self.reasons.pop((profile, name), "its build is made again")
        self._count("again", why)
        if found["files"] != files:
            return None, (f"the build has the key {key[:12]}, whose files "
                          f"were {found['files'][:12]} when it was made on "
                          f"{self._date(found['at'])}, {found['run']}, and "
                          f"are {files[:12]} now")
        with self.lock:
            self.builds["agreed"] += 1
        if not found.get("image"):
            # An entry of the table before it kept the image's digest.
            return (profile, name, parts, files, image), ""
        return None, ""

    def built_ok(self, settled):
        """The case whose build `built` settled has passed: publish its
        entry when the run ends."""
        if self.mode == "off" or settled is None:
            return
        profile, name, parts, files, image = settled
        base = {"format": FORMAT, "profile": profile, "case": name}
        with self.lock:
            key = self.build_key(profile, name, parts)
            self.pending.append((
                self._at("builds", key[:2], key),
                _sealed({**base, "key": key, "parts": dict(parts),
                         "files": files, "image": image, "at": self.now,
                         "run": self.run})))
            self.pending.append((self._at("lastbuild", profile, name),
                                 _sealed({**base, "parts": dict(parts)})))

    def reads_held(self, listed, unlisted):
        """Take note of the builds' read lists held to their keys."""
        with self.lock:
            self.builds["reads"] += listed
            self.builds["unlisted"] += unlisted

    def finish(self, complete):
        """Publish what passed, at the end of a run whose tools are what they
        were. `complete` says that the run was of the suite's every case, which
        is what makes a whole one."""
        if self.mode == "off":
            return
        for path, text in self.pending:
            if text is None:
                os.remove(path)
            else:
                _place(path, text)
        if complete:
            base = {"format": FORMAT, "suite": self.suite, "run": self.run}
            _place(self._at("turn", self.suite),
                   _sealed({**base, "turn": self.turn + 1}))
            if self.mode == "whole":
                _place(self._at("whole", self.suite),
                       _sealed({**base, "at": self.now}))
        self._drop_unused()

    def _drop_unused(self):
        for kind in ("verdicts", "builds"):
            for where, _dirs, names in os.walk(os.path.join(self.base, kind)):
                for name in names:
                    path = os.path.join(where, name)
                    try:
                        if self.now - os.stat(path).st_mtime > UNUSED_S:
                            os.remove(path)
                    except FileNotFoundError:
                        pass

    def summary(self):
        """What the run says of its verdicts, a line each."""
        if self.mode == "off":
            return []
        c, out = self.counts, []
        if self.mode == "whole":
            out.append(f"verdicts: every case booted, {c['ran']}"
                       + (f" ({self.why})" if self.why else ""))
        else:
            out.append(f"verdicts: {c['kept']} cases passed before and were "
                       f"not booted, {c['ran']} booted ({c['turn']} of them "
                       f"kept ones whose turn it was, {self.turn % TURNS + 1} "
                       f"of {TURNS})")
            for new, n in sorted(c["new"].items(), key=lambda x: -x[1]):
                out.append(f"  {n} booted for what is new: {new}")
        if self.unsteady:
            out.append("  unsteady, booted in every run until they pass "
                       f"{STEADY}: " + ", ".join(sorted(self.unsteady)))
        out += self._build_lines()
        out += [f"  refused: {t}" for t in self.troubles]
        return out

    def _build_lines(self):
        b = self.builds
        made = b["known"] + sum(b["new"].values())
        asked = b["skipped"] + made
        if not asked and not b["always"] and not b["refused"]:
            return []
        out = [f"builds: {b['skipped']} of {asked} cases with a key were not "
               f"built ({b['linked']} of them are never booted), {made} were"
               + ("" if self.mode == "gate" else f" (mode `{self.mode}`)")
               + f"; {b['agreed']} of {b['known']} builds of a case the table "
               "knows agreed with it"]
        for new, n in sorted(b["new"].items(), key=lambda x: -x[1]):
            out.append(f"  {n} built for what is new: {new}")
        for why, n in sorted(b["again"].items(), key=lambda x: -x[1]):
            out.append(f"  {n} built though the table knows them: {why}")
        for kind, what in (("always", "built whatever the table says"),
                           ("refused", "without a key")):
            for why, n in sorted(b[kind].items(), key=lambda x: -x[1]):
                out.append(f"  {n} {what}: {why}")
        if b["reads"] or b["unlisted"]:
            out.append(f"  {b['reads']} builds' read lists held to their "
                       f"keys, {b['unlisted']} cases with no list")
        return out
