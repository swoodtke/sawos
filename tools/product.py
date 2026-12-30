#!/usr/bin/env python3
"""Products: a repository of its own whose images build and boot against
this tree.

    python3 tools/product.py new DIR
        makes a product in DIR, a directory that must not exist yet: a copy
        of `templates/product/` without its Blade locks or build state
        (`copy_template`), and a `sawos.pin` naming this tree's commit,
        `git rev-parse HEAD`. A tree that is not a git checkout is refused,
        since there is no commit to pin.

    python3 tools/product.py COMMAND PRODUCT [IMAGE...]
        what a product's `tools/sawos.py` runs, through the product's
        `.sawos` link to this tree, for the product at PRODUCT. An IMAGE is
        the name of a description in PRODUCT/images/ without its `.toml`, and
        no IMAGE is every one there:

        build [IMAGE...]  builds each image with `sosimage build` into
                          PRODUCT/build/IMAGE/
        run IMAGE         builds the image and boots it under its board's
                          emulator with the terminal attached and no
                          deadline; exits with the kernel's status, which is
                          the emulator's, or on a board whose kernel stops the
                          machine with PSCI the number its last console line
                          says
        test [IMAGE...]   builds each image, boots it with the harness's
                          deadline, prints its console, then
                          `test IMAGE: passed` when the kernel exited with 0
                          or `test IMAGE: failed (WHY)`; exits with 0 when
                          every image passed
        flash IMAGE       builds the image as a board image with
                          `sosimage flash` into PRODUCT/build/IMAGE.board/,
                          and prints its SHA-256, its board and the command
                          that writes it to a part, which it does not run;
                          a board with no flash is refused

Everything is reached through this file's own directory, so a product's
build names this tree only through its `.sawos` link. The sawlang toolchain
is resolved as the gate resolves it, by `tools/toolchain.py` from this
tree's `sawlang.pin`. Blade and the image builder are built as the gate
builds them (`sos_runner`), Blade into PRODUCT/build/host/ and the builder
in place in `tools/sosimage/`; `.sawlang` is written at this tree's top. A
board's profile and its native objects are written into
PRODUCT/build/<profile>/.

An image's board is read from its `[image] board`, or from its base's when
it extends one (`[image] extends`, a description of the tree's `images/` or
of the product's own, `docs/formats.md`), and is built for when it
is one of the gate's profiles (`sos_runner.ARCHES`), the ESP32-S3
(`sos_runner.ESP32S3_ARCH`) or the ESP32 (`sos_runner.ESP32_ARCH`), each of
the last two with Espressif's tools; any other is refused, naming the board.
An Xtensa board's profile is written at its default build keys
(`sos_runner.ESP32S3_PRODUCT_KEYS`, `sos_runner.ESP32_DEFAULT_KEYS` for the
ESP32; the clock of each is the 80 MHz PLL), and for every
command `sosimage build`
and `flash` compile an image's kernel at each key its `[keys]` states
instead, refusing a key or a value the board's `board.toml` does not list;
its `hot` key has no module, and the profile carries its value to the link,
where the board's `[hot]` default stands for an image that states none.

An image may include parts (`[archive] include`, `docs/formats.md`), files of
archive entries that belong to the product or to another one; the other
products a path names (`NAME:PATH`) are the `products.toml` at the product's
root. Before an image is built the products its paths reach are made at
`PRODUCT/.products/NAME` (`make_products`): a copy of the commit `products.toml`
names, fetched once into a cache by its sha (`SAWOS_PRODUCTS_CACHE`, else
beside sawos's), or the checkout `NAME_ROOT` (upper case, `-` as `_`) names. The
image builder says which products are reached (`sosimage products`), so one
reader of the includes, the builder's, decides.

A refusal prints `error: ` and its reason on standard error and exits 1; what
the image builder said before it, the lines that say where each input came
from, stands ahead of that line without the word (`refusal_text`). A command
line this file does not take exits 2.

`sawos_lines(PACKAGE)` is the check of an ordinary package, one a Mac builds
with nothing of this system in it (`templates/product/box`): the lines of it
that say anything of sawos.
"""

import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

TOOLS = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOLS)
TEMPLATE = os.path.join(REPO_ROOT, "templates", "product")

COMMANDS = ("build", "run", "test", "flash")

# The commands that take exactly one image.
ONE_IMAGE = ("run", "flash")

USAGE = ("usage: python3 tools/product.py new DIR\n"
         "       python3 tools/product.py build|run|test|flash PRODUCT "
         "[IMAGE...]")

PIN_FILE = "sawos.pin"

