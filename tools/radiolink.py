#!/usr/bin/env python3
"""The radio package's link checks.

`drivers/svc-radio-esp32s3` links Espressif's Wi-Fi, PHY, coexistence and BLE
archives windowed, behind stubs, against the mask ROM's linker scripts. What
that link has to hold is stated here as eight checks over the link's inputs
and its ELF, and `check` runs them all and answers the report it prints and
the findings that failed:

  1. nothing undefined, with a floor (and the install of the ROM's character
     output the first call of the entry unit): the link, made again here,
     leaves no name
     undefined; the ELF holds every entry point the package calls and a set of
     library-internal functions, so the check cannot pass with the libraries
     cut away; and a link without `--gc-sections`, which sees names only dead
     code references, leaves nothing undefined either;
  2. the ROM scripts, by kind: the linked scripts are exactly the six default
     ones; every plain assignment holds in the ELF; every `PROVIDE`d name the
     ELF holds has the script's value unless the package lists it;
  3. windowed throughout: each member of each archive reads `ABI=0`, and every
     object LLVM built opens each function with `entry` and holds no `ret`,
     `ret.n`, `call0` or `callx0`;
  4. sections: the ELF's allocated sections are exactly `.text`, `.rodata`,
     `.data` and `.bss`, and the libraries' RAM-code, wlog strings and
     `.dram1` data are inside the first three;
  5. sizes, printed;
  6. the pin: every file `espressif.pin` names matches its SHA-256; the
     directory the link reads (`.espressif`) holds each of them as
     `espressif.derive` makes it, the archives folded, and every linked
     archive and script is a file of it;
  7. the tables: each member ESP-IDF leaves NULL is NULL in the linked table,
     since a library may test it and a stub would make it present; every
     other function member holds the address of the entry its name gives
     (`radio_wifi_semphr_take` for the Wi-Fi table's `_semphr_take`), and the
     report counts the entries that are the adapter's own against the stubs;
  8. the in-place words: the archives are GCC-built, and their
     `R_XTENSA_32` relocations keep an offset in the relocated word, which GNU
     ld adds and `ld.lld` does not read. Read off the pinned archives, each
     such word the link kept holds the address GNU ld would put there: the
     symbol's, plus the addend, plus the word in place (`inplace_words`).

ENTRY POINTS: `check` runs the checks; `link` is the linker call they share,
which the mutants of the runner's cases use to link a modified input set;
`patch_symbol` rewrites one symbol of an ELF for the same cases.
"""

import os
import re
import shutil
import struct
import subprocess
import tomllib

import espressif

# The ROM scripts IDF links by default for the S3, and none other.
ROM_SCRIPTS = ("esp32s3.rom.ld", "esp32s3.rom.api.ld",
               "esp32s3.rom.bt_funcs.ld", "esp32s3.rom.libgcc.ld",
               "esp32s3.rom.newlib.ld", "esp32s3.rom.version.ld")

# The address a knock-out script points a disabled feature's handler at.
KNOCKED_OUT = 0x4000_0000

# The first call `radio_link_entries` makes: the ROM's character output is the
# adapter's before any library runs (`src/rom.c`).
INSTALL_FIRST = "radio_rom_putc_install"

# The words the libraries reach the adapter tables through.
TABLE_WORDS = {"g_osi_funcs_p": 0x3FCE_F940, "g_coa_funcs_p": 0x3FCE_F824}

# The adapter tables, each by its variable, and the members of each that
# ESP-IDF's initializer leaves NULL.
NULL_MEMBERS = {"g_wifi_osi_funcs": ("_coex_condition_set",),
                "g_coex_adapter_funcs": ("_env_is_chip", "_xtal_freq_get"),
                "g_bt_osi_funcs": ("_interrupt_handler_set_rsv",
                                   "_cause_sw_intr_to_core",
                                   "_btdm_sleep_exit_phase1",
                                   "_btdm_sleep_exit_phase2",
                                   "_coex_core_ble_conn_dyn_prio_get")}

# The adapter tables' variables, with the infix of the names of their entries
# and the members that hold a number, not an entry.
TABLES = {"g_wifi_osi_funcs": ("wifi", ("_version", "_magic")),
          "g_coex_adapter_funcs": ("coex", ("_version", "_magic")),
          "g_bt_osi_funcs": ("bt", ("_version", "_magic"))}

# What the RAM-code, wlog and `.dram1` input sections must land in (the
# fragments of the radio's `process.toml`).
RAM_CODE = re.compile(r"^\.(iram1|wifi0iram|wifirxiram|wifislprxiram|"
                      r"wifislpiram|wifiorslpiram|wifiextrairam|coexiram)"
                      r"(\.|$)")
WLOG = re.compile(r"^\.rodata_wlog_")
DRAM1 = re.compile(r"^\.dram1(\.|$)")

OUTPUT_SECTIONS = [".text", ".rodata", ".data", ".bss"]

# Library-internal functions the link must hold besides the entry points the
# package calls: with the libraries cut away none is there. Each is defined
# by an archive and no ROM script assigns it.
FLOOR = ("wDev_ProcessFiq", "ppTask", "ppRxPkt", "lmacProcessTxComplete",
         "ieee80211_ioctl", "bt_bb_v2_init_cmplx", "r_llc_init")

# The mnemonics no windowed function holds.
CALL0_MNEMONICS = ("ret", "ret.n", "call0", "callx0")


class RadioLinkError(Exception):
    """A tool the checks run failed, or an input is not as they need."""


