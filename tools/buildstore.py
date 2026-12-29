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
  asked for again is answered with the directory the first one left (`take`).
* A build that differs in anything is Blade's to make. Blade keeps the objects
  it compiles in a store of its own (in `BLADE_CACHE_DIR`), which knows each by
  all that goes into it, so a build that differs in its script alone, and one
  in another tree, is a link there. The first build of a kind compiles and the
  rest wait until Blade has its objects (`one_compiles`).
* A process in a mutant's copy of the tree is the tree's own when its build
  read none of the files the mutant changed: none in a package it is made of,
  by the manifests, and none a depfile of its compiles or its link names, or
  Blade's list of what an object from its store was made of (`what_was_read`).
  Any other is built in the mutant's tree.
* A kernel is a function of sawc's arguments (of its output the file's name
  alone, which the object holds), the entry and the Saw below its directory,
  and the Saw below each `--module-path` directory, all by their bytes, and the
  environment. A mutant's copy of the tree, whose kernel is the tree's, is
  given the tree's.

The store also keeps a list of what each process build read (`reads.log`, one
line for each build that was made, from `what_was_read`), which the runner
holds each case's builds to its key by (`buildkey.unnamed`). A build that is
taken has the line of the one it is.

A build takes its lock (`flock`, which ends with its holder) before it makes
what others may be waiting for, and publishes by renaming a finished copy into
place, so a build that is killed leaves nothing another would take. The store
is the run's own and is removed with it.

Some answers are held to a build made apart, in a directory of its own, which
must make the same bytes (`hold`):

* The first answer from an earlier build for each set of Blade's flags and of
  packages whose C the process shares, to one that compiles everything. It
  shows that the key names all a build reads, and that what Blade's store gave
  the run is what the tools make.
* The first answer to a mutant for each package, to a build in the mutant's
  tree, which may take its objects from Blade's store: Blade knows them by the
  mutant's files. It shows that `what_was_read` left nothing out.