# What a copy of the template leaves behind: Blade's locks, which hold the
# hash of a manifest as it was where it was built; build outputs; and the
# link a product's `tools/sawos.py` keeps.
LEFT_BEHIND = ("Saw.lock", ".build", "build", ".sawos", ".products",
               "__pycache__")


class Refusal(Exception):
    """A product command refused, with the reason."""


def head_commit():
    """This tree's commit. The search stops at the tree's own top, so a tree
    that is not a checkout is never answered by a repository around it."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    top = os.path.realpath(REPO_ROOT)
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(top)
    try:
        r = subprocess.run(["git", "-C", REPO_ROOT, "rev-parse", "HEAD"],
                           capture_output=True, text=True, env=env)
    except OSError as e:
        raise Refusal(f"cannot read this tree's commit to pin: {e}")
    if r.returncode != 0:
        raise Refusal(f"cannot read this tree's commit to pin: {REPO_ROOT} "
                      f"is not a git checkout (git rev-parse HEAD: "
                      f"{(r.stdout + r.stderr).strip()})")
    return r.stdout.strip()


def copy_template(source, dest):
    """Copy the product template `source` to `dest`, leaving behind what
    `LEFT_BEHIND` names wherever it is."""
    shutil.copytree(source, dest, symlinks=True,
                    ignore=shutil.ignore_patterns(*LEFT_BEHIND))


def new(dest):
    dest = os.path.abspath(dest)
    if os.path.lexists(dest):
        raise Refusal(f"{dest} exists; a product is made in a new directory")
    sha = head_commit()
    copy_template(TEMPLATE, dest)
    with open(os.path.join(dest, PIN_FILE), "w") as f:
        f.write("# The sawos commit this product builds against: "
                "tools/sawos.py fetches it,\n"
                "# unless SAWOS_ROOT names a tree.\n"
                f"sha = \"{sha}\"\n")
    print(f"made the product {dest}, pinned to sawos {sha}")


# What an ordinary package, one a Mac builds with `blade build`, may not have
# in it: a module of this system's runtime (every one's name begins with
# `sos`), a foreign function, and a manifest table or key that makes a package
# a process of an image.
SOS_IMPORT = re.compile(r"(?:^|;)\s*(?:public\s+)?import\s+sos\w*\b")
FOREIGN = re.compile(r"\bextern\b|@export\b")
PROCESS_KEYS = ("native", "runtime")


def sawos_lines(package):
    """The lines of the package in the directory `package` that say anything
    of this system, as `FILE:LINE: WHY`, none for an ordinary package: any line
    that holds the word `sawos` (a path into the tree is one), an `import` of a
    module whose name begins with `sos`, an `extern` or `@export`, and in
    `Saw.toml` an `[sos]` table, a `native` or `runtime` key or a dependency
    by a path that leaves the package. What is left is a package that
    `blade build` and `blade test` make on a Mac with nothing of ours."""
    found = []
    for folder, dirs, files in os.walk(package):
        dirs[:] = [d for d in dirs if d not in (".build", "build", ".blade")]
        for name in sorted(files):
            if not name.endswith((".saw", ".toml")):
                continue
            path = os.path.join(folder, name)
            shown = os.path.relpath(path, package)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            for n, line in enumerate(text.splitlines(), 1):
                if "sawos" in line.lower():
                    found.append(f"{shown}:{n}: names sawos")
                if name.endswith(".saw"):
                    if SOS_IMPORT.search(line):
                        found.append(f"{shown}:{n}: imports a module of the "
                                     "system's runtime")
                    if FOREIGN.search(line):
                        found.append(f"{shown}:{n}: declares a foreign name")
            if name == "Saw.toml":
                try:
                    manifest = tomllib.loads(text)
                except tomllib.TOMLDecodeError as e:
                    found.append(f"{shown}: unreadable ({e})")
                    continue
                if "sos" in manifest:
                    found.append(f"{shown}: has an [sos] table")
                for key in PROCESS_KEYS:
                    if key in manifest.get("package", {}) or key in manifest:
                        found.append(f"{shown}: has a `{key}` key")
                for kind in ("dependencies", "dev-dependencies"):
                    for dep, how in manifest.get(kind, {}).items():
                        where = how.get("path", "") if isinstance(how, dict) \
                            else ""
                        leaves = os.path.normpath(where).split(os.sep)[0] == ".."
                        if leaves or os.path.isabs(where):
                            found.append(f"{shown}: depends on {dep} by a "
                                         f"path outside the package ({where})")
    return found


def refusal_text(message):
    """A refusal as it is printed: `error: ` and the reason. What the image
    builder printed before its own refusal (the lines that say where each input
    came from) is no error, and stands ahead of the one line that is."""
    if message.startswith("error: "):
        message = message[len("error: "):]
    notes, found, reason = message.rpartition("\nerror: ")
    if not found:
        return f"error: {message}"
    return f"{notes}\nerror: {reason}"


LANG_PIN = "sawlang.pin"


def read_lang_pin(path):
    """The `version` and `sha` of the sawlang pin at `path`, as strings."""
    found = {}
    with open(path) as f:
        for raw in f:
            line = raw.split("#", 1)[0].strip()
            key, eq, value = line.partition("=")
            if eq and len(value.strip()) >= 2:
                found[key.strip()] = value.strip()[1:-1]
    return found.get("version", "?"), found.get("sha", "?")


def check_lang_pin(product, name=None):
    """Refuses a product whose own `sawlang.pin` names another release than
    this tree's. A product that depends on a library of the toolchain by a
    path (`regex = { path = ".toolchain/libs/regex" }`) has its program built
    by this tree's compiler and over this tree's std, against the library of
    the release its own pin names; two releases are two sets of sources that
    were never compiled together. `name` is the product's, when it is one an
    image uses and not the image's own."""
    own = os.path.join(product, LANG_PIN)
    if not os.path.isfile(own):
        return
    mine, theirs = read_lang_pin(own), read_lang_pin(
        os.path.join(REPO_ROOT, LANG_PIN))
    if mine[1] != theirs[1]:
        whose = f"the product {name}'s " if name else ""
        mend = (f"name a commit of {name} that pins {theirs[0]}" if name else
                f"`cp .sawos/{LANG_PIN} {LANG_PIN}` and make `.toolchain` "
                "again")
        raise Refusal(
            f"{whose}{own} pins sawlang {mine[0]} ({mine[1]}), and the sawos "
            f"tree builds with sawlang {theirs[0]} ({theirs[1]}): {mend}, "
            f"or pin a sawos commit built with {mine[0]}")