class Inputs:
    """What the checks are given.

    `package` is the directory the linker runs in, since the scripts name
    files by paths from it; `script` the process's script; `objects` and
    `archives` the link's inputs in order; `elf` the ELF Blade linked from
    them, or None when the checks are to link it themselves; `espressif` the
    directory the pin's files are in; `scratch` a directory for the checks'
    own links; `bindir` the directory of Espressif's LLVM tools;
    `provide_overrides` the names the package lists; `entries` and `floor`
    the names the ELF must hold; `limits` the slot's and the region's lengths
    for the report; `elf_patch`, a (name, value) pair, rewrites a symbol of
    the ELF the checks link before they read it, which only the runner's
    fixtures use; `tables_c` the source of the adapter tables, whose struct
    layouts say where each member is, and `table_patch` a (table, member,
    value) triple that sets a member of the linked table, for the fixtures;
    `pin_root` the directory the pin is read from, the tree's by default;
    `linked` the directory the link reads the pinned files from, each as
    `espressif.derive` makes it (`espressif` itself when None); `fold` the
    function that made them (`espressif.folded` when None), which only the
    runner's fixtures change; `supplicant` the object names (without the
    build's hash) of the package's ESP-IDF units, for the report of what the
    link kept of them (`supplicant_stems`; none are reported when None).
    Every object of `objects` was built by LLVM: the archives
    are the GCC-built inputs.
    """

    def __init__(self, package, script, objects, archives, espressif_dir,
                 scratch, bindir, provide_overrides, entries, floor,
                 elf=None, limits=(0, 0), elf_patch=None, tables_c=None,
                 table_patch=None, pin_root=None, linked=None, fold=None,
                 supplicant=None, log_flags=(), log_formats=()):
        self.package = package
        self.script = script
        self.objects = list(objects)
        self.archives = list(archives)
        self.espressif = espressif_dir
        self.scratch = scratch
        self.bindir = bindir
        self.provide_overrides = list(provide_overrides)
        self.entries = list(entries)
        self.floor = list(floor)
        self.elf = elf
        self.limits = limits
        self.elf_patch = elf_patch
        self.tables_c = tables_c
        self.table_patch = table_patch
        self.pin_root = pin_root
        self.linked = linked
        self.fold = fold
        self.supplicant = supplicant
        self.log_flags = list(log_flags)
        self.log_formats = list(log_formats)

    def copy(self, **changes):
        new = Inputs(self.package, self.script, self.objects, self.archives,
                     self.espressif, self.scratch, self.bindir,
                     self.provide_overrides, self.entries, self.floor,
                     self.elf, self.limits, self.elf_patch,
                     self.tables_c, self.table_patch, self.pin_root,
                     self.linked, self.fold, self.supplicant,
                     self.log_flags, self.log_formats)
        for key, value in changes.items():
            setattr(new, key, value)
        return new


def tool(inputs, name):
    return os.path.join(inputs.bindir, name)


def run(argv, cwd=None):
    proc = subprocess.run(argv, capture_output=True, text=True, cwd=cwd)
    return proc.returncode, proc.stdout, proc.stderr


def link(inputs, out, gc=True, map_path=None):
    """Link `inputs` into `out` as Blade does: the process's script, the
    objects, then the archives, in the package's directory. Answers the
    linker's exit status and what it printed."""
    argv = [tool(inputs, "ld.lld"), "-T", inputs.script]
    if gc:
        argv.append("--gc-sections")
    if map_path:
        argv.append(f"-Map={map_path}")
    argv += ["-o", out, *inputs.objects, *inputs.archives]
    rc, _out, err = run(argv, cwd=inputs.package)
    return rc, err


# ---- ELF and archive reading ----------------------------------------------

def elf_sections(data):
    """The section headers of an ELF32 little-endian file as (name, type,
    flags, addr, offset, size) tuples."""
    shoff, = struct.unpack_from("<I", data, 32)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 46)
    raw = [struct.unpack_from("<10I", data, shoff + shentsize * i)
           for i in range(shnum)]
    strtab = raw[shstrndx][4]
    out = []
    for name, kind, flags, addr, offset, size, *_ in raw:
        end = data.index(b"\0", strtab + name)
        out.append((data[strtab + name:end].decode(), kind, flags, addr,
                    offset, size))
    return out