* The first kernel answered for each set of sawc's flags, to a compile.
"""

import contextlib
import ctypes
import fcntl
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid

STORE_ENV = "SOS_BUILD_STORE"
# Blade's own store of objects, which outlives a run and serves every checkout:
# `off` compiles everything a build's output directory lacks.
BLADE_STORE_ENV = "BLADE_OBJECT_CACHE"
TREE = os.path.realpath(os.path.join(os.path.dirname(__file__), os.pardir))

# Variables no build reads: this program's own, and the image builder's name
# for the kernel entry, which it passes to sawc as an argument.
IGNORED_ENV = (STORE_ENV, "SOSIMAGE_KERNEL")

# Blade's words that name a file or a directory of the build's own, each
# followed by its value.
SCRIPT, OUT_DIR, MODULE = "--linker-script", "--out-dir", "--module-path"
# A std program's build gives Blade the file the builder wrote instead of a
# script: its script, its runtime package and the C of the floor are named in
# it, by paths from the file.
IMAGE = "--image"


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


def tree_digest(directory, suffix="", skip=()):
    """A digest of the files below `directory` whose name ends in `suffix`, by
    their places in it and their bytes. Blade's own directories are left out:
    no module lies in one. `skip` names entries of `directory` itself that are
    left out too."""
    found = hashlib.sha256()
    for where, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in (".build", ".blade"))
        if where == directory:
            dirs[:] = [d for d in dirs if d not in skip]
            files = [n for n in files if n not in skip]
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
    for part in ("builds", "reads", "kernels", "made", "held", "locks",
                 "tmp"):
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

    def note(self, tool, how, what, mutant=""):
        """Add a line to the store's log, which the runner's summary counts:
        what was asked for, how it was answered, the seconds it took and those
        of them it waited for another build, and the mutant whose tree asked.
        A build of the tree's own process that a mutant was the first to need
        has a line of its own, as the tree's, before the mutant's answer."""
        line = json.dumps([tool, how, what,
                           round(time.monotonic() - self.began, 3),
                           round(self.waited, 3), mutant]) + "\n"
        fd = os.open(self.at("log"), os.O_CREAT | os.O_APPEND | os.O_WRONLY,
                     0o644)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)


# ---------------------------------------------------------------------------
# Processes
# ---------------------------------------------------------------------------

READ_LOG = "reads.log"


def note_reads(store, build, mutant, read):
    """Add to the store's list of what builds read the line of this one: the
    package, the mutant whose tree it was made in (or ""), the triple and what
    `what_was_read` said. The runner holds each case's builds to its key by
    them."""
    line = json.dumps([build.rel, mutant, target_of(build), read]) + "\n"
    fd = os.open(store.at(READ_LOG), os.O_CREAT | os.O_APPEND | os.O_WRONLY,
                 0o644)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)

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
    # The packages the runner makes of the sawlang programs
    # (`.build/sawlang/SHARD/pkgs/NAME`) are the tree's own, whichever tree
    # they are made in: their files are written whole and only when they
    # change, and the key holds their bytes.
    made = rel[:2] == [".build", "sawlang"] and ".build" not in rel[2:]
    if not rel or rel[0] == os.pardir or (".build" in rel and not made):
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
        self.script = self.out = self.image = None
        self.target = self.made_in = ""
        self.runtime = None  # the directory of an image build's runtime
        self.floor = []      # the C files of the floor an image file names
        self.flags = []     # the arguments the package's objects depend on
        self.modules = []   # (place in args, name, directory, its digest)
        at = 0
        while at < len(args):
            word, value = args[at], (args[at + 1:at + 2] or [None])[0]
            at += 1
            if word not in (SCRIPT, OUT_DIR, MODULE, IMAGE):
                self.flags.append(self.at_home(word))
                continue
            if value is None:
                raise StoreError(f"{word} names nothing")
            if word == SCRIPT:
                self.script = value
            elif word == IMAGE:
                self.image = value
                self.script = self.read_image(value)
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
        # What the objects are made from, and what the image is. An image
        # file's bytes are part of both, and so is each package of the runtime
        # and each file of the floor it names, by theirs: nothing of them is
        # an argument.
        modules = [[name, known] for _at, name, _where, known in self.modules]
        if self.image is not None:
            modules.append(["image file", self.said])
            for where, _manifest in self.made_of()[1:]:
                modules.append([os.path.relpath(where, self.tree),
                                tree_digest(where)])
            for path in self.floor:
                with open(path, "rb") as f:
                    modules.append([self.place(path),
                                    hashlib.sha256(f.read()).hexdigest()])
        self.objects_key = digest("objects", rel, self.flags, modules)
        self.key = digest("process", rel, self.flags, modules,
                          self.script_text, [[k, self.at_home(v)] for k, v in
                                             environment(env)])

    def read_image(self, path):
        """Read the image file `path`, which names its linker script, its
        runtime and the C of the floor by paths from itself: answers the
        script's, and keeps the runtime's directory and the C's files."""
        import tomllib
        with open(path, "rb") as f:
            found = tomllib.load(f).get("sos", {})
        here = os.path.dirname(os.path.abspath(path))
        self.made_in, self.target = here, found.get("target", "")
        self.said = [[k, v] for k, v in sorted(found.items())
                     if k not in ("linker-script", "native", "runtime")]
        self.runtime = os.path.normpath(os.path.join(here, found["runtime"]))
        self.floor = [os.path.normpath(os.path.join(here, name))
                      for name in found.get("native", "").split()]
        return os.path.normpath(os.path.join(here, found["linker-script"]))

    def place(self, path):
        """`path` for the key: a file the builder made for this build by its
        name, any other by its place in the tree."""
        if os.path.dirname(path) == self.made_in:
            return os.path.basename(path)
        return os.path.relpath(path, self.tree)

    def made_of(self):
        """The packages the build is made of: the program's, and for an image
        build the runtime's after them, `[(directory, manifest)]`."""
        made = packages(self.directory)
        if self.runtime is not None:
            made += [one for one in packages(self.runtime)
                     if one[0] not in [m[0] for m in made]]
        return made

    def at_home(self, text):
        """`text` with the places of this build's tree named as the tree's."""
        return text if self.own else text.replace(self.tree + os.sep,
                                                  TREE + os.sep)

    def kept(self):
        return self.script is not None and self.out is not None

    def moved(self, scratch):
        """The same process of the tree's own package, with its script and its
        output directory in `scratch`."""
        script = os.path.join(scratch, "process.ld")
        with open(script, "w") as f:
            f.write(self.script_text)
        args = [self.at_home(word) for word in self.args]
        if self.image is not None:
            args[args.index(IMAGE) + 1] = self.moved_image(scratch)
        else:
            args[args.index(SCRIPT) + 1] = script
        args[args.index(OUT_DIR) + 1] = os.path.join(scratch, "out")
        for at, name, where, _known in self.modules:
            args[at] = f"{name}={where}"
        return ProcessBuild(args, TREE, self.rel, {
            k: self.at_home(v) for k, v in self.env.items()})

    def moved_file(self, path, scratch):
        """Where the moved build finds `path`: a copy in `scratch` of a file
        the builder made for this build, else the tree's own."""
        if os.path.dirname(path) != self.made_in:
            return self.at_home(path)
        return shutil.copy(path, os.path.join(scratch, os.path.basename(path)))

    def moved_image(self, scratch):
        """The image file as a copy in `scratch`, which names the script there
        and everything else where it was."""
        import tomllib
        with open(self.image, "rb") as f:
            found = tomllib.load(f)["sos"]
        here = os.path.dirname(os.path.abspath(self.image))
        lines = ["[sos]"]
        for key, value in found.items():
            if key == "linker-script":
                value = os.path.join(scratch, "process.ld")
            elif key == "runtime":
                value = self.at_home(os.path.normpath(os.path.join(here, value)))
            elif key == "native":
                value = " ".join(self.moved_file(
                    os.path.normpath(os.path.join(here, name)), scratch)
                                 for name in value.split())
            lines.append(f"{key} = {json.dumps(value)}")
        path = os.path.join(scratch, "process.image.toml")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def run(self, blade, out=None, compile_all=False):
        """Run Blade as the build asks, or into the directory `out`; returns
        its exit status and what it said. With `compile_all` the build takes
        nothing from Blade's own store of objects."""
        args, env = list(self.args), self.env
        if out is not None:
            args[args.index(OUT_DIR) + 1] = out
        if compile_all:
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
        return build.target
    return build.flags[build.flags.index("--target") + 1]


