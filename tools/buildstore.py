#!/usr/bin/env python3
"""Runs Blade and sawc for one run of the suite, and makes each thing once.

    buildstore.py blade BLADE ARGS...
    buildstore.py sawc SAWC... ENTRY ARGS...

The runner names this program where a profile names Blade (`blade`, through a
stub `write_stub` writes) and sawc (`sawc`), so every build the image builder
makes of a process or a kernel comes through here with the whole of its command
line, its directory and its environment. `SOS_BUILD_STORE` names the run's store
(`make_store`); without it, and for the builds listed at `refused`, the tool is
run as it was asked for and nothing is kept.

What a build reads is what its command names, so what it is known by is taken
from the command and never from a list of the tree's files:

* A process build is a function of the package's directory, Blade's arguments
  (its output directory left out, the linker script and each `--module-path`
  directory by their bytes) and the environment. The tree does not change under
  a run, so everything else Blade reads is the same whenever these are. A build
  asked for again is answered with the files the first one left (`take`).
* A build that differs only in its script begins from the objects of the first
  (`seed`) and is then Blade's to finish: Blade holds each object to the bytes
  it was made from, and links them again.
* The C of a package others depend on (musl) is compiled once for each set of
  flags and lent to every build that reaches it (`native_places`), each object
  held by Blade to its source, its arguments and every header it read.
* A process in a mutant's copy of the tree is the tree's own when its build
  read none of the files the mutant changed: none in a package it is made of,
  by the manifests, and none a depfile of its compiles or its link names
  (`what_was_read`). Any other is built in the mutant's tree. No dependency's
  objects are lent there, but a package that archives its C and holds no edit
  is given as the archive the tree's build made (`archives_for`).
* A kernel is a function of sawc's arguments (of its output the file's name
  alone, which the object holds), the entry and the Saw below its directory,
  and the Saw below each `--module-path` directory, all by their bytes, and the
  environment. A mutant's copy of the tree, whose kernel is the tree's, is
  given the tree's.

A build takes its lock (`flock`, which ends with its holder) before it makes
what others may be waiting for, and publishes by renaming a finished copy into
place, so a build that is killed leaves nothing another would take. The store
is the run's own and is removed with it.

The first answer of each kind for each package, the first link of objects made
earlier and the first use of an archive are each held to a build made apart, in
a directory of its own, which must make the same bytes (`hold`).
"""

import contextlib
import ctypes
import fcntl
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

STORE_ENV = "SOS_BUILD_STORE"
# Blade's own store of objects, which every build of the machine's user shares:
# `off` compiles everything a build's output directory lacks.
BLADE_STORE_ENV = "BLADE_OBJECT_CACHE"
TREE = os.path.realpath(os.path.join(os.path.dirname(__file__), os.pardir))

# Variables no build reads: this program's own, and the image builder's name
# for the kernel entry, which it passes to sawc as an argument.
IGNORED_ENV = (STORE_ENV, "SOSIMAGE_KERNEL")

# Blade's words that name a file or a directory of the build's own, each
# followed by its value.
SCRIPT, OUT_DIR, MODULE = "--linker-script", "--out-dir", "--module-path"


class StoreError(Exception):
    pass


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

_CLONEFILE = (ctypes.CDLL(None).clonefile if sys.platform == "darwin"
              else None)
_CLONE_NOFOLLOW = 1


def clone(source, dest):
    """Copy the file or directory `source` to `dest`, which must not exist, by
    `clonefile` where the file system has it (the copy shares the bytes until
    one of the two is written) and byte for byte where it does not."""
    if _CLONEFILE is not None and _CLONEFILE(
            os.fsencode(source), os.fsencode(dest), _CLONE_NOFOLLOW) == 0:
        return
    if os.path.isdir(source):
        shutil.copytree(source, dest, symlinks=True)
    else:
        shutil.copy2(source, dest)