def archive_members(path):
    """The (name, bytes) of each object member of the `ar` archive `path`."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:8] != b"!<arch>\n":
        raise RadioLinkError(f"{path} is not an archive")
    names = b""
    members = []
    at = 8
    while at < len(data):
        header = data[at:at + 60]
        if len(header) < 60:
            break
        name = header[:16].decode().strip()
        size = int(header[48:58].decode())
        body = data[at + 60:at + 60 + size]
        at += 60 + size + (size & 1)
        if name == "//":
            names = body
            continue
        if name in ("/", "/SYM64/"):
            continue
        if name.startswith("/") and name[1:].isdigit():
            start = int(name[1:])
            name = names[start:names.index(b"\n", start)].decode().rstrip("/")
        members.append((name.rstrip("/"), body))
    return members


def patch_word(elf_in, elf_out, address, value):
    """Copy the ELF `elf_in` to `elf_out` with the word at the load address
    `address` set to `value`."""
    with open(elf_in, "rb") as f:
        data = bytearray(f.read())
    for _n, kind, flags, addr, offset, size in elf_sections(bytes(data)):
        if kind == 1 and flags & 2 and addr <= address < addr + size:
            struct.pack_into("<I", data, offset + address - addr, value)
            with open(elf_out, "wb") as f:
                f.write(data)
            return
    raise RadioLinkError(f"{elf_in} holds no byte at {address:#x}")


def table_members(tables_c, name):
    """The members of the struct `name` in `tables_c`, in order."""
    with open(tables_c, encoding="utf-8") as f:
        text = f.read()
    body = text[text.index(f"struct {name} {{"):]
    body = body[:body.index("};")]
    return re.findall(r"(?m)^    \w+ (\w+);", body)


def patch_symbol(elf_in, elf_out, name, value):
    """Copy the ELF `elf_in` to `elf_out` with the symbol `name`'s value
    changed to `value`."""
    with open(elf_in, "rb") as f:
        data = bytearray(f.read())
    sections = elf_sections(bytes(data))
    for _n, kind, _fl, _addr, offset, size in sections:
        if kind != 2:                           # SHT_SYMTAB
            continue
        # The string table is the symbol table's `sh_link`.
        shoff, = struct.unpack_from("<I", data, 32)
        shentsize, = struct.unpack_from("<H", data, 46)
        index = [s[4] for s in sections].index(offset)
        link_index = struct.unpack_from(
            "<10I", data, shoff + shentsize * index)[6]
        strtab = sections[link_index][4]
        for at in range(offset, offset + size, 16):
            st_name, st_value = struct.unpack_from("<II", data, at)
            end = data.index(b"\0", strtab + st_name)
            if data[strtab + st_name:end].decode() == name:
                struct.pack_into("<I", data, at + 4, value)
                with open(elf_out, "wb") as f:
                    f.write(data)
                return
    raise RadioLinkError(f"{elf_in} has no symbol {name}")


def entry_names(entries_c):
    """The functions `radio_link_entries` calls, in the order it calls
    them."""
    with open(entries_c, encoding="utf-8") as f:
        text = f.read()
    body = text[text.index("void radio_link_entries(void)"):]
    return re.findall(r"(?m)^    (\w+)\(", body)


def read_list(path):
    """The names a one-per-line list holds, comments and blanks left out."""
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f
                if line.strip() and not line.lstrip().startswith("#")]


# ---- the scripts ------------------------------------------------------------

def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)//.*$", "", text)


def included_scripts(inputs):
    """Every script the process's script reaches through INCLUDE, as paths,
    in order; a relative path is from the package's directory."""
    seen = []

    def walk(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            text = strip_comments(f.read())
        for match in re.finditer(r'(?m)^\s*INCLUDE\s+"?([^"\s]+)"?', text):
            name = match.group(1)
            full = name if os.path.isabs(name) \
                else os.path.normpath(os.path.join(inputs.package, name))
            if os.path.basename(full) in ("text.ld", "rodata.ld", "data.ld") \
                    and "sos-fragments" in full:
                continue
            seen.append(full)
            if os.path.isfile(full):
                walk(full)

    walk(inputs.script)
    return seen


def parse_assignments(path):
    """The assignments a script holds outside comments: (plain, provided)
    lists of (name, value), a value an int or a symbol's name; and the lines
    it could not read."""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = strip_comments(f.read())
    plain, provided, unread = [], [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^PROVIDE\s*\(\s*([A-Za-z_][\w$.]*)\s*=\s*([^)]*?)\s*\)"
                     r"\s*;?$", line)
        if m:
            provided.append((m.group(1), _value(m.group(2))))
            continue
        m = re.match(r"^([A-Za-z_][\w$.]*)\s*=\s*([^;]*?)\s*;$", line)
        if m:
            plain.append((m.group(1), _value(m.group(2))))
            continue
        unread.append(line)
    return plain, provided, unread


def _value(text):
    text = text.strip()
    if re.fullmatch(r"0[xX][0-9a-fA-F]+", text):
        return int(text, 16)
    return text


# ---- the ELF's symbols ------------------------------------------------------

def elf_symbols(inputs, elf):
    """The ELF's defined symbols, name to address, from `llvm-nm`."""
    rc, out, err = run([tool(inputs, "llvm-nm"), "--defined-only",
                        "--no-demangle", elf])
    if rc != 0:
        raise RadioLinkError(f"llvm-nm {elf}: {err.strip()}")
    symbols = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def archive_defined(inputs, archive):
    """The global names the archive defines."""
    rc, out, err = run([tool(inputs, "llvm-nm"), "-g", "--defined-only",
                        "--no-demangle", archive])
    if rc != 0:
        raise RadioLinkError(f"llvm-nm {archive}: {err.strip()}")
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[1] not in "wWvV":
            names.add(parts[2])
    return names


# ---- the in-place words ------------------------------------------------------

SHF_ALLOC = 2
SHF_MERGE = 0x10
SHF_STRINGS = 0x20
SHT_SYMTAB = 2
SHT_RELA = 4
SHT_NOBITS = 8
STT_SECTION = 3
STB_LOCAL = 0
STB_WEAK = 2
SHN_UNDEF = 0
SHN_ABS = 0xFFF1
R_XTENSA_32 = 1
WORD = 0xFFFF_FFFF