def shared_c(build):
    """The packages `build` depends on that hold C, by name: their C is
    compiled alike for every process of its flags that reaches them."""
    names = []
    for where, manifest in build.made_of():
        native = manifest.get("native", {})
        if where != build.directory and any(
                "c-sources" in table for table in
                (native, native.get(target_of(build), {}))):
            names.append(manifest["package"]["name"])
    return sorted(names)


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
        head, *lines = f.read().splitlines() or [""]
    if head != "inputs":
        raise StoreError(f"{path} is no list of what an object was made of: "
                         f"it begins {head!r}")
    for line in lines:
        package, inside, rest = line.partition(">/")
        if inside and package[:1] == "<":
            line = os.path.join(places[package[1:]], rest)
        yield line


def named_sources(where, manifest, target):
    """The C sources the manifest of the package in `where` names for the
    triple `target`, which may lie outside the package."""
    native, sos = manifest.get("native", {}), manifest.get("sos", {})
    sources, found = [], []
    for table in (native, native.get(target, {})):
        sources += table.get("c-sources", [])
    for table in (sos, sos.get(target, {})):
        sources += table.get("native", "").split()
    for source in sources:
        found += glob.glob(os.path.join(where, source))
    return found


def linked_places(base):
    """The places a build in the tree `base` reads that lie outside it and are
    named through its links, as `[(real path, name in the tree)]`: the sawlang
    checkout and the pinned files."""
    out = []
    for name in (".sawlang", ".espressif"):
        link = os.path.join(base, name)
        if os.path.exists(link):
            out.append((os.path.realpath(link), name))
    return out


