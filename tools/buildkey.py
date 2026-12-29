"""The key of a build's inputs: one digest of everything that decides the
bytes of the image a case is given, made before any of the case is built, in
the parts a run can say a change is in.

The parts, each a digest of what is named by its bytes:

* `row`: the case as the run holds it (`verdicts.plain`);
* `profile`: the profile's table and the profile description the builder is
  given, its tools' places left out;
* `packages`: each process of the case with the role it is built as and the
  directory of every package it is made of, whole, by the manifests' `path`
  dependencies (`buildstore.packages`), and of the C and the headers they name
  beside it (`named_headers`);
* `image`: a described image's description and each file and package it names,
  and the files a case gives as build inputs;
* `kernel`: `WHOLE`, the directories of the profile's HAL, runtime and modules
  and of the kernel's entry, and the files the case links beside it;
* `tools`: the compiler, the linker, the object dumper and sawc by their
  digests (`verdicts.Tools`), the clang and the archive tools that sawc
  itself runs for the target, which it names and which may be others, the image
  builder's sources and the sawlang checkout's (`SAWLANG`);
* `espressif`: the pin of Espressif's files, for a case that reads them;
* `env`: the environment of the build, less what is no input of it;
* `code`: the runner's files that build, check and judge, whole.

Every path is a path in the tree, written from its root, so that two checkouts
of one content have one key. What cannot be told (a path outside the tree, a
directory that is not there) is `Refused`, by name, and the case is built as
it is without a key.

`Built.scope` names the directories and files the key holds. A build that
reads a file in none of them has an input the key does not name
(`unnamed`).
"""

import os
import re
import threading
import tomllib

import buildstore
import verdicts

PARTS = ("row", "profile", "packages", "image", "kernel", "tools",
         "espressif", "env", "code")

# The directories of the tree every build reads, whole.
WHOLE = ("kernel", "rt/common", "rt/common_c", "rt/main", "root")
# The directories of the sawlang checkout a build reads, as the tree's
# `.sawlang` link has them; its compiler is a tool of its own.
SAWLANG = ("std", "libs", "runtime", "blade", "bin")
# The image builder's sources, and what of its directory is no input of a
# build: its own tests.
BUILDER = "tools/sosimage"
BUILDER_OWN = ("tests", "mutants.toml")
# What a package built as an ordinary Saw program (`std = true`) is made over
# beside itself: the runtime package, and the board's script and the C of the
# floor, which its image file names.
STD_RUNTIME = "rt/stdport"
STD_FLOOR = ("hal/arm64/user/user.ld", "hal/arm64/user/syscall.c",
             "rt/common_c/support.c")
# The pin of the files the radio links.
PIN = "espressif.pin"
PINNED = ".espressif"


class Refused(Exception):
    """A build whose inputs cannot all be told."""