def _object(data):
    """(sections, symbols) of the 32-bit little-endian object `data`:
    sections as dicts (name, type, flags, off, size, link, info, entsize),
    symbols as (name, value, info, shndx)."""
    shoff, = struct.unpack_from("<I", data, 0x20)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x2e)
    raw = [struct.unpack_from("<10I", data, shoff + shentsize * i)
           for i in range(shnum)]
    names = raw[shstrndx][4]
    sections = []
    for name, kind, flags, _addr, off, size, link, info, _align, entsize in raw:
        end = data.index(b"\0", names + name)
        sections.append(dict(name=data[names + name:end].decode(), type=kind,
                             flags=flags, off=off, size=size, link=link,
                             info=info, entsize=entsize))
    symbols = []
    for section in sections:
        if section["type"] != SHT_SYMTAB:
            continue
        strings = sections[section["link"]]["off"]
        for at in range(section["off"], section["off"] + section["size"], 16):
            name, value, _size, info, _other, shndx = struct.unpack_from(
                "<IIIBBH", data, at)
            end = data.index(b"\0", strings + name)
            symbols.append((data[strings + name:end].decode(), value, info,
                            shndx))
    return sections, symbols


def _elf_globals(data):
    """The defined global and weak symbols of the linked ELF, name to value
    (absolute ones included)."""
    _sections, symbols = _object(data)
    return {name: value for name, value, info, shndx in symbols
            if name and shndx != SHN_UNDEF and info >> 4 != STB_LOCAL
            and info & 0xF != STT_SECTION}


def _input_placement(map_path, package):
    """The address of every input section the link's map lists, as
    {(archive path, member, section name): [addresses in the map's order]}."""
    placed = {}
    pattern = re.compile(r"^\s*([0-9a-f]+)\s+[0-9a-f]+\s+[0-9a-f]+\s+\d+\s+"
                         r"(\S+?)\(([^()\s]+)\):\((\S+)\)\s*$")
    for line in open(map_path, encoding="utf-8", errors="replace"):
        m = pattern.match(line)
        if m:
            archive = os.path.realpath(os.path.join(package, m.group(2)))
            placed.setdefault((archive, m.group(3), m.group(4)), []).append(
                int(m.group(1), 16))
    return placed


def inplace_words(inputs, elf, map_path, pin):
    """Check 8: every `R_XTENSA_32` word the linked archives' relocations
    put in the ELF is what GNU ld would put there: the symbol's address plus
    the relocation's addend plus the word the object kept in place, which
    `ld.lld` does not read. Answers (a report line, findings).

    The expectation is made from the pinned archives, whatever the link was
    given: for each member the link kept, each relocation of an allocated
    section the map places is looked up in the ELF. A symbol is its address
    in the ELF, a section symbol the section's placed address, and a section
    of merged strings or constants (which the linker places by content) is
    compared by the bytes the word points at."""
    with open(elf, "rb") as f:
        data = f.read()
    out_sections = elf_sections(data)
    globals_ = _elf_globals(data)
    placed = _input_placement(map_path, inputs.package)

    def locate(address):
        for _n, kind, flags, addr, off, size in out_sections:
            if kind == 1 and flags & SHF_ALLOC \
                    and addr <= address < addr + size:
                return off + address - addr
        return None

    def read_word(address):
        start = locate(address)
        return None if start is None else struct.unpack_from("<I", data,
                                                             start)[0]

    def read_bytes(address, count=None):
        """`count` bytes at `address`, or up to and with the NUL."""
        start = locate(address)
        if start is None:
            return None
        if count is not None:
            return data[start:start + count]
        return data[start:data.index(b"\0", start) + 1]

    pinned = {os.path.basename(path): os.path.join(inputs.espressif, name,
                                                   path)
              for name, path, _sha, _size in pin.files if path.endswith(".a")}
    held = dropped = other = unplaced = 0
    examples = []
    for archive in inputs.archives:
        source = pinned.get(os.path.basename(archive))
        if source is None:
            continue
        key = os.path.realpath(archive)
        for member, body in archive_members(source):
            if body[:4] != b"\x7fELF":
                continue
            sections, symbols = _object(body)
            seen = {}
            address_of = {}
            for index, section in enumerate(sections):
                count = seen.get(section["name"], 0)
                seen[section["name"]] = count + 1
                where = placed.get((key, member, section["name"]), [])
                if count < len(where):
                    address_of[index] = where[count]
            for section in sections:
                if section["type"] != SHT_RELA:
                    continue
                target = sections[section["info"]]
                base = address_of.get(section["info"])
                if not target["flags"] & SHF_ALLOC \
                        or target["type"] == SHT_NOBITS:
                    continue
                for at in range(section["off"],
                                section["off"] + section["size"] - 11, 12):
                    offset, info, addend = struct.unpack_from("<IIi", body, at)
                    if info & 0xFF != R_XTENSA_32:
                        continue
                    if base is None:
                        unplaced += 1
                        continue
                    kept, = struct.unpack_from("<I", body,
                                               target["off"] + offset)
                    total = (addend + kept) & WORD
                    name, value, sinfo, shndx = symbols[info >> 8]
                    got = read_word(base + offset)
                    expected = None
                    lacks = False
                    if sinfo & 0xF == STT_SECTION \
                            and sections[shndx]["flags"] & SHF_MERGE:
                        home = sections[shndx]

                        def piece(at):
                            start = home["off"] + at
                            if home["flags"] & SHF_STRINGS:
                                return body[start:body.index(b"\0", start) + 1]
                            return body[start:start + home["entsize"]]

                        if home["flags"] & SHF_STRINGS:
                            have = None if got is None else read_bytes(got)
                        else:
                            have = (None if got is None
                                    else read_bytes(got, home["entsize"]))
                        ok = have == piece(total)
                        lacks = kept != 0 and have == piece(addend & WORD)
                    else:
                        if sinfo & 0xF == STT_SECTION:
                            at_base = address_of.get(shndx)
                            expected = (None if at_base is None
                                        else at_base + total)
                        elif shndx == SHN_ABS:
                            expected = value + total
                        elif shndx == SHN_UNDEF or sinfo >> 4 != STB_LOCAL:
                            if name in globals_:
                                expected = globals_[name] + total
                            elif sinfo >> 4 == STB_WEAK:
                                expected = total
                        else:
                            at_base = address_of.get(shndx)
                            expected = (None if at_base is None
                                        else at_base + value + total)
                        if expected is None:
                            unplaced += 1
                            continue
                        expected &= WORD
                        ok = got == expected
                    if ok:
                        held += 1
                        continue
                    if lacks or (expected is not None
                                 and got == (expected - kept) & WORD):
                        dropped += 1
                    else:
                        other += 1
                    if len(examples) < 4:
                        examples.append(
                            f"{os.path.basename(archive)}({member}) "
                            f"{target['name']}+{offset:#x}: the word is "
                            + ("unreadable" if got is None else f"{got:#x}")
                            + (f", not {expected:#x}" if expected is not None
                               else ", not the string it names")
                            + (f" (the in-place {kept:#x} was not added)"
                               if kept else ""))
    findings = []
    if dropped or other:
        findings.append(
            f"{dropped} relocated words lack the in-place word the object "
            f"kept (which `ld.lld` does not read), and {other} others differ "
            "from GNU ld's: " + "; ".join(examples))
    return (f"in-place words: {held} relocated words equal GNU ld's, "
            f"{unplaced} in sections or against symbols the link did not "
            "keep"), findings