PRODUCTS_FILE = "products.toml"
PRODUCTS_DIR = ".products"

# What a copy of a product holds besides the commit: the sha and url it was
# made from, so that a changed pin makes the copy again.
STAMP = ".sawos-product"

# The links a product's manifests may name a path through: the sawos tree in
# use (`.sawos`) and the sawlang toolchain in use (`.toolchain`).
SAWOS_LINK = ".sawos"
TOOLCHAIN_LINK = ".toolchain"


def root_variable(name):
    """The environment variable that names a checkout of the product `name`
    in place of its commit."""
    return name.upper().replace("-", "_") + "_ROOT"


def products_cache(env):
    """The directory the commits of other products are fetched into, by their
    sha: `SAWOS_PRODUCTS_CACHE`, else beside the sawos cache."""
    named = env.get("SAWOS_PRODUCTS_CACHE")
    if named:
        return os.path.abspath(os.path.expanduser(named))
    sawos = env.get("SAWOS_CACHE") or os.path.join("~", ".cache", "sawos")
    return os.path.abspath(os.path.expanduser(sawos)) + "-products"


def git_env():
    """The caller's environment without the variables that name a repository
    of the caller's (a git hook sets several, the index among them), which a
    `git` here would read and write in place of its own."""
    r = subprocess.run(["git", "rev-parse", "--local-env-vars"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise Refusal(f"`git rev-parse --local-env-vars` failed:\n{r.stderr}")
    local = r.stdout.split()
    return {k: v for k, v in os.environ.items() if k not in local}


# What a fetch takes of a person's own git settings is how it reaches a
# server, and neither how a checkout's bytes are changed (line ends, their own
# attributes file, links written as files) nor their hooks. A template of theirs
# (by a setting or by `GIT_TEMPLATE_DIR`) would put an attributes file into the
# new repository, and another default of the object format would find no commit:
# `init` is given both, which goes before the settings and the variable.
GIT_PLAIN = ("-c", "core.autocrlf=false", "-c", "core.eol=lf",
             "-c", "core.attributesFile=/dev/null", "-c", "core.symlinks=true",
             "-c", "core.hooksPath=/dev/null")
GIT_INIT = ("init", "--quiet", "--template=", "--object-format=sha1")


def fetch_product(name, url, sha, env):
    """The commit `sha` of the repository `url` as the product `name`, in the
    cache, fetched into it when it is not there. A fetch is published by
    renaming a finished checkout, so one that dies half way leaves nothing a
    later run takes for a checkout."""
    cache = products_cache(env)
    dest = os.path.join(cache, sha)
    if os.path.isdir(dest):
        return dest
    if not shutil.which("git", path=env.get("PATH")):
        raise Refusal(f"fetching the product {name} ({sha}) needs `git`, and "
                      f"there is none on your PATH; install it, or name a "
                      f"checkout with {root_variable(name)}")
    os.makedirs(cache, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=f"{sha}.", suffix=".partial", dir=cache)
    outside = git_env()

    def git(*args):
        r = subprocess.run(["git", *GIT_PLAIN, *args], cwd=tmp,
                           capture_output=True, text=True, env=outside)
        if r.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            raise Refusal(f"fetching the product {name} ({sha}) from {url} "
                          f"failed:\n  $ git {' '.join(args)}\n"
                          f"{r.stdout}{r.stderr}")

    print(f"fetching the product {name} {sha} into {dest}", file=sys.stderr)
    git(*GIT_INIT)
    git("remote", "add", "origin", url)
    git("fetch", "--quiet", "--depth", "1", "origin", sha)
    git("checkout", "--quiet", "FETCH_HEAD")
    try:
        os.rename(tmp, dest)
    except OSError:
        if not os.path.isdir(dest):
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        shutil.rmtree(tmp, ignore_errors=True)
    return dest


PATH_VALUE = re.compile(r'\bpath\s*=\s*"([^"]*)"')


def names_through(directory, link):
    """Whether a manifest (`Saw.toml`) under `directory` names a path through
    `link`: a `path = "..."` with a component that is `link`."""
    skip = (".build", "build", ".git", ".blade", PRODUCTS_DIR, SAWOS_LINK,
            TOOLCHAIN_LINK)
    for folder, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in skip]
        if "Saw.toml" not in files:
            continue
        with open(os.path.join(folder, "Saw.toml"), encoding="utf-8") as f:
            text = f.read()
        for value in PATH_VALUE.findall(text):
            if link in value.replace("\\", "/").split("/"):
                return True
    return False


def point(path, target):
    """Point the link `path` at `target`, replacing a link that names another
    place."""
    if os.path.islink(path):
        if os.readlink(path) == target:
            return
        os.remove(path)
    elif os.path.lexists(path):
        raise Refusal(f"{path} exists and is not a link; it is this tool's, "
                      f"to point at {target}")
    os.symlink(target, path)


def link_copy(directory, toolchain):
    """The links in a copy of a product: `.sawos` to the tree in use, and
    `.toolchain`, when a manifest of the copy names a path through it, to the
    toolchain in use."""
    point(os.path.join(directory, SAWOS_LINK), os.path.realpath(REPO_ROOT))
    if names_through(directory, TOOLCHAIN_LINK):
        if not toolchain:
            raise Refusal(f"{directory} has a manifest with a path through "
                          f"`{TOOLCHAIN_LINK}`, and the sawlang toolchain in "
                          "use is a compiler on your PATH, which has no "
                          "checkout to link: name one with SAWLANG_ROOT")
        point(os.path.join(directory, TOOLCHAIN_LINK), toolchain)


def check_checkout(name, checkout, toolchain):
    """Refuses a checkout of the product `name` that lacks a link it needs,
    with the command that makes it. What is there is kept."""
    if not os.path.lexists(os.path.join(checkout, SAWOS_LINK)):
        raise Refusal(f"the checkout {checkout} of the product {name} has no "
                      f"`{SAWOS_LINK}`: `ln -s {os.path.realpath(REPO_ROOT)} "
                      f"{checkout}/{SAWOS_LINK}`")
    if (not os.path.lexists(os.path.join(checkout, TOOLCHAIN_LINK))
            and names_through(checkout, TOOLCHAIN_LINK)):
        raise Refusal(f"the checkout {checkout} of the product {name} has a "
                      f"manifest with a path through `{TOOLCHAIN_LINK}`, and "
                      f"no `{TOOLCHAIN_LINK}`: `ln -s "
                      f"{toolchain or '/path/to/sawlang'} "
                      f"{checkout}/{TOOLCHAIN_LINK}`")


def check_place(dest, name):
    """Refuses what is at `dest`, the place of the product `name`, unless
    this tool put it there: a link, or a copy that holds its stamp. Anything
    else is someone's, with work in it perhaps."""
    if os.path.islink(dest) or not os.path.lexists(dest):
        return
    if not (os.path.isdir(dest) and os.path.isfile(os.path.join(dest, STAMP))):
        raise Refusal(f"{dest} is not a copy this tool made (it has no "
                      f"`{STAMP}`) and is not a link, so it is left as it "
                      "is: move it to a place of its own")


def partial(parent, name, what):
    """A name in `.products/` for what is not in its place yet, or no more.
    Whatever a run that was killed left under one is removed by the next."""
    return os.path.join(parent, f"{name}.{what}.partial")


def put(new, dest, name):
    """Put `new` at `dest`, the place of the product `name`, in place of the
    link or the copy there. The old one is renamed aside first and removed
    last, so a run that is killed at any moment leaves a whole copy or
    none."""
    check_place(dest, name)
    old = partial(os.path.dirname(dest), name, "old")
    if os.path.lexists(dest):
        os.rename(dest, old)
    os.rename(new, dest)
    discard(old)


def discard(path):
    """Remove the link or the directory `path`, if there is one."""
    if os.path.islink(path):
        os.remove(path)
    elif os.path.lexists(path):
        shutil.rmtree(path)


def lies_in(path, place):
    """Whether the way to the directory `path`, each of its links followed,
    goes through `place`. The two are compared as what is on the disk and not
    as they are written, since a disk may take two spellings for one name."""
    try:
        there = os.lstat(place)
    except FileNotFoundError:
        return False
    here, left = os.sep, path.split(os.sep)
    while left:
        part = left.pop(0)
        if part in ("", os.curdir):
            continue
        if part == os.pardir:
            here = os.path.dirname(here)
            continue
        step = os.path.join(here, part)
        if os.path.samestat(os.lstat(step), there):
            return True
        if os.path.islink(step):
            to = os.readlink(step)
            left = to.split(os.sep) + left
            here = os.sep if os.path.isabs(to) else here
        else:
            here = step
    return False


def make_product(product, name, url, sha, toolchain, env):
    """Make the product `name` at `PRODUCT/.products/NAME`: the checkout the
    environment names, linked, or a copy of the commit `sha`, made again when
    the commit or the url is not the one it was made from. The caller holds
    the lock of `.products/` (`hold_products`)."""
    parent = os.path.join(product, PRODUCTS_DIR)
    dest = os.path.join(parent, name)
    new = partial(parent, name, "new")
    for what in ("new", "old"):
        discard(partial(parent, name, what))
    named = env.get(root_variable(name))
    if named:
        checkout = os.path.abspath(os.path.expanduser(named))
        if not os.path.isdir(checkout):
            raise Refusal(f"{root_variable(name)}={checkout} is no directory")
        place = os.path.join(os.path.realpath(parent), name)
        if lies_in(checkout, place):
            raise Refusal(f"{root_variable(name)}={checkout} is the place "
                          "where this tool puts its copy of the product "
                          f"{name}, which it would replace: nothing is "
                          "changed; name a checkout that lies elsewhere")
        if not (os.path.islink(dest) and os.readlink(dest) == checkout):
            os.symlink(checkout, new)
            put(new, dest, name)
        check_checkout(name, checkout, toolchain)
        return
    stamp = f"{url} {sha}\n"
    held = os.path.join(dest, STAMP)
    if (os.path.isdir(dest) and not os.path.islink(dest)
            and os.path.isfile(held)):
        with open(held) as f:
            if f.read() == stamp:
                link_copy(dest, toolchain)
                return
    check_place(dest, name)
    tree = fetch_product(name, url, sha, env)
    try:
        shutil.copytree(tree, new, symlinks=True,
                        ignore=shutil.ignore_patterns(".git"))
        link_copy(new, toolchain)
        with open(os.path.join(new, STAMP), "w") as f:
            f.write(stamp)
        put(new, dest, name)
    except BaseException:
        discard(new)
        raise


LOCK = ".lock"


def hold_products(product):
    """The lock of the product's `.products/`, held until what this answers is
    closed, or its process ends. One command at a time makes the copies and
    builds from them: another could have another commit or another checkout in
    mind, and would change a copy while this one's builder reads it."""
    parent = os.path.join(product, PRODUCTS_DIR)
    os.makedirs(parent, exist_ok=True)
    f = open(os.path.join(parent, LOCK), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"waiting for another command that uses {parent}",
              file=sys.stderr, flush=True)
        fcntl.flock(f, fcntl.LOCK_EX)
    return f


def decide(product, name, candidates):
    """The `(url, sha)` of the product `name`, from the places `products.toml`
    files state it, as `(owner, url, sha)` with `-` for the image's own
    product: the image's own file decides; where it says nothing, the files of
    the products that name it must agree."""
    if not candidates:
        raise Refusal(f"no products.toml states the product {name}, which "
                      "the image builder says is needed")
    for owner, url, sha in candidates:
        if owner == "-":
            return url, sha
    distinct = []
    for owner, url, sha in candidates:
        if (url, sha) not in [(u, s) for _o, u, s in distinct]:
            distinct.append((owner, url, sha))
    if len(distinct) > 1:
        (o1, u1, s1), (o2, u2, s2) = distinct[0], distinct[1]
        raise Refusal(f"the products {o1} and {o2} name another version of "
                      f"the product {name} each ({u1} at {s1}, and {u2} at "
                      f"{s2}), and {os.path.join(product, PRODUCTS_FILE)} "
                      f"says nothing of it: state one there, `[{name}]` "
                      "with its `url` and `sha`")
    return distinct[0][1], distinct[0][2]


def reached(said):
    """What `sosimage products` printed: the names it needs and, for each
    name, where a `products.toml` states it. A line that is neither is
    refused: it would be a product dropped without a word."""
    needs, found = [], {}
    for line in said.splitlines():
        words = line.split()
        if not words:
            continue
        if len(words) == 2 and words[0] == "need":
            needs.append(words[1])
        elif len(words) == 5 and words[0] == "product":
            found.setdefault(words[1], []).append(tuple(words[2:]))
        else:
            raise Refusal(f"`sosimage products` said {line!r}, which this "
                          "tool does not understand")
    return needs, found


def make_products(ask, product, toolchain, env):
    """Make every product the images reach, and answer the lock that keeps
    them as they are (`hold_products`), or None when they reach none.
    `ask(made)` runs the image builder's `products` command, which reads the
    products named in `made` and no other, and answers what it printed. A
    product that is made can hold parts that reach more, so it is asked again
    until each product named has been made in this run. Every name is decided
    again in each round against all that is known by then, so a word that
    comes late, from a product made after the product it is about, is a
    refusal too."""
    done, lock = {}, None
    while True:
        needs, found = reached(ask(list(done)))
        names = list(dict.fromkeys([*needs, *found]))
        chosen = {n: decide(product, n, found.get(n, [])) for n in names}
        todo = [n for n in names if n not in done]
        for name in names:
            if name in done and done[name] != chosen[name]:
                raise Refusal(f"the product {name} was made from "
                              f"{done[name][0]} at {done[name][1]}, and a "
                              f"product made after it names {chosen[name][0]}"
                              f" at {chosen[name][1]}: state one in "
                              f"{os.path.join(product, PRODUCTS_FILE)}")
        if not todo:
            return lock
        if lock is None:
            lock = hold_products(product)
        for name in todo:
            url, sha = chosen[name]
            make_product(product, name, url, sha, toolchain, env)
            check_lang_pin(os.path.join(product, PRODUCTS_DIR, name), name)
            done[name] = chosen[name]


def read_toml(path):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise Refusal(f"cannot read {path}: {e}")


def is_included_only(description):
    """Whether a description is one that images take and nothing builds: a
    base, or a part."""
    return ("part" in description
            or description.get("image", {}).get("base") is True)


def image_files(product, names):
    """The description of each image `names` names, or of every image in
    PRODUCT/images/ when it names none, as (name, path)."""
    folder = os.path.join(product, "images")
    found = []
    if os.path.isdir(folder):
        found = sorted(f[:-len(".toml")] for f in os.listdir(folder)
                       if f.endswith(".toml"))
    if not names:
        if not found:
            raise Refusal(f"there is no image description in {folder}")
        # A base is no image: it is built by naming it, which the builder
        # refuses.
        # A part is included by images and is no image either.
        names = [n for n in found
                 if not is_included_only(read_toml(
                     os.path.join(folder, f"{n}.toml")))]
        if not names:
            raise Refusal(f"every description in {folder} is a base or a "
                          "part, and none is an image: name an image to "
                          "build")
    for name in names:
        if name not in found:
            raise Refusal(f"there is no image `{name}` in {folder}; its "
                          f"images are {', '.join(found) or 'none'}")
    return [(name, os.path.join(folder, f"{name}.toml")) for name in names]


def xtensa_arches(runner):
    """The boards Espressif's tools build for, whose images boot as flash
    images."""
    return [runner.ESP32S3_ARCH, runner.ESP32_ARCH]


def board_profiles(runner):
    """Each board this tree describes, by name: the profile it is built
    with, an `ARCHES` entry, or None for a board no product builds for."""
    hal = os.path.join(REPO_ROOT, "hal")
    profiles = {}
    for entry in sorted(os.listdir(hal)):
        path = os.path.join(hal, entry, "board.toml")
        if not os.path.isfile(path):
            continue
        name = read_toml(path).get("board", {}).get("name")
        profiles[name] = next((a for a in [*runner.ARCHES,
                                           *xtensa_arches(runner)]
                               if a["name"] == entry), None)
    return profiles


def base_board(path, extends, product):
    """The board of the base `extends` names in the image at `path`: a
    `sawos:` path is in this tree and any other is from the product's root."""
    where = (os.path.join(REPO_ROOT, extends[len("sawos:"):])
             if extends.startswith("sawos:")
             else os.path.join(product, extends))
    if not os.path.isfile(where):
        raise Refusal(f"{path}: `extends` names {extends}, which is not a "
                      f"file ({where})")
    return read_toml(where).get("image", {}).get("board")


def image_profile(path, profiles, product):
    """The image at `path`'s name, and the profile its board is built with;
    an image that extends a base is for the base's board."""
    description = read_toml(path)
    if "part" in description:
        raise Refusal(f"{path} is a part, which images include "
                      "(`[archive] include`) and which is not built by "
                      "itself")
    image = description.get("image", {})
    name, board = image.get("name"), image.get("board")
    if board is None and isinstance(image.get("extends"), str):
        board = base_board(path, image["extends"], product)
        if board is None and isinstance(name, str):
            # A base that has none, because it extends another: any board
            # will do for the builder to say so, which it does before it
            # needs one.
            board = next(b for b in sorted(profiles) if profiles[b])
    if not isinstance(name, str) or not isinstance(board, str):
        raise Refusal(f"{path} names no image and board in `[image]`")
    if board not in profiles:
        raise Refusal(f"{path}: no board.toml under {REPO_ROOT}/hal names "
                      f"the board {board}; the boards are "
                      f"{', '.join(sorted(profiles))}")
    arch = profiles[board]
    if arch is None:
        buildable = sorted(b for b, a in profiles.items() if a is not None)
        raise Refusal(f"{path}: a product cannot build for the board "
                      f"{board} yet; it builds for {', '.join(buildable)}")
    return name, arch


def verdict(name, status, timed_out, deadline):
    """Whether a booted image passed, and the line that says so."""
    if timed_out:
        return False, f"test {name}: failed (still running after {deadline} s)"
    if status != 0:
        return False, (f"test {name}: failed (the kernel's exit status is "
                       f"{status})")
    return True, f"test {name}: passed"


def forward(runner, arch, command, out_fd):
    """Run `command`, the emulator, passing its console to `out_fd` as it is
    written; answer the kernel's status: the emulator's own, or on a board
    whose kernel says it on the console (`_console_exit`) the number of the
    last line."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE)
    tail = b""
    while True:
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            break
        os.write(out_fd, chunk)
        tail = (tail + chunk)[-256:]
    status = proc.wait()
    status, _out = runner._console_exit(
        arch, status, tail.decode(errors="replace"), False)
    return status


class Session:
    """The tools one command builds with: the toolchain, Blade, the image
    builder, and each profile's description, made once."""

    def __init__(self, runner, product, arches):
        self.runner = runner
        self.product = product
        self.build = os.path.join(product, "build")
        os.makedirs(self.build, exist_ok=True)
        # Each profile's (qemu, clang, lld).
        self.tools = {}
        virt = [a for a in arches if a not in xtensa_arches(runner)]
        if virt:
            qemus, lld, clang = runner._probe_tools(virt, scratch=self.build)
            for arch in virt:
                self.tools[arch["name"]] = (qemus[arch["name"]], clang, lld)
        for arch in arches:
            if arch in xtensa_arches(runner):
                self.tools[arch["name"]] = runner._esp32s3_tools()
        tc = runner.tc()
        print(f"sawlang: {tc.source}  {tc.root or tc.sawc_env_value()}")
        print("building blade and the image builder")
        sys.stdout.flush()
        host = os.path.join(self.build, "host")
        os.makedirs(host, exist_ok=True)
        self.blade = runner._build_blade(host)
        runner._link_sawlang()
        self.builder = runner._build_sosimage(self.blade)
        self.profiles = {}

    def xtensa(self, arch):
        return arch in xtensa_arches(self.runner)

    def products(self, files):
        """Make the products the images at `files` reach, and answer the
        lock that is held while they are built (`make_products`)."""
        tc = self.runner.tc()
        root = os.path.realpath(tc.root) if tc.root else None
        env = self.runner._environ()
        return make_products(
            lambda made: self.runner._run_sosimage(
                self.builder, ["products", REPO_ROOT, self.product,
                               ",".join(made) or "-", *files]),
            self.product, root, env)

    def machine(self, arch):
        """The Espressif emulator's machine for an Xtensa board."""
        return "esp32" if arch is self.runner.ESP32_ARCH else "esp32s3"

    def profile(self, arch):
        if arch["name"] not in self.profiles:
            _qemu, clang, lld = self.tools[arch["name"]]
            build = os.path.join(self.build, arch["name"])
            if self.xtensa(arch):
                os.makedirs(build, exist_ok=True)
                make = (self.runner._esp32_profile
                        if arch is self.runner.ESP32_ARCH
                        else self.runner._esp32s3_profile)
                keys = (self.runner.ESP32_DEFAULT_KEYS
                        if arch is self.runner.ESP32_ARCH
                        else self.runner.ESP32S3_PRODUCT_KEYS)
                path = make(clang, lld, self.blade, keys, build)
            else:
                path = self.runner._gate_profile(arch, clang, lld, self.blade,
                                                 build=build)
            self.runner._run_sosimage(self.builder, ["native", path])
            self.profiles[arch["name"]] = path
        return self.profiles[arch["name"]]

    def image(self, command, file, path, name, arch):
        """Build the image for `command`; answer what boots it: its ELF, or
        on a board with a flash its flash image."""
        _qemu, clang, lld = self.tools[arch["name"]]
        verb, out = "build", os.path.join(self.build, file)
        if command == "flash":
            verb, out = "flash", os.path.join(self.build, f"{file}.board")
        for_part = " for a part" if command == "flash" else ""
        print(f"building {file}{for_part}")
        printed = self.runner._run_sosimage(
            self.builder, [verb, self.profile(arch), REPO_ROOT, self.product,
                           path, out],
            env=self.runner._blade_env(clang, lld if self.xtensa(arch) else None))
        sys.stdout.write(printed)
        if self.xtensa(arch):
            self.runner._check_image_isa(
                out, name, clang, arch is self.runner.ESP32_ARCH)
            return os.path.join(out, f"{name}.flash.bin")
        return os.path.join(out, f"{name}.elf")

    def boot_command(self, arch, image):
        qemu = self.tools[arch["name"]][0]
        if self.xtensa(arch):
            return self.runner._esp32s3_qemu_command(
                qemu, image, machine=self.machine(arch))
        return [qemu, *arch["qemu_args"], "-nographic", "-kernel", image]

    def attached(self, arch, image):
        """Boot `image` with the terminal attached and no deadline; answer the
        kernel's status. The console is passed through as it is written, and
        a board that says its status there (`_console_exit`) has it read from
        the last line."""
        return forward(self.runner, arch, self.boot_command(arch, image),
                       sys.stdout.fileno())

    def boot(self, arch, image):
        """Boot `image` with the harness's deadline; answer (status, console,
        whether it was killed at the deadline, the deadline)."""
        qemu = self.tools[arch["name"]][0]
        if self.xtensa(arch):
            deadline = self.runner.ESP32S3_TIMEOUT_S
            out, status = self.runner._boot_esp32s3(
                qemu, image, deadline, machine=self.machine(arch))
            return status, out, status is None, deadline
        status, out, timed_out = self.runner._run_qemu(qemu, arch, image)
        # A board whose kernel stops the machine with PSCI says its status on
        # the console's last line, and the emulator's own is 0.
        status, out = self.runner._console_exit(arch, status, out, timed_out)
        return status, out, timed_out, self.runner.QEMU_TIMEOUT_S


def product_command(command, product, names):
    sys.path.insert(0, TOOLS)
    import sos_runner as runner

    product = os.path.abspath(product)
    check_lang_pin(product)
    if command in ONE_IMAGE and len(names) != 1:
        raise Refusal(f"{command} takes one image")
    profiles = board_profiles(runner)
    images = []
    for file, path in image_files(product, names):
        name, arch = image_profile(path, profiles, product)
        images.append((file, path, name, arch))
    arches = []
    for _f, _p, _n, arch in images:
        if arch not in arches:
            arches.append(arch)

    try:
        session = Session(runner, product, arches)
        held = session.products([path for _f, path, _n, _a in images])
        booted = [session.image(command, *image) for image in images]
        if held:
            held.close()
    except runner.ToolError as e:
        raise Refusal(str(e))
    sys.stdout.flush()
    if command in ("build", "flash"):
        return 0
    if command == "run":
        _file, _path, _name, arch = images[0]
        return session.attached(arch, booted[0])
    passed = True
    for (file, _path, _name, arch), image in zip(images, booted):
        status, out, timed_out, deadline = session.boot(arch, image)
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
        ok, line = verdict(file, status, timed_out, deadline)
        print(line)
        passed = passed and ok
    return 0 if passed else 1


def main(argv):
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    command = argv[0]
    try:
        if command == "new":
            if len(argv) != 2:
                print(USAGE, file=sys.stderr)
                return 2
            new(argv[1])
            return 0
        if command not in COMMANDS:
            print(f"error: unknown command `{command}`; the commands are "
                  f"{', '.join(COMMANDS[:-1])} and {COMMANDS[-1]}",
                  file=sys.stderr)
            return 2
        if len(argv) < 2:
            print(USAGE, file=sys.stderr)
            return 2
        return product_command(command, argv[1], argv[2:])
    except Refusal as e:
        print(refusal_text(str(e)), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
