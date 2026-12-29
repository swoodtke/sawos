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

A refusal prints `error: ` and its reason on standard error and exits 1; what
the image builder said before it, the lines that say where each input came
from, stands ahead of that line without the word (`refusal_text`). A command
line this file does not take exits 2.

`sawos_lines(PACKAGE)` is the check of an ordinary package, one a Mac builds
with nothing of this system in it (`templates/product/box`): the lines of it
that say anything of sawos.
"""

import os
import re
import shutil
import subprocess
import sys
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
LEFT_BEHIND = ("Saw.lock", ".build", "build", ".sawos", "__pycache__")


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


def check_lang_pin(product):
    """Refuses a product whose own `sawlang.pin` names another release than
    this tree's. A product that depends on a library of the toolchain by a
    path (`regex = { path = ".toolchain/libs/regex" }`) has its program built
    by this tree's compiler and over this tree's std, against the library of
    the release its own pin names; two releases are two sets of sources that
    were never compiled together."""
    own = os.path.join(product, LANG_PIN)
    if not os.path.isfile(own):
        return
    mine, theirs = read_lang_pin(own), read_lang_pin(
        os.path.join(REPO_ROOT, LANG_PIN))
    if mine[1] != theirs[1]:
        raise Refusal(
            f"{own} pins sawlang {mine[0]} ({mine[1]}), and the sawos tree "
            f"builds with sawlang {theirs[0]} ({theirs[1]}): "
            f"`cp .sawos/{LANG_PIN} {LANG_PIN}` and make `.toolchain` again, "
            f"or pin a sawos commit built with {mine[0]}")


def read_toml(path):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise Refusal(f"cannot read {path}: {e}")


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
        names = [n for n in found
                 if not read_toml(os.path.join(folder, f"{n}.toml"))
                 .get("image", {}).get("base") is True]
        if not names:
            raise Refusal(f"every description in {folder} is a base, and "
                          "none is an image: name an image to build")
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
    image = read_toml(path).get("image", {})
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
        booted = [session.image(command, *image) for image in images]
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