# ---- the checks -------------------------------------------------------------

def check(inputs):
    """Run the six checks over `inputs`. Answers (report lines, findings); a
    finding is a line naming the check that failed."""
    lines = []
    findings = []
    os.makedirs(inputs.scratch, exist_ok=True)

    def fail(number, text):
        findings.append(f"check {number}: {text}")

    # The pin first: it says which files the rest are about.
    pin = None
    try:
        pin = espressif.read_pin(inputs.pin_root)
        lines.append(f"pin: ESP-IDF {pin.tag} ({pin.commit[:8]}), "
                     f"{len(pin.files)} files")
    except espressif.EspressifError as e:
        fail(6, str(e))

    # 1. Nothing undefined: the link made here.
    elf = os.path.join(inputs.scratch, "radio.elf")
    rc, err = link(inputs, elf, gc=True,
                   map_path=os.path.join(inputs.scratch, "radio.map"))
    if rc != 0:
        fail(1, "the link leaves names undefined or fails:\n"
                + _head(err))
        elf = None
    elif inputs.elf:
        with open(elf, "rb") as a, open(inputs.elf, "rb") as b:
            if a.read() != b.read():
                fail(1, f"the check's own link of the same inputs differs "
                        f"from {inputs.elf}")
    # The link without `--gc-sections`, which also sees what dead code names.
    rc, err = link(inputs, os.path.join(inputs.scratch, "radio-nogc.elf"),
                   gc=False)
    if rc != 0:
        fail(1, "the link without --gc-sections leaves names undefined or "
                "fails:\n" + _head(err))
        nogc = "fails"
    else:
        nogc = "none"
    if elf is None:
        return lines, findings

    if inputs.elf_patch:
        patched = elf + ".patched"
        patch_symbol(elf, patched, *inputs.elf_patch)
        elf = patched
    symbols = elf_symbols(inputs, elf)
    if inputs.table_patch:
        table, member, value = inputs.table_patch
        order = table_members(inputs.tables_c, table[2:])
        patched = elf + ".table"
        patch_word(elf, patched, symbols[table] + 4 * order.index(member),
                   value)
        elf = patched
    sections = elf_sections(open(elf, "rb").read())
    text = next((s for s in sections if s[0] == ".text"), None)
    scripts = included_scripts(inputs)

    # 1, the floor. The first call is the install of the ROM's character
    # output, so no ROM print reaches UART0 once a library runs.
    if inputs.entries and inputs.entries[0] != INSTALL_FIRST:
        fail(1, f"radio_link_entries calls {inputs.entries[0]} before "
                f"{INSTALL_FIRST}: until the ROM's character output is the "
                "adapter's, a ROM print reaches UART0")
    rom_names = _rom_plain(scripts)
    found_lib, found_rom = 0, 0
    missing = []
    for name in inputs.entries + inputs.floor:
        address = symbols.get(name)
        if address is None:
            missing.append(name)
        elif name in rom_names:
            found_rom += 1
        elif text and text[3] <= address < text[3] + text[5]:
            found_lib += 1
        else:
            fail(1, f"the floor's {name} is at {address:#x}, outside the "
                    "image's code")
    if missing:
        fail(1, "the ELF lacks " + ", ".join(missing)
             + ": the libraries are not linked")
    lines.append(f"undefined: none; none without --gc-sections"
                 if nogc == "none" else "undefined: see findings")
    lines.append(f"floor: {found_lib} names in the libraries"
                 + (f", {found_rom} the ROM's copy" if found_rom else "")
                 + f" of {len(inputs.entries) + len(inputs.floor)}")

    # 2. The ROM scripts, by kind.
    names = [os.path.basename(s) for s in scripts
             if "rom" in os.path.basename(s)]
    ble = [n for n in names if ".ble_" in n]
    if ble:
        fail(2, "a knock-out script is linked: " + ", ".join(ble))
    if sorted(names) != sorted(ROM_SCRIPTS):
        fail(2, f"the linked ROM scripts are {sorted(names)}, not exactly "
                f"{sorted(ROM_SCRIPTS)}")
    for script in scripts:
        if os.path.basename(script) in ROM_SCRIPTS and pin is not None:
            want = [sha for n, p, sha, _s in pin.files
                    if os.path.basename(p) == os.path.basename(script)]
            if not os.path.isfile(script) \
                    or espressif.sha256_of(script) not in want:
                fail(2, f"{script} is not the pinned script")
    knocked = sorted(n for n, a in symbols.items() if a == KNOCKED_OUT)
    if knocked:
        fail(2, "symbols at 0x40000000: " + ", ".join(knocked[:5]))
    plain, provided, unread = {}, {}, []
    for script in scripts:
        if os.path.basename(script) in ROM_SCRIPTS and os.path.isfile(script):
            p, q, u = parse_assignments(script)
            plain.update(dict(p))
            for name, value in q:
                provided.setdefault(name, value)
            unread += [f"{os.path.basename(script)}: {line}" for line in u]
    if unread:
        fail(2, "script lines the check cannot read: " + "; ".join(unread[:3]))
    checked, differ = 0, []
    for name, value in plain.items():
        if name in symbols and isinstance(value, int):
            checked += 1
            if symbols[name] != value:
                differ.append(f"{name} is {symbols[name]:#x}, the script "
                              f"says {value:#x}")
    for name, want in TABLE_WORDS.items():
        if symbols.get(name) != want:
            differ.append(f"{name} is {symbols.get(name, 0):#x}, not "
                          f"{want:#x}")
    if differ:
        fail(2, "plain assignments differ: " + "; ".join(differ[:5]))
    defined = set()
    for archive in inputs.archives:
        defined |= archive_defined(inputs, archive)
    copies = sorted(n for n in plain if n in defined)
    overrides, held = [], 0
    for name, value in provided.items():
        if name not in symbols:
            continue
        want = value if isinstance(value, int) else symbols.get(value)
        held += 1
        if want is not None and symbols[name] != want \
                and name not in inputs.provide_overrides:
            overrides.append(f"{name} is {symbols[name]:#x}, the script "
                             f"says {want:#x}")
    if overrides:
        fail(2, "PROVIDEd names are overridden and not listed: "
                + "; ".join(overrides[:5]))
    lines.append(f"scripts: {len(names)} ROM scripts, no ble_*.ld; "
                 f"{checked} plain assignments checked, {len(differ)} differ "
                 f"({len(copies)} names the archives also define resolve to "
                 f"the ROM)")
    lines.append(f"PROVIDE: {held} names the ELF holds, "
                 f"{len(overrides)} overridden"
                 + (f" (listed: {', '.join(inputs.provide_overrides)})"
                    if inputs.provide_overrides else " (none listed)")
                 + f"; ets_delay_us {symbols.get('ets_delay_us', 0):#x}")

    # 3. Windowed throughout.
    members = 0
    for archive in inputs.archives:
        for name, body in archive_members(archive):
            if body[:4] != b"\x7fELF":
                continue
            members += 1
            info = _xtensa_info(body)
            if info is None or b"ABI=0" not in info:
                fail(3, f"{os.path.basename(archive)}({name}) does not read "
                        "ABI=0")
    functions = 0
    for obj in inputs.objects:
        count, problems = _windowed(inputs, obj)
        functions += count
        for problem in problems:
            fail(3, f"{os.path.basename(obj)}: {problem}")
    lines.append(f"windowed: {members} archive members read ABI=0; "
                 f"{len(inputs.objects)} LLVM-built objects, {functions} "
                 "functions, each opening with entry and none with a call0 "
                 "return")

    # 4. Sections.
    allocated = [s[0] for s in sections if s[2] & 2]
    if allocated != OUTPUT_SECTIONS:
        extra = [n for n in allocated if n not in OUTPUT_SECTIONS]
        missing = [n for n in OUTPUT_SECTIONS if n not in allocated]
        fail(4, f"the allocated sections are not exactly {OUTPUT_SECTIONS}: "
                f"{len(extra)} others, among them {extra[:4]}"
                + (f", and {missing} missing" if missing else "")
                + (", and a section named twice"
                   if len(set(allocated)) != len(allocated) else ""))
    placed = _placement(os.path.join(inputs.scratch, "radio.map"))
    wrong = []
    counts = {".text": 0, ".rodata": 0, ".data": 0}
    for out_name, in_name in placed:
        for pattern, home in ((RAM_CODE, ".text"), (WLOG, ".rodata"),
                              (DRAM1, ".data")):
            if pattern.match(in_name):
                counts[home] += 1
                if out_name != home:
                    wrong.append(f"{in_name} is in {out_name}")
    if wrong:
        fail(4, "inputs outside their sections: " + "; ".join(wrong[:5]))
    lines.append(f"sections: {', '.join(allocated)}; RAM-code {counts['.text']}"
                 f" in .text, wlog {counts['.rodata']} in .rodata, .dram1 "
                 f"{counts['.data']} in .data")

    # 5. Sizes.
    size = {s[0]: s[5] for s in sections if s[2] & 2}
    flash = size.get(".text", 0) + size.get(".rodata", 0)
    ram = size.get(".data", 0) + size.get(".bss", 0)
    slot, region = inputs.limits
    lines.append(f"sizes: flash {flash} bytes (.text {size.get('.text', 0)}, "
                 f".rodata {size.get('.rodata', 0)}) + .data "
                 f"{size.get('.data', 0)} loaded; RAM {ram} bytes (.data "
                 f"{size.get('.data', 0)}, .bss {size.get('.bss', 0)})"
                 + (f"; slot {slot}, region {region}" if slot else ""))

    if inputs.supplicant:
        lines.append(_supplicant_sizes(inputs))

    # 6. The pin, and the files the link reads: the pinned ones, and the
    # directory the link reads them from, which holds each as `espressif.derive`
    # makes it.
    if pin is not None:
        try:
            espressif.verify(inputs.espressif, pin)
            lines.append(f"pin: {len(pin.files)} files match "
                         f"{espressif.PIN_FILE}")
        except espressif.EspressifError as e:
            fail(6, str(e))
        else:
            linked = inputs.linked or inputs.espressif
            try:
                espressif.verify_linked(linked, inputs.espressif, pin,
                                        inputs.fold or espressif.folded)
                lines.append(f"linked files: {len(pin.files)} are the pinned "
                             "ones, the archives folded")
            except espressif.EspressifError as e:
                fail(6, str(e))
        for path in inputs.archives + scripts:
            real = os.path.realpath(path)
            if os.path.basename(path) in ROM_SCRIPTS \
                    or path.endswith(".a"):
                home = os.path.realpath(inputs.linked or inputs.espressif)
                if not real.startswith(home + os.sep):
                    fail(6, f"{path} is linked from outside {home}")

    # 9. The library's log formats that print a MAC address.
    _check_log_filter(inputs, lines, fail)

    # 8. The in-place words.
    if pin is not None:
        try:
            line, wrong = inplace_words(
                inputs, elf, os.path.join(inputs.scratch, "radio.map"), pin)
        except (OSError, ValueError, struct.error, espressif.EspressifError) \
                as e:
            fail(8, f"the check could not read the link: {e}")
        else:
            lines.append(line)
            for text in wrong:
                fail(8, text)

    # 7. The tables: the members IDF leaves NULL are NULL, and every other
    # entry is the one its name gives.
    if inputs.tables_c:
        data = open(elf, "rb").read()

        def read_word(address):
            return next((struct.unpack_from("<I", data,
                                            s[4] + address - s[3])[0]
                         for s in sections
                         if s[1] == 1 and s[2] & 2
                         and s[3] <= address < s[3] + s[5]), None)

        held = 0
        for table, members in NULL_MEMBERS.items():
            order = table_members(inputs.tables_c, table[2:])
            for member in members:
                at = symbols.get(table)
                if at is None or member not in order:
                    fail(7, f"{table}.{member} is not in the link")
                    continue
                word = read_word(at + 4 * order.index(member))
                held += 1
                if word != 0:
                    fail(7, f"{table}.{member} is {word:#x}, not NULL as "
                            "ESP-IDF leaves it")
        lines.append(f"tables: {held} members IDF leaves NULL are NULL")
        with open(inputs.tables_c, encoding="utf-8") as f:
            stubs = set(re.findall(r"(?m)^RADIO_STUB\((\w+)\)", f.read()))
        counts = []
        wired = 0
        for table, (infix, numbers) in TABLES.items():
            at = symbols.get(table)
            order = table_members(inputs.tables_c, table[2:])
            real, stopped = [], []
            for index, member in enumerate(order):
                if member in numbers or (
                        member in NULL_MEMBERS.get(table, ())):
                    continue
                name = f"radio_{infix}{member}"
                address = symbols.get(name)
                word = None if at is None else read_word(at + 4 * index)
                if address is None or word != address:
                    fail(7, f"{table}.{member} is "
                            f"{'unreadable' if word is None else hex(word)}"
                            f", not the entry {name} "
                            f"({'not in the link' if address is None else hex(address)})")
                    continue
                wired += 1
                (stopped if name in stubs else real).append(name)
            counts.append((infix, real, stopped))
        lines.append(f"tables: {wired} entries are the ones their names "
                     "give")
        for infix, real, stopped in counts:
            prefix = f"radio_{infix}_"
            lines.append(
                f"tables: {infix}: {len(real)} adapter entries, "
                f"{len(stopped)} stubs; real: "
                + ", ".join(n[len(prefix):] for n in real))
    return lines, findings