def what_was_read(build):
    """What `build` read, as paths in the tree it was made in (the tree's own
    or a mutant's copy): the directory of each package it is made of, whole,
    the C sources their manifests name, and every file its C compiles and its
    link say they read (Blade has the compiler and the linker write each a
    depfile, and keeps the list of an object it stored). The script's INCLUDEs
    are among the link's. A file of the sawlang checkout or of the pinned
    files is named through the tree's links to them (`.sawlang/PATH`); any
    other file outside the tree is listed apart, by its path. C that nothing
    says the inputs of is refused."""
    base = build.tree
    made_of = build.made_of()
    dirs = sorted(os.path.relpath(where, base) for where, _manifest in made_of)
    places = {manifest.get("package", {}).get("name", ""): where
              for where, manifest in made_of}
    target = target_of(build)
    named = []
    for where, manifest in made_of:
        named += named_sources(where, manifest, target)
    native = os.path.join(build.out, "native")
    for where, _dirs, names in os.walk(build.out):
        for name in names:
            path = os.path.join(where, name)
            if name.endswith((".o", ".a")) and where.startswith(native) and \
                    not {f"{name}.d", f"{name}.inputs"} & set(names):
                raise StoreError(f"nothing says what {path} was made of")
            if name.endswith(".d"):
                named += named_by_depfile(path)
            elif name.endswith(".inputs"):
                named += named_by_inputs(path, places)
    files, outside = set(), set()
    linked = linked_places(base)
    for path in named:
        path = os.path.normpath(os.path.join(build.directory, path))
        if path.startswith(base + os.sep):
            files.add(os.path.relpath(path, base))
            continue
        if path.startswith(TREE + os.sep):
            # A mutant's build that reads a file of the tree it was copied
            # from.
            files.add(os.path.relpath(path, TREE))
            continue
        for real, name in linked:
            if path.startswith(real + os.sep):
                files.add(os.path.join(name, os.path.relpath(path, real)))
                break
        else:
            outside.add(path)
    return {"dirs": dirs, "files": sorted(files), "outside": sorted(outside)}


def reached(edits, read):
    """Whether one of the files `edits` is among what `read` says was read."""
    return any(edit in read["files"]
               or any(edit.startswith(d + os.sep) for d in read["dirs"])
               for edit in edits)


def take(store, build):
    """Answer `build` with the output directory of the build the store holds
    of it, whole: a check of the tree may read the C objects there."""
    remove(build.out)
    os.makedirs(os.path.dirname(build.out), exist_ok=True)
    clone(store.at("builds", build.key), build.out)
    print("    note: the same build was made earlier in this run")


def image_of(out):
    """The bytes of the one image in a build's output directory."""
    images = [n for n in os.listdir(out) if n.endswith(".sosimg")]
    if len(images) != 1:
        raise StoreError(f"{out} holds the images {images}, not one")
    with open(os.path.join(out, images[0]), "rb") as f:
        return f.read()


def compiled(said):
    """Whether Blade, which said `said`, compiled the process's Saw. It says
    another line for an object it had."""
    return any("Compiling " in line and "(sosimg" in line
               for line in said.splitlines())