class Digests:
    """The digests of the tree's directories and files below `root`, each made
    once: the tree does not change within a run."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.seen = {}
        self.lock = threading.RLock()

    def rel(self, path):
        """`path` as a path in the tree."""
        path = os.path.normpath(os.path.join(self.root, path))
        if path != self.root and not path.startswith(self.root + os.sep):
            raise Refused(f"{path} is outside the tree")
        return os.path.relpath(path, self.root)

    def _digest(self, kind, rel, make):
        rel = self.rel(rel)
        with self.lock:
            found = self.seen.get((kind, rel))
            if found is None:
                path = os.path.join(self.root, rel)
                if not (os.path.isdir(path) if kind.startswith("dir")
                        else os.path.isfile(path)):
                    raise Refused(f"{rel} is no {kind} of the tree")
                found = self.seen[(kind, rel)] = make(path)
            return found

    def memo(self, key, make):
        """What `make()` answers, made once for `key`."""
        with self.lock:
            if key not in self.seen:
                self.seen[key] = make()
            return self.seen[key]

    def external(self, path):
        """The digest of the directory `path` outside the tree, which a tool
        reads (a compiler's headers)."""
        path = os.path.realpath(path)
        with self.lock:
            if ("outside", path) not in self.seen:
                if not os.path.isdir(path):
                    raise Refused(f"{path} is no directory")
                self.seen[("outside", path)] = buildstore.tree_digest(path)
            return self.seen[("outside", path)]

    def tree(self, rel, skip=()):
        """The digest of the directory `rel`, less the entries `skip` names
        of it."""
        if not skip:
            return self._digest("dir", rel, buildstore.tree_digest)
        return self._digest(f"dir without {sorted(skip)}", rel,
                            lambda path: buildstore.tree_digest(path, "",
                                                                skip))

    def file(self, rel):
        return self._digest("file", rel, verdicts.file_digest)


class Built:
    """A build's key: `parts` by name, `made_of` the words that say what the
    case is made of, the directories and files the parts hold, and the
    packages that are its processes."""

    def __init__(self, parts, made_of, dirs, files, processes, outside=()):
        self.parts, self.made_of = parts, made_of
        self.outside = sorted(os.path.realpath(p) for p in outside)
        self.dirs, self.files = frozenset(dirs), frozenset(files)
        self.processes = sorted(set(processes))
        self.held = {}          # a directory -> whether one of `dirs` has it

    def covers_outside(self, path):
        path = os.path.realpath(path)
        return any(path.startswith(d + os.sep) for d in self.outside)

    def covers(self, rel):
        """Whether `rel` is a file or a directory the key holds, or lies in
        one."""
        if rel in self.files or rel in self.dirs:
            return True
        above = os.path.dirname(rel)
        if above not in self.held:
            self.held[above] = bool(above) and self.covers(above)
        return self.held[above]


def description_names(path, root):
    """What the hand-written image description `path` names that is a file or
    a directory of the tree, and the packages it says: `(packages, others)`,
    each a path in the tree. A package is `sawos:` and the path of a directory
    with a `Saw.toml` (any other `sawos:` path is a file or a directory), and
    the stock root is `root/`; any other string that is a path of the tree,
    from its root or from the description's directory, is a file the image is
    built from. A string that is none is no input."""
    with open(path, "rb") as f:
        found = tomllib.load(f)
    here = os.path.dirname(os.path.abspath(path))
    packages, others = [], []

    def walk(value, here):
        if isinstance(value, dict):
            if value.get("std") is True and "package" in value:
                # An archive's std program is built over the runtime and the
                # board's user files, which no manifest of the program names.
                packages.append(STD_RUNTIME)
                others.extend(STD_FLOOR)
            for v in value.values():
                walk(v, here)
        elif isinstance(value, list):
            for v in value:
                walk(v, here)
        elif isinstance(value, str) and value and len(value) < 400 \
                and "\n" not in value:
            if value.startswith("sawos:"):
                rel = value[len("sawos:"):]
                where = os.path.join(root, rel)
                if os.path.exists(where) and not os.path.isfile(
                        os.path.join(where, "Saw.toml")):
                    others.append(rel)      # an archive's file, say
                else:
                    packages.append(rel)
            elif value == "stock":
                packages.append("root")
            else:
                for base in (root, here):
                    where = os.path.normpath(os.path.join(base, value))
                    if where.startswith(root + os.sep) and \
                            os.path.exists(where):
                        others.append(os.path.relpath(where, root))
    walk(found, here)
    # An image that extends a base is made of the base's processes, pools and
    # archive too: its description is read with the base's.
    base = found.get("image", {}).get("extends")
    if isinstance(base, str):
        where = os.path.normpath(os.path.join(
            root, base[len("sawos:"):] if base.startswith("sawos:") else base))
        if os.path.isfile(where):
            with open(where, "rb") as f:
                walk(tomllib.load(f), os.path.dirname(where))
    return sorted(set(packages)), sorted(set(others))


def is_whole(rel):
    """Whether the path `rel` of the tree lies in a directory of `WHOLE`."""
    return any(rel == held or rel.startswith(f"{held}/") for held in WHOLE)


def named_headers(where, manifest, triple):
    """Where the C of the package in `where` finds its headers by its manifest
    for `triple`, which may lie outside the package: the directories of
    `include-dirs` and of the flags that name one, and each file a C flag
    `-include` puts ahead of a source, as `(directories, files)`."""
    native = manifest.get("native", {})
    dirs, files = [], []
    for table in (native, native.get(triple, {})):
        dirs += [os.path.join(where, name)
                 for name in table.get("include-dirs", [])]
        flags = table.get("c-flags", [])
        files += [os.path.join(where, name) for flag, name in
                  zip(flags, flags[1:]) if flag == "-include"]
        for i, flag in enumerate(flags):
            for named in ("-I", "-iquote", "-isystem", "-idirafter"):
                if flag == named and i + 1 < len(flags):
                    dirs.append(os.path.join(where, flags[i + 1]))
                elif flag.startswith(named) and flag != named:
                    dirs.append(os.path.join(where, flag[len(named):]))
    return dirs, files


INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*["<]([^">]+)[">]'
                     r'|__has_include[ \t]*\([ \t]*["<]([^">]+)[">]', re.M)