# A format that prints a MAC address, as the check reads one off the
# archives: six hex conversions in a row, at most `MAC_SEPARATOR` characters
# apart. The radio's rule (`src/logfilter.h`) takes fewer between them, so a
# format it would miss is a finding.
MAC_SEPARATOR = 8
_HEX = rb"%[0-9\-#]*[lhz]*[xX]"
MAC_FORMAT = re.compile(
    b"(?:" + _HEX + rb"[^%]{0," + str(MAC_SEPARATOR).encode() + rb"}){5}" + _HEX)
FORMAT_RUN = re.compile(rb"[\x09\x0a\x0d\x20-\x7e]{6,}")


def archive_formats(path):
    """The runs of printable bytes in the archive at `path` that hold a `%`:
    the library's format strings, and some text that is none."""
    with open(path, "rb") as f:
        data = f.read()
    return {m.group() for m in FORMAT_RUN.finditer(data) if b"%" in m.group()}


def _check_log_filter(inputs, lines, fail):
    """Check 9: every format in the archives that prints a MAC address is one
    the radio's log rule withholds the arguments of. The rule is
    `src/logfilter.h`, compiled for the host and run on each format, so it is
    the code the radio runs that is held to the archives. `log_flags` change
    its macros and `log_formats` add formats, for the fixtures."""
    cc = shutil.which("cc") or shutil.which("clang")
    header = os.path.join(inputs.package, "src")
    if cc is None or not os.path.isfile(os.path.join(header, "logfilter.h")):
        fail(9, "the log filter's rule (src/logfilter.h) cannot be compiled "
                "for the host")
        return
    exe = os.path.join(inputs.scratch, "logfilter")
    harness = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "radiolink_logfilter.c")
    rc, _out, err = run([cc, "-O1", "-I", header, *inputs.log_flags,
                         harness, "-o", exe])
    if rc != 0:
        fail(9, "the log filter's rule does not compile for the host:\n"
                + _head(err))
        return
    formats = set()
    for path in inputs.archives:
        if path.endswith(".a"):
            formats |= archive_formats(path)
    macs = sorted(f for f in formats if MAC_FORMAT.search(f))
    macs += [f.encode() for f in inputs.log_formats]
    if not macs:
        fail(9, "no archive holds a format that prints a MAC address, which "
                "the check is about")
        return
    proc = subprocess.run([exe], input="".join(f.hex() + "\n" for f in macs),
                          capture_output=True, text=True)
    verdicts = proc.stdout.split()
    if proc.returncode != 0 or len(verdicts) != len(macs):
        fail(9, "the log filter's rule did not answer")
        return
    missed = [f for f, v in zip(macs, verdicts) if v != "1"]
    if missed:
        shown = "; ".join(repr(f.decode(errors="replace")[:70])
                          for f in missed[:5])
        fail(9, f"{len(missed)} formats print a MAC address and the log "
                f"filter does not withhold them: {shown}")
        return
    lines.append(f"log: {len(macs)} formats that print a MAC address are all "
                 "withheld")