def hold(store, blade, build, how, compile_all):
    """Hold the image `build` was answered with (`how` says how) to the one it
    makes in a directory of its own with nothing in it, by a build that
    compiles everything or, without `compile_all`, one that may take its
    objects from Blade's store."""
    apart = store.at("tmp", uuid.uuid4().hex)
    try:
        status, said = build.run(blade, apart, compile_all)
        if status != 0:
            raise StoreError(f"{build.rel} was {how}, and the build it is "
                             f"held to failed:\n{said}")
        if compile_all and not compiled(said):
            raise StoreError(f"{build.rel} was {how}, and Blade did not "
                             f"compile the build it is held to:\n{said}")
        if image_of(build.out) != image_of(apart):
            raise StoreError(f"{build.rel} was {how}, and its image is not "
                             "the one a build made apart makes: the store "
                             "misses something the build reads")
    finally:
        remove(apart)


@contextlib.contextmanager
def one_compiles(store, kinds):
    """Hold the lock of each of `kinds`, names of what a build compiles, that
    no build of this run has made yet. The holder says it has (`made/KIND`)
    before the block ends, so that the next to ask finds the objects in Blade's
    store and waits for nobody. The locks are taken in one order, whoever takes
    them."""
    with contextlib.ExitStack() as held:
        for kind in sorted(kinds):
            if store.read("made", kind) is None:
                lock = store.lock(kind)
                lock.__enter__()
                if store.read("made", kind) is None:
                    held.push(lock)
                else:
                    lock.__exit__(None, None, None)
        yield


def make_own(store, blade, build):
    """Build a process of the tree where it is asked for and publish what it
    made: its output directory and what it read; returns Blade's exit status
    and what it said."""
    kinds = [build.objects_key, *(digest("C", name, build.flags)
                                  for name in shared_c(build))]
    with one_compiles(store, kinds):
        status, said = build.run(blade)
        if status != 0:
            return status, said
        for kind in kinds:
            store.point("", "made", kind)
    read = what_was_read(build)
    store.point(json.dumps(read), "reads", build.key)
    note_reads(store, build, "", read)
    store.publish(build.out, "builds", build.key)
    store.note("process", "compiled" if compiled(said) else "linked",
               build.rel)
    return 0, said


def answer_own(store, blade, build):
    """Answer a build of the tree's own process."""
    if not os.path.isdir(store.at("builds", build.key)):
        with store.lock(build.key):
            if not os.path.isdir(store.at("builds", build.key)):
                return make_own(store, blade, build)
    take(store, build)
    if store.first("taken", build.flags, shared_c(build)):
        hold(store, blade, build, "taken from an earlier build", True)
    store.note("process", "taken", build.rel)
    return 0, ""


def make_for_mutant(store, blade, build):
    """Have the store hold the tree's own build of the process `build` is in a
    mutant's tree: whether it does. A process the tree cannot build is the
    mutant's to build."""
    if os.path.isdir(store.at("builds", build.key)):
        return True
    with store.lock(build.key):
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


def answer_mutant(store, blade, build):
    """Answer a build of a process in a mutant's tree. One that read none of
    the files the mutant changed is the tree's own; any other is built in the
    mutant's tree."""
    edits = edits_of(build.tree)
    mutant = os.path.basename(os.path.dirname(build.tree))
    made_of = {"dirs": [os.path.relpath(where, build.tree) for where, _manifest
                        in build.made_of()],
               "files": [os.path.relpath(f, build.tree) for f in build.floor
                         if os.path.dirname(f) != build.made_in]}
    if (not reached(edits, made_of) and make_for_mutant(store, blade, build)
            and not reached(edits, json.loads(store.read("reads",
                                                         build.key)))):
        take(store, build)
        if store.first("taken by a mutant", build.rel, build.flags):
            hold(store, blade, build,
                 "taken from the tree's own build for a mutant", False)
        store.note("process", "taken", build.rel, mutant)
        return 0, ""
    status, said = build.run(blade)
    if status == 0:
        note_reads(store, build, mutant, what_was_read(build))
        store.note("process", ("compiled" if compiled(said) else "linked")
                   + " for a mutant", build.rel, mutant)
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
                store.note("kernel", "compiled", what)
            return status
    remove(output)
    clone(kept, output)
    if store.first("kernel", flags):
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