# A linker script's own.
SCRIPT_INCLUDE = re.compile(r'^[ \t]*INCLUDE[ \t]+"?([^\s"]+)', re.M)
# What brings in a file that `INCLUDE` does not name: the assembler's two, which
# no depfile lists either, a name made by a macro, and the rarer directives.
UNTOLD = re.compile(
    r'\.incbin\b|\.include\b|__has_embed\b|__has_include_next\b'
    r'|^[ \t]*(?:#|%:)[ \t]*(?:embed|import|include_next)\b'
    r'|^[ \t]*%:[ \t]*include\b|^[ \t]*#[ \t]*/\*.*\binclude\b'
    r'|^[ \t]*#[ \t]*include[ \t]+[^"<\s]', re.M)


def brings_in(text):
    """Whether a line of `text`, C, the assembler's or a linker script's, brings
    in another file."""
    return bool(INCLUDE.search(text) or UNTOLD.search(text)
                or SCRIPT_INCLUDE.search(text))


def _closure(d, rel, search):
    """`_follow`, made once for each file and `search`: many packages name the
    same C."""
    return d.memo(("closure", rel, tuple(search)),
                  lambda: _follow(d, rel, search))


def _follow(d, rel, search):
    """The files that the C file `rel` of the tree may read through
    `#include`: for each name it includes, the file in every place the compiler
    looks (the including file's directory, then each directory of `search`)
    that has one, not only the first, so that a file added ahead of the one
    used changes the key. A name that is found nowhere in the tree is the
    compiler's. Files found are followed in turn, the pinned ones apart.
    This reads the text, whatever the file is called, and not what the
    preprocessor would take, so it names more than a build reads. A build that
    read what it did not name fails `unnamed`, if a depfile lists it. A file that brings in another in a way this does not
    follow (`UNTOLD`) is refused, so that its cases are always built."""
    files, todo, seen = set(), [rel], set()
    while todo:
        at = todo.pop()
        if at in seen:
            continue
        seen.add(at)
        path = os.path.join(d.root, at)
        if at.startswith(PINNED + "/") or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        untold = UNTOLD.search(text)
        if untold:
            raise Refused(f"{at} brings in a file by "
                          f"`{untold.group(0).strip()}`")
        names = sorted({a or b for a, b in INCLUDE.findall(text)})
        for name in names:
            for where in [os.path.dirname(at), *search]:
                try:
                    cand = d.rel(os.path.join(where, name))
                except Refused:
                    continue
                if os.path.isfile(os.path.join(d.root, cand)):
                    files.add(cand)
                    todo.append(cand)
    return files


def _script(d, where, name):
    """The linker script `name` of the package in `where` and each it INCLUDEs,
    by the script's directory and the package's, as paths of the tree."""
    found, todo = [], [os.path.join(where, name)]
    while todo:
        path = todo.pop()
        rel = d.rel(path)
        if rel in found or not os.path.isfile(os.path.join(d.root, rel)):
            continue
        found.append(rel)
        if rel.startswith(PINNED + "/"):
            continue
        with open(os.path.join(d.root, rel), encoding="utf-8",
                  errors="replace") as f:
            for other in SCRIPT_INCLUDE.findall(f.read()):
                for base in (os.path.dirname(rel), where):
                    try:
                        todo.append(d.rel(os.path.join(base, other)))
                    except Refused:
                        continue
    return found


def _package(d, pkg, triple):
    """Each package `pkg` is made of, whole, and what its manifests name for
    `triple` that lies beside them, the C and where it finds its headers:
    `(found, directories, files)`. A C source or a linker script beside a
    package is held by itself and what it includes (`_closure`, `_script`), not
    by its directory; so is what lies beside a package and is included by a
    source in it."""
    try:
        made = buildstore.packages(os.path.join(d.root, pkg))
    except OSError as e:
        raise Refused(f"the package {pkg} cannot be read ({e})")
    found, dirs, files = [], set(), set()
    for where, _manifest in made:
        rel = d.rel(where)
        dirs.add(rel)
        found.append([rel, d.tree(rel)])

    def beside(rel):
        """Hold the file `rel`, unless a directory that is held has it."""
        if rel.startswith(PINNED + "/"):
            found.append([PINNED, None])        # the pin holds them
        elif rel not in files and not any(rel.startswith(f"{held}/")
                                          for held in dirs):
            files.add(rel)
            found.append([rel, d.file(rel)])

    for where, manifest in made:
        headers, ahead = named_headers(where, manifest, triple)
        search = [d.rel(h) for h in headers if not d.rel(h).startswith(PINNED)]
        for source in buildstore.named_sources(where, manifest, triple):
            rel = d.rel(source)
            beside(rel)
            if not rel.startswith(PINNED + "/"):
                for more in sorted(_closure(d, rel, search)):
                    beside(more)
        sos = manifest.get("sos", {})
        for table in (sos, sos.get(triple, {})):
            if table.get("linker-script"):
                for rel in _script(d, where, table["linker-script"]):
                    beside(rel)
        for path in headers:
            rel = d.rel(path)
            if rel.startswith(PINNED + "/"):
                found.append([PINNED, None])
            elif not any(rel == p or rel.startswith(p + "/") for p in dirs):
                dirs.add(rel)
                found.append([rel, d.tree(rel)])
        for path in ahead:
            rel = d.rel(path)
            files.add(rel)
            found.append([rel, d.file(rel)])
    return found, dirs, files