def _head(text, lines=12):
    kept = text.strip().splitlines()[:lines]
    return "\n".join("    " + line for line in kept)


def _rom_plain(scripts):
    names = set()
    for script in scripts:
        if os.path.basename(script) in ROM_SCRIPTS and os.path.isfile(script):
            names |= {n for n, _v in parse_assignments(script)[0]}
    return names


def _xtensa_info(body):
    for name, kind, _flags, _addr, offset, size in elf_sections(body):
        if name == ".xtensa.info":
            return body[offset:offset + size]
    return None


def _placement(map_path):
    """(output section, input section) of every input the link's map lists."""
    out_name = None
    placed = []
    for line in open(map_path, encoding="utf-8", errors="replace"):
        m = re.match(r"^\s*[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+\d+ (\.\S+)$",
                     line)
        if m:
            out_name = m.group(1)
            continue
        m = re.match(r"^\s*[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+\d+\s+.*:\("
                     r"(\.[^)\s]*)\)$", line)
        if m and out_name:
            placed.append((out_name, m.group(1)))
    return placed


def supplicant_stems(package):
    """The object names (without the build's hash) of the package's C units
    that are ESP-IDF's: the manifest's `c-sources` under the pinned files."""
    with open(os.path.join(package, "Saw.toml"), "rb") as f:
        manifest = tomllib.load(f)
    native = manifest["native"]["xtensa-esp-unknown-elf"]["c-sources"]
    return {os.path.splitext(os.path.basename(s))[0] for s in native
            if "/.espressif/" in "/" + s}