def remove(path):
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def digest(*parts):
    """One name for `parts`, JSON values."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True)
                          .encode()).hexdigest()[:32]


def tree_digest(directory, suffix=""):
    """A digest of the files below `directory` whose name ends in `suffix`, by
    their places in it and their bytes. Blade's own directories are left out:
    no module lies in one."""
    found = hashlib.sha256()
    for where, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in (".build", ".blade"))
        for name in sorted(files):
            if not name.endswith(suffix):
                continue
            path = os.path.join(where, name)
            with open(path, "rb") as f:
                data = f.read()
            found.update(f"{os.path.relpath(path, directory)}\0{len(data)}\0"
                         .encode())
            found.update(data)
    return found.hexdigest()


def environment(env):
    """The environment `env` a build is made in, as a value for its key."""
    return sorted((k, v) for k, v in env.items() if k not in IGNORED_ENV)


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------

def make_store(base):
    """Make the store of this process's run under `base` and remove those of
    runs that are over; returns its path. A store is named for the process it
    belongs to."""
    os.makedirs(base, exist_ok=True)
    for entry in os.listdir(base):
        pid = entry.partition("-")[0]
        if not pid.isdigit():
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            shutil.rmtree(os.path.join(base, entry), ignore_errors=True)
        except PermissionError:
            pass
    store = os.path.join(base, f"{os.getpid()}-{uuid.uuid4().hex[:8]}")
    for part in ("builds", "reads", "native", "kernels", "seeds", "held",
                 "locks", "tmp"):
        os.makedirs(os.path.join(store, part))
    return store


def write_stub(path, blade):
    """Write the program a profile names as its Blade: this one, over
    `blade`."""
    text = (f"#!/bin/sh\nexec '{sys.executable}' -S -E "
            f"'{os.path.realpath(__file__)}' blade '{blade}' \"$@\"\n")
    pending = f"{path}.{os.getpid()}"
    with open(pending, "w") as f:
        f.write(text)
    os.chmod(pending, 0o755)
    os.replace(pending, path)


def sawc_command(sawc):
    """The words a profile names as its sawc: this program, over `sawc`."""
    return [sys.executable, "-S", "-E", os.path.realpath(__file__), "sawc",
            *sawc]


class Store:
    def __init__(self, path):
        self.path = path
        self.began = time.monotonic()
        self.waited = 0.0

    def at(self, *parts):
        return os.path.join(self.path, *parts)

    @contextlib.contextmanager
    def lock(self, name):
        """Hold the lock `name`. It is the kernel's to release when this
        process ends, however it ends."""
        with open(self.at("locks", name), "w") as f:
            began = time.monotonic()
            fcntl.flock(f, fcntl.LOCK_EX)
            self.waited += time.monotonic() - began
            yield

    def publish(self, source, *place):
        """Clone `source` to `place` in the store, whole or not at all. The
        first of two that publish one place stands."""
        pending = self.at("tmp", uuid.uuid4().hex)
        clone(source, pending)
        try:
            os.rename(pending, self.at(*place))
        except OSError:
            remove(pending)

    def point(self, value, *place):
        """Make the small file `place` hold `value`, by a rename."""
        pending = self.at("tmp", uuid.uuid4().hex)
        with open(pending, "w") as f:
            f.write(value)
        os.replace(pending, self.at(*place))

    def read(self, *place):
        """What `point` made `place` hold, or None."""
        try:
            with open(self.at(*place)) as f:
                return f.read()
        except FileNotFoundError:
            return None

    def first(self, *kind):
        """Whether this is the first ask about `kind` in the run."""
        try:
            os.close(os.open(self.at("held", digest(*kind)),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            return False
        return True

    def note(self, tool, how, what):
        """Add a line to the store's log, which the runner's summary counts:
        what was asked for, how it was answered, the seconds it took and those
        of them it waited for another build."""
        line = json.dumps([tool, how, what,
                           round(time.monotonic() - self.began, 3),
                           round(self.waited, 3)]) + "\n"
        fd = os.open(self.at("log"), os.O_CREAT | os.O_APPEND | os.O_WRONLY,
                     0o644)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

def refused():
    """Why nothing of a build in this environment may be kept, or None: a
    build that runs the compiler with its caches off holds a secret, and so
    does one whose environment holds the credentials."""
    for name in ("SAWC_FRONT_CACHE", "SAWC_OBJECT_CACHE"):
        if os.environ.get(name) == "off":
            return f"{name} is off"
    for name in os.environ:
        if name.startswith("SAWOS_WIFI_"):
            return f"{name} is set"
    return None


def package_place(directory):
    """Where the package in `directory` is: the tree it is in, the runner's own
    or a mutant's copy of it, and its path there. None for a package in
    neither, whose files may change under the run."""
    rel = os.path.relpath(os.path.realpath(directory), TREE).split(os.sep)
    tree = TREE
    if rel[:2] == [".build", "pkg-mutants"] and rel[3:4] == ["tree"]:
        tree, rel = os.path.join(TREE, *rel[:4]), rel[4:]
    if not rel or rel[0] == os.pardir or ".build" in rel:
        return None
    return tree, os.sep.join(rel)


class ProcessBuild:
    """One `blade build` of a process: Blade's arguments, for the package `rel`
    of the tree `tree`, in the environment `env`. Its keys name the tree's own
    places whichever tree it is in, so a mutant's build and the tree's of one
    process have one key."""

    def __init__(self, args, tree, rel, env):
        self.args, self.tree, self.rel, self.env = list(args), tree, rel, env
        self.own = tree == TREE
        self.directory = os.path.join(tree, rel)
        self.script = self.out = None
        self.flags = []     # the arguments the package's objects depend on
        self.modules = []   # (place in args, name, directory, its digest)
        at = 0
        while at < len(args):
            word, value = args[at], (args[at + 1:at + 2] or [None])[0]
            at += 1
            if word not in (SCRIPT, OUT_DIR, MODULE):
                self.flags.append(self.at_home(word))
                continue
            if value is None:
                raise StoreError(f"{word} names nothing")
            if word == SCRIPT:
                self.script = value
            elif word == OUT_DIR:
                self.out = value
            else:
                name, _, where = value.partition("=")
                self.modules.append((at, name, where, tree_digest(where)))
            at += 1
        if self.script is None or self.out is None:
            return
        with open(self.script) as f:
            self.script_text = self.at_home(f.read())
        # What the objects are made from, and what the image is.
        modules = [[name, known] for _at, name, _where, known in self.modules]
        self.objects_key = digest("objects", rel, self.flags, modules)
        self.key = digest("process", rel, self.flags, modules,
                          self.script_text, [[k, self.at_home(v)] for k, v in
                                             environment(env)])

    def at_home(self, text):
        """`text` with the places of this build's tree named as the tree's."""
        return text if self.own else text.replace(self.tree + os.sep,
                                                  TREE + os.sep)

    def kept(self):
        return self.script is not None and self.out is not None

    def name_modules(self, store):
        """Name each module's directory to Blade by its bytes: a copy of it
        in a place that says what is in it, for the image builder writes each
        process's into a directory of the process's own."""
        for at, name, where, known in self.modules:
            place = os.path.join(os.path.dirname(store.path), "modules", known)
            if not os.path.isdir(place):
                os.makedirs(os.path.dirname(place), exist_ok=True)
                store.publish(where, place)
            self.args[at] = f"{name}={place}"

    def moved(self, scratch):
        """The same process of the tree's own package, with its script and its
        output directory in `scratch`."""
        script = os.path.join(scratch, "process.ld")
        with open(script, "w") as f:
            f.write(self.script_text)
        args = [self.at_home(word) for word in self.args]
        args[args.index(SCRIPT) + 1] = script
        args[args.index(OUT_DIR) + 1] = os.path.join(scratch, "out")
        for at, name, where, _known in self.modules:
            args[at] = f"{name}={where}"
        return ProcessBuild(args, TREE, self.rel, {
            k: self.at_home(v) for k, v in self.env.items()})

    def run(self, blade, out=None):
        """Run Blade as the build asks, or into the directory `out`; returns
        its exit status and what it said. A build into `out` is one others are
        held to, so it takes nothing from Blade's own store of objects."""
        args, env = list(self.args), self.env
        if out is not None:
            args[args.index(OUT_DIR) + 1] = out
            env = {**env, BLADE_STORE_ENV: "off"}
        ran = subprocess.run([blade, *args], cwd=self.directory, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        return ran.returncode, ran.stdout


def packages(directory):
    """The packages the one in `directory` is made of, itself first:
    `[(directory, manifest)]`, by the `path` dependencies of the manifests, as
    Blade resolves them."""
    import tomllib
    found = {}
    todo = [os.path.normpath(directory)]
    while todo:
        where = todo.pop(0)
        if where in found:
            continue
        with open(os.path.join(where, "Saw.toml"), "rb") as f:
            found[where] = tomllib.load(f)
        for dep in found[where].get("dependencies", {}).values():
            if isinstance(dep, dict) and "path" in dep:
                todo.append(os.path.normpath(os.path.join(where,
                                                          dep["path"])))
    return list(found.items())


def target_of(build):
    """The triple a build is for, or "" when its command names none."""
    if "--target" not in build.flags:
        return ""
    return build.flags[build.flags.index("--target") + 1]


def native_places(build, tree=None):
    """Where the store keeps the C objects `build` may be lent, or the ones it
    would be in the tree `tree`: `{package: place}`. A build in a mutant's
    tree is lent its own package's alone."""
    tree = tree or build.tree
    directory = os.path.join(tree, build.rel)
    places = {}
    for where, manifest in packages(directory):
        own = where == directory
        if not own and tree != TREE:
            continue
        native = manifest.get("native", {})
        if any("c-sources" in table for table in
               (native, native.get(target_of(build), {}))
               if isinstance(table, dict)):
            name = manifest.get("package", {}).get("name", "")
            places[name] = digest("native", name, own,
                                  os.path.relpath(where, tree), build.flags,
                                  build.env.get("SOS_CLANG", ""))
    return places


def lend_native(store, places, out):
    """Give `out` a copy of its own of each package's objects the store has
    and it does not."""
    for name, place in places.items():
        mine = os.path.join(out, "native", name)
        if os.path.exists(mine) or not os.path.isdir(store.at("native",
                                                              place)):
            continue
        os.makedirs(os.path.dirname(mine), exist_ok=True)
        clone(store.at("native", place), mine)


def named_by_depfile(path):
    """The files a depfile names, its targets left out."""
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        text = f.read().replace("\\\n", " ")
    for line in text.splitlines():
        _target, _, rest = line.partition(":")
        yield from (word.replace("\0", " ") for word in
                    rest.replace("\\ ", "\0").split())


def named_by_inputs(path, places):
    """The files the `.inputs` Blade writes beside a C object or an archive
    names, below its first line: `<PACKAGE>/PATH` for one of a package, which
    `places` gives the directory of, and any other by its path. It is all an
    object taken from Blade's store has, and leaves the object's source out."""
    with open(path, encoding="utf-8", errors="surrogateescape") as f:
        lines = f.read().splitlines()[1:]
    for line in lines:
        package, inside, rest = line.partition(">/")
        if inside and package[:1] == "<":
            line = os.path.join(places[package[1:]], rest)
        yield line


def what_was_read(build):
    """What the tree's own `build` read of the tree, as paths in it: the
    directory of each package it is made of, whole, the C sources their
    manifests name, and every file its C compiles and its link say they read
    (Blade has the compiler and the linker write each a depfile, and keeps the
    list of an object it stored). The script's INCLUDEs are among the
    link's."""
    made_of = packages(build.directory)
    dirs = sorted(os.path.relpath(where, TREE) for where, _manifest in made_of)
    places = {manifest.get("package", {}).get("name", ""): where
              for where, manifest in made_of}
    target = target_of(build)
    named = []
    for where, manifest in made_of:
        native, sos = manifest.get("native", {}), manifest.get("sos", {})
        sources = []
        for table in (native, native.get(target, {})):
            sources += table.get("c-sources", [])
        for table in (sos, sos.get(target, {})):
            sources += table.get("native", "").split()
        for source in sources:
            named += glob.glob(os.path.join(where, source))
    for where, _dirs, names in os.walk(build.out):
        for name in names:
            path = os.path.join(where, name)
            if name.endswith(".d"):
                named += named_by_depfile(path)
            elif name.endswith(".inputs"):
                named += named_by_inputs(path, places)
    files = set()
    for path in named:
        path = os.path.normpath(os.path.join(build.directory, path))
        if path.startswith(TREE + os.sep):
            files.add(os.path.relpath(path, TREE))
    return {"dirs": dirs, "files": sorted(files)}


def reached(edits, read):
    """Whether one of the files `edits` is among what `read` says was read."""
    return any(edit in read["files"]
               or any(edit.startswith(d + os.sep) for d in read["dirs"])
               for edit in edits)


def seed(store, build, places):
    """Begin `build`'s output directory from the objects of an earlier build
    of the package, when the store has one: whether it did."""
    entry = store.read("seeds", build.objects_key)
    if entry is None:
        return False
    remove(build.out)
    os.makedirs(os.path.dirname(build.out), exist_ok=True)
    clone(store.at("builds", entry), build.out)
    lend_native(store, places, build.out)
    return True


def take(store, build):
    """Answer `build` with the files at the top of the output directory of the
    build the store holds of it: its image, its ELF, its Saw object and what
    Blade knows them by."""
    remove(build.out)
    os.makedirs(os.path.dirname(build.out), exist_ok=True)
    clone(store.at("builds", build.key), build.out)
    print("    note: the same build was made earlier in this run")


def keep_native(store, build, places):
    """Publish each package's C objects of `build` where the store has none."""
    for name, place in places.items():
        mine = os.path.join(build.out, "native", name)
        if os.path.isdir(mine) and \
                not os.path.isdir(store.at("native", place)):
            store.publish(mine, "native", place)


def keep(store, build, places):
    """Publish what the tree's own `build` made: the files at the top of its
    output directory, its C objects and what it read."""
    keep_native(store, build, places)
    store.point(json.dumps(what_was_read(build)), "reads", build.key)
    pending = store.at("tmp", uuid.uuid4().hex)
    os.mkdir(pending)
    for name in os.listdir(build.out):
        path = os.path.join(build.out, name)
        if os.path.isfile(path):
            clone(path, os.path.join(pending, name))
    try:
        os.rename(pending, store.at("builds", build.key))
    except OSError:
        remove(pending)
    store.point(build.key, "seeds", build.objects_key)


def image_of(out):
    """The bytes of the one image in a build's output directory."""
    images = [n for n in os.listdir(out) if n.endswith(".sosimg")]
    if len(images) != 1:
        raise StoreError(f"{out} holds the images {images}, not one")
    with open(os.path.join(out, images[0]), "rb") as f:
        return f.read()


def build_apart(store, blade, build, places, how):
    """The image `build` makes in a directory of its own with nothing in it,
    or, once a build has been held to C compiled from nothing, with that C
    lent. `how` says what is held to it."""
    apart = store.at("tmp", uuid.uuid4().hex)
    lend_native(store, {name: place for name, place in places.items()
                        if not store.first("held C", place)}, apart)
    try:
        status, said = build.run(blade, apart)
        if status != 0:
            raise StoreError(f"{build.rel} was {how}, and the build it is "
                             f"held to failed:\n{said}")
        if not any("Compiling " in line and "(sosimg" in line
                   for line in said.splitlines()):
            raise StoreError(f"{build.rel} was {how}, and Blade did not "
                             f"compile the build it is held to:\n{said}")
        return image_of(apart)
    finally:
        remove(apart)


def hold(build, image, how):
    """Hold the image `build` was answered with (`how` says how) to `image`,
    one made apart."""
    if image_of(build.out) != image:
        raise StoreError(f"{build.rel} was {how}, and its image is not the "
                         "one a build made apart makes: the store misses "
                         "something the build reads")


def make_own(store, blade, build):
    """Build a process of the tree where it is asked for, from the objects the
    store lends it, and publish what it made; returns Blade's exit status and
    what it said."""
    places = native_places(build)
    build.name_modules(store)
    seeded = seed(store, build, places)
    with contextlib.ExitStack() as held:
        if not seeded:
            # One build compiles a package's C and the rest wait for it. The
            # locks are taken in one order, whoever takes them.
            for place in sorted(places.values()):
                if not os.path.isdir(store.at("native", place)):
                    held.enter_context(store.lock(place))
            lend_native(store, places, build.out)
        status, said = build.run(blade)
        if status != 0:
            return status, said
        keep(store, build, places)
    if seeded and store.first("seeded", build.flags):
        how = "built from the objects of another build"
        hold(build, build_apart(store, blade, build, places, how), how)
    store.note("process", "from objects" if seeded else "built", build.rel)
    return 0, said


def answer_own(store, blade, build):
    """Answer a build of the tree's own process."""
    if not os.path.isdir(store.at("builds", build.key)):
        with store.lock(build.objects_key):
            if not os.path.isdir(store.at("builds", build.key)):
                return make_own(store, blade, build)
    take(store, build)
    # The directory is what a build leaves, C objects and all: a check of the
    # tree reads them there.
    places = native_places(build)
    lend_native(store, places, build.out)
    if store.first("taken", build.rel, build.flags):
        build.name_modules(store)
        how = "taken from an earlier build"
        hold(build, build_apart(store, blade, build, places, how), how)
    store.note("process", "taken", build.rel)
    return 0, ""


def make_for_mutant(store, blade, build):
    """Have the store hold the tree's own build of the process `build` is in a
    mutant's tree: whether it does. A process the tree cannot build is the
    mutant's to build."""
    if os.path.isdir(store.at("builds", build.key)):
        return True
    with store.lock(build.objects_key):
        if os.path.isdir(store.at("builds", build.key)):
            return True
        scratch = store.at("tmp", uuid.uuid4().hex)
        os.mkdir(scratch)
        try:
            own = build.moved(scratch)
            if own.key != build.key:
                raise StoreError(f"{build.rel} in a mutant's tree and in the "
                                 "tree have two keys")
            return make_own(store, blade, own)[0] == 0
        finally:
            remove(scratch)


def edits_of(tree):
    """The files a mutant's tree holds changed, as paths in it, which whoever
    made the tree wrote beside it."""
    try:
        with open(os.path.join(os.path.dirname(tree), "edits.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        raise StoreError(f"{tree} is a changed copy of the tree, and nothing "
                         "beside it says what was changed")


def archives_for(store, blade, build, edits):
    """The archives of C a build in a mutant's tree may be given in place of
    compiling them: `[(manifest, its text naming the archive, place)]`, one for
    each package it depends on that archives its C, depends on nothing and
    holds no edit. The tree's own build of the process makes the archive, of
    the same sources with the same flags. A manifest whose table is not laid
    out as the text expects is left as it is, and its C is compiled."""
    import tomllib
    places = native_places(build, TREE)
    target = target_of(build)
    found = []
    for where, manifest in packages(os.path.join(TREE, build.rel))[1:]:
        rel = os.path.relpath(where, TREE)
        name = manifest.get("package", {}).get("name", "")
        native = manifest.get("native", {}).get(target, {})
        if name not in places or native.get("archive") is not True or \
                manifest.get("dependencies") or \
                reached(edits, {"dirs": [rel], "files": []}):
            continue
        archive = store.at("native", places[name], "archive.a")
        if not os.path.isfile(archive) and not (
                make_for_mutant(store, blade, build)
                and os.path.isfile(archive)):
            continue
        with open(os.path.join(where, "Saw.toml"), encoding="utf-8") as f:
            text = f.read()
        given, sources = re.subn(r"^c-sources = \[.*?^\]$",
                                 lambda _m: f"archives = "
                                            f"[{json.dumps(archive)}]",
                                 text, flags=re.M | re.S)
        given, words = re.subn(r"^archive = true$", "", given, flags=re.M)
        now = tomllib.loads(given)["native"][target]
        if (sources, words) == (1, 1) and now["archives"] == [archive] and \
                "c-sources" not in now:
            found.append((os.path.join(build.tree, rel, "Saw.toml"), given,
                          places[name]))
    return found


def give_archives(store, blade, build, archives, how):
    """Name `archives` in the manifests of the mutant's tree `build` is in.
    The first build of a run given one is held to a build made before it was,
    which compiles the C: answers that build's image, or None."""
    held = None
    if any([store.first("held archive", place)
            for _path, _text, place in archives]):
        held = build_apart(store, blade, build, {}, how)
    for path, text, _place in archives:
        pending = f"{path}.{uuid.uuid4().hex}"
        with open(pending, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(pending, path)
    return held


def answer_mutant(store, blade, build):
    """Answer a build of a process in a mutant's tree. One that read none of
    the files the mutant changed is the tree's own; any other is built in the
    mutant's tree."""
    edits = edits_of(build.tree)
    made_of = {"dirs": [os.path.relpath(where, build.tree) for where, _manifest
                        in packages(build.directory)], "files": []}
    taken = (not reached(edits, made_of)
             and make_for_mutant(store, blade, build)
             and not reached(edits, json.loads(store.read("reads",
                                                          build.key))))
    if taken:
        take(store, build)
        store.note("process", "taken", build.rel)
        if not store.first("taken by a mutant", build.rel, build.flags):
            return 0, ""
    archives = archives_for(store, blade, build, edits)
    build.name_modules(store)
    # A manifest is changed only while nothing builds in the tree.
    with store.lock(digest("tree", build.tree)):
        how = "given C the tree's own build archived"
        held = give_archives(store, blade, build, archives, how)
        places = native_places(build)
        if taken:
            how = "taken from the tree's own build for a mutant"
            hold(build, build_apart(store, blade, build, places, how)
                 if held is None else held, how)
            return 0, ""
        lend_native(store, places, build.out)
        status, said = build.run(blade)
        if status == 0:
            keep_native(store, build, places)
            if held is not None:
                hold(build, held, how)
            store.note("process", "built for a mutant", build.rel)
        return status, said


def run_blade(blade, args):
    store = os.environ.get(STORE_ENV)
    place = package_place(os.getcwd())
    build = None
    if store and place and args[:1] == ["build"] and not refused():
        build = ProcessBuild(args, *place, dict(os.environ))
    if build is None or not build.kept():
        os.execv(blade, [blade, *args])
    store = Store(store)
    status, said = (answer_own if build.own else answer_mutant)(store, blade,
                                                                build)
    sys.stdout.write(said)
    return status


# ---------------------------------------------------------------------------
# Kernels
# ---------------------------------------------------------------------------

def kernel_key(sawc, args):
    """What the object a kernel compile makes is a function of, where it goes
    and the flags it is made with; None for a command that is not a kernel's
    compile."""
    if "--runtime-provider" not in args or args.count("-o") != 1:
        return None
    entry = args[0]
    if not entry.endswith(".saw"):
        return None
    output = args[args.index("-o") + 1]
    words = []
    at = 1
    while at < len(args):
        word = args[at]
        at += 1
        if word == "-o":
            at += 1
        elif word == MODULE:
            name, _, where = args[at].partition("=")
            words.append([name, tree_digest(where, ".saw")])
            at += 1
        else:
            words.append(word)
    return digest("kernel", sawc, words, os.path.basename(entry),
                  os.path.basename(output),
                  tree_digest(os.path.dirname(os.path.abspath(entry)),
                              ".saw"), environment(os.environ)), output, [
                                  w for w in words if isinstance(w, str)]


def run_sawc(sawc, args):
    store = os.environ.get(STORE_ENV)
    known = kernel_key(sawc, args) if store and args and not refused() else None
    if known is None:
        os.execv(sawc[0], [*sawc, *args])
    key, output, flags = known
    store = Store(store)
    kept = store.at("kernels", key)
    what = os.path.basename(args[0])
    with (contextlib.nullcontext() if os.path.exists(kept)
          else store.lock(key)):
        if not os.path.exists(kept):
            remove(output)
            sys.stdout.flush()
            status = subprocess.run([*sawc, *args]).returncode
            if status == 0:
                store.publish(output, "kernels", key)
                store.note("kernel", "built", what)
            return status
    remove(output)
    clone(kept, output)
    if store.first("kernel", what, flags):
        held = store.at("tmp", uuid.uuid4().hex)
        os.mkdir(held)
        apart = os.path.join(held, os.path.basename(output))
        again = list(args)
        again[again.index("-o") + 1] = apart
        made = subprocess.run([*sawc, *again], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        if made.returncode != 0:
            raise StoreError(f"{what} was taken from an earlier compile, and "
                             "the compile it is held to failed:\n"
                             f"{made.stdout}")
        with open(apart, "rb") as a, open(output, "rb") as b:
            if a.read() != b.read():
                raise StoreError(f"{what} was taken from an earlier compile, "
                                 "and its object is not the one a compile "
                                 "made apart makes: the store misses "
                                 "something the compile reads")
        remove(held)
    store.note("kernel", "taken", what)
    return 0


def main(argv):
    try:
        if argv[0] == "blade":
            return run_blade(argv[1], argv[2:])
        if argv[0] == "sawc":
            # sawc may be a command of several words; its arguments begin at
            # the entry.
            at = next((i for i, word in enumerate(argv)
                       if word.endswith(".saw")), 2)
            return run_sawc(argv[1:at], argv[at:])
    except StoreError as e:
        print(f"error: the build store: {e}")
        return 3
    print(f"buildstore: {argv[0]} is not one of its tools", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