def make(d, spec):
    """The key of the build `spec` describes, with `d` the tree's digests.

    `spec` holds `row`, `profile`, `env` and `tools` (plain values, the
    tools' digests by name), `processes` (`[(role, package)]`), `inputs` (the
    files a case gives its children), `description` (a hand-written image's,
    or None), `dirs` and `files` (what the kernel is made of besides
    `WHOLE`), `outside` (the directories outside the tree that the tools
    read, absolute), `code` (the runner's files that build), `sawlang` (whether
    the sawlang checkout is read), `triple` (the processes') and
    `espressif`."""
    dirs, files, made_of = set(WHOLE), set(), []

    def whole(rel):
        dirs.add(d.rel(rel))
        return [d.rel(rel), d.tree(rel)]

    def one(rel):
        files.add(d.rel(rel))
        return [d.rel(rel), d.file(rel)]

    def package(pkg):
        found, more_dirs, more_files = d.memo(
            ("package", d.rel(pkg), spec["triple"]),
            lambda: _package(d, d.rel(pkg), spec["triple"]))
        if [PINNED, None] in found and not spec.get("espressif"):
            raise Refused(f"{pkg} is made of Espressif's files, and the case "
                          "does not say it needs them")
        dirs.update(more_dirs)
        files.update(more_files)
        return found

    packages, processes = [], []
    for role, pkg in spec["processes"]:
        packages.append([role, d.rel(pkg), package(pkg)])
        made_of.append(f"{d.rel(pkg)} as {role}")
        processes.append(d.rel(pkg))
    image = None
    if spec.get("description") is not None:
        stated, others = d.memo(
            ("description", spec["description"]),
            lambda: description_names(
                os.path.join(d.root, spec["description"]), d.root))
        made_of.append(f"the image {d.rel(spec['description'])}")
        found = []
        for pkg in stated:
            processes.append(d.rel(pkg))
            found.append([d.rel(pkg), package(pkg)])
            made_of.append(f"{d.rel(pkg)} in it")
        listed = []
        for rel in others:
            path = os.path.join(d.root, rel)
            listed.append(whole(rel) if os.path.isdir(path) else one(rel))
        image = [one(spec["description"]), found, listed]
    given = [one(path) for path in spec.get("inputs", ())]
    kernel = [whole(rel) for rel in WHOLE]
    kernel += [whole(rel) for rel in sorted(set(spec.get("dirs", ())))]
    kernel += [one(rel) for rel in sorted(set(spec.get("files", ())))]
    builder = d.rel(BUILDER)
    for name in sorted(os.listdir(os.path.join(d.root, builder))):
        if name not in (*BUILDER_OWN, ".build", ".blade"):
            dirs.add(f"{builder}/{name}")
    tools = [spec["tools"], [builder, d.tree(builder, BUILDER_OWN)],
             [[os.path.basename(p), d.external(p)]
              for p in spec.get("outside", ())]]
    if spec.get("sawlang"):
        tools.append([whole(f".sawlang/{name}") for name in SAWLANG])
    pin = None
    if spec.get("espressif"):
        dirs.add(PINNED)
        pin = one(PIN)
    code = [one(rel) for rel in spec["code"]]
    parts = {"row": spec["row"], "profile": spec["profile"],
             "packages": packages, "image": [image, given],
             "kernel": kernel, "tools": tools, "espressif": pin,
             "env": spec["env"], "code": code}
    return Built({name: verdicts.digest(value)
                  for name, value in parts.items()}, made_of, dirs, files,
                 processes, spec.get("outside", ()))


def unnamed(read, built):
    """The files `read`, what `buildstore.what_was_read` said of one build,
    that the key `built` does not name, the directories of packages it
    names that the key does not, and what it read outside the tree that lies
    in none of the directories of tools the key names. A file below `.build`
    is what a build made (a script, an object) from inputs the key names, and
    is no input."""
    return ([f for f in read["files"]
             if not built.covers(f) and not f.startswith(".build/")]
            + [d for d in read["dirs"] if not built.covers(d)]
            + [f for f in read.get("outside", ())
               if not built.covers_outside(f)])