def _supplicant_sizes(inputs):
    """The report line for the bytes the link kept of ESP-IDF's supplicant
    units, by what the map says each input section is."""
    stems = inputs.supplicant
    kept = {"text": 0, "rodata": 0, "data": 0, "bss": 0}
    units = set()
    pattern = re.compile(r"^\s*[0-9a-f]+\s+[0-9a-f]+\s+([0-9a-f]+)\s+\d+\s+"
                         r"(?:\S*/)?[0-9a-f]+-([^/]+)\.o:\((\.[^)\s]*)\)$")
    with open(os.path.join(inputs.scratch, "radio.map"), encoding="utf-8",
              errors="replace") as f:
        for line in f:
            m = pattern.match(line)
            if not m or m.group(2) not in stems:
                continue
            size, section = int(m.group(1), 16), m.group(3)
            units.add(m.group(2))
            if section.startswith((".text", ".literal")):
                kept["text"] += size
            elif section.startswith(".rodata"):
                kept["rodata"] += size
            elif section.startswith(".bss"):
                kept["bss"] += size
            elif section.startswith(".data"):
                kept["data"] += size
    return (f"supplicant: {len(units)} of {len(stems)} units kept, .text "
            f"{kept['text']}, .rodata {kept['rodata']}, .data {kept['data']}, "
            f".bss {kept['bss']} bytes")


def _windowed(inputs, obj):
    """(functions, problems): every function of the object's code begins with
    `entry`, and none holds a call0 return or call."""
    rc, out, err = run([tool(inputs, "llvm-objdump"), "-d",
                        "--no-show-raw-insn", obj])
    if rc != 0:
        raise RadioLinkError(f"llvm-objdump {obj}: {err.strip()}")
    problems = []
    functions = 0
    skipping = False
    expect = None
    for line in out.splitlines():
        m = re.match(r"^Disassembly of section (\S+):", line)
        if m:
            skipping = m.group(1).startswith(".literal")
            expect = None
            continue
        if skipping:
            continue
        m = re.match(r"^[0-9a-f]+ <(\S+)>:$", line)
        if m:
            functions += 1
            expect = m.group(1)
            continue
        m = re.match(r"^\s+[0-9a-f]+:\s+(\S+)", line)
        if not m:
            continue
        mnemonic = m.group(1)
        if expect is not None:
            if mnemonic != "entry":
                problems.append(f"{expect} begins with {mnemonic}, not entry")
            expect = None
        if mnemonic in CALL0_MNEMONICS:
            problems.append(f"holds {mnemonic}")
    return functions, problems[:5]
