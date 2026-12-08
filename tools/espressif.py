#!/usr/bin/env python3
"""Espressif's radio libraries and ROM scripts, located by pin.

The radio package links against files of one ESP-IDF release: the Wi-Fi, PHY,
coexistence and BLE archives, the mask ROM's linker scripts and three headers
the adapter tables follow. They are Espressif's, about 4 MB of binary, so the
tree does not carry them; `espressif.pin` names each by repository, commit,
path and SHA-256, as `sawlang.pin` names the toolchain, and this module puts
them in one directory.

RESOLUTION ORDER, as `tools/toolchain.py` resolves a toolchain:

  1. `SAWOS_ESPRESSIF_ROOT=/dir` names a directory that holds every file at
     `NAME/PATH` (the pin says which). It is never fetched into or written.
  2. Otherwise a cache, `SAWOS_ESPRESSIF_CACHE` or
     `~/.cache/sawos-espressif`, holds them under the pin's `idf_commit`; each
     file it lacks is fetched by its repository's commit over HTTPS.

Either way every file is held to its SHA-256. A file whose digest differs is a
refusal that names the file, both digests and the directory; nothing is healed
or replaced behind the refusal. A file that cannot be fetched, with no network
or no cache, is a refusal naming the file and the address.

`SAWOS_ESPRESSIF_URL` replaces the address template (`{slug}`, `{commit}`,
`{path}`) and the proxy variables: the runner's fixtures serve the files from a
local port with it, so none of their fetches reaches the network.

The tree reaches the directory through `.espressif`, a link at its root that
the runner points at the resolved directory (`link`), as it points `.sawlang`
at the toolchain.

Usage: `python3 tools/espressif.py` resolves, links `.espressif` and prints the
directory.
"""

import hashlib
import os
import sys
import urllib.error
import urllib.request

PIN_FILE = "espressif.pin"
ROOT_ENV = "SAWOS_ESPRESSIF_ROOT"
CACHE_ENV = "SAWOS_ESPRESSIF_CACHE"
# A template that replaces `RAW_URL`, for the runner's fixtures: they serve the
# files from a local port, so nothing of theirs reaches the network. A fetch
# from it also ignores the proxy variables.
URL_ENV = "SAWOS_ESPRESSIF_URL"
DEFAULT_CACHE = os.path.join("~", ".cache", "sawos-espressif")
LINK_NAME = ".espressif"

# Where a file of a repository is served from, by commit.
RAW_URL = "https://raw.githubusercontent.com/{slug}/{commit}/{path}"
FETCH_TIMEOUT_S = 120
FETCH_ATTEMPTS = 3


class EspressifError(Exception):
    """The files cannot be had as the pin names them; the message says why and
    what to do about it."""


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Pin:
    """What `espressif.pin` names: the release, the repositories and the files.

    `files` is a list of (name, path, sha256, bytes); a file is at
    `<dir>/<name>/<path>`. `repos` maps a name to (owner/repository, commit).
    """

    def __init__(self, path, tag, commit, repos, files):
        self.path = path
        self.tag = tag
        self.commit = commit
        self.repos = repos
        self.files = files

    def rel(self, name, path):
        """A file's place under a directory, the one name for it everywhere."""
        return f"{name}/{path}"



def read_pin(root=None):
    """Parse `<root>/espressif.pin`. A malformed line is a refusal, because a
    pin nobody can read is a pin nobody is checking."""
    path = os.path.join(root or _repo_root(), PIN_FILE)
    if not os.path.isfile(path):
        raise EspressifError(f"no {PIN_FILE} at {path}")
    tag = commit = None
    repos = {}
    files = []
    with open(path, encoding="utf-8") as f:
        for number, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, eq, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not eq or len(value) < 2 or value[0] != '"' or value[-1] != '"':
                raise EspressifError(
                    f"{path}:{number}: not `key = \"value\"`: {line!r}")
            value = value[1:-1]
            words = value.split()
            if key == "idf_tag":
                tag = value
            elif key == "idf_commit":
                commit = value
            elif key == "repo":
                if len(words) != 3:
                    raise EspressifError(
                        f"{path}:{number}: a repo is `NAME OWNER/REPOSITORY "
                        f"COMMIT`: {value!r}")
                repos[words[0]] = (words[1], words[2])
            elif key == "file":
                if len(words) != 4 or not words[3].isdigit() \
                        or len(words[2]) != 64:
                    raise EspressifError(
                        f"{path}:{number}: a file is `NAME PATH SHA256 "
                        f"BYTES`: {value!r}")
                files.append((words[0], words[1], words[2], int(words[3])))
            else:
                raise EspressifError(
                    f"{path}:{number}: unknown key {key!r}")
    if not tag or not commit:
        raise EspressifError(f"{path} names no idf_tag and idf_commit")
    for name, _path, _sha, _size in files:
        if name not in repos:
            raise EspressifError(
                f"{path}: a file is in {name!r}, which no repo line names")
    return Pin(path, tag, commit, repos, files)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify(directory, pin):
    """Hold every file of the pin, in `directory`, to its digest; a missing
    file or a differing one is a refusal naming it."""
    for name, path, want, size in pin.files:
        full = os.path.join(directory, name, path)
        if not os.path.isfile(full):
            raise EspressifError(
                f"{pin.rel(name, path)} is missing from {directory}")
        got = sha256_of(full)
        if got != want:
            raise EspressifError(
                f"{pin.rel(name, path)} in {directory} has SHA-256 {got}, "
                f"and {PIN_FILE} says {want}")
        if os.path.getsize(full) != size:
            raise EspressifError(
                f"{pin.rel(name, path)} in {directory} is "
                f"{os.path.getsize(full)} bytes, and {PIN_FILE} says {size}")


def _fetch(url, direct):
    last = None
    for _attempt in range(FETCH_ATTEMPTS):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "sawos-espressif"})
            opener = urllib.request.build_opener(
                *([urllib.request.ProxyHandler({})] if direct else []))
            with opener.open(request, timeout=FETCH_TIMEOUT_S) as reply:
                return reply.read()
        except urllib.error.HTTPError as e:
            # A missing file stays missing; do not ask again.
            raise EspressifError(f"{url}: {e}")
        except (urllib.error.URLError, OSError) as e:
            last = e
    raise EspressifError(f"{url}: {last}")


def _fill(directory, pin, env):
    """Fetch what `directory` lacks, each file held to its digest before it is
    put in place; a file already there is left for `verify`."""
    for name, path, want, _size in pin.files:
        full = os.path.join(directory, name, path)
        if os.path.exists(full):
            continue
        slug, commit = pin.repos[name]
        template = env.get(URL_ENV)
        url = (template or RAW_URL).format(slug=slug, commit=commit, path=path)
        try:
            data = _fetch(url, bool(template))
        except EspressifError as e:
            raise EspressifError(
                f"cannot fetch {pin.rel(name, path)}: {e}; the cache "
                f"{directory} does not hold it. Fetch it with network access "
                f"once, or name a directory that does with {ROOT_ENV}")
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            raise EspressifError(
                f"{pin.rel(name, path)} fetched from {url} has SHA-256 "
                f"{got}, and {PIN_FILE} says {want}")
        os.makedirs(os.path.dirname(full), exist_ok=True)
        part = full + ".part"
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, full)


def cache_dir(pin, env):
    base = os.path.expanduser(env.get(CACHE_ENV) or DEFAULT_CACHE)
    return os.path.join(base, pin.commit)


def resolve(root=None, env=None):
    """The directory that holds the pin's files, every one verified."""
    pin = read_pin(root)
    env = os.environ if env is None else env
    named = env.get(ROOT_ENV)
    if named:
        named = os.path.abspath(os.path.expanduser(named))
        if not os.path.isdir(named):
            raise EspressifError(f"{ROOT_ENV} names {named}, which is not a "
                                 "directory")
        verify(named, pin)
        return named
    directory = cache_dir(pin, env)
    _fill(directory, pin, env)
    verify(directory, pin)
    return directory


def link(root=None, env=None):
    """Resolve, then point `<root>/.espressif` at the directory; answers it."""
    root = root or _repo_root()
    directory = resolve(root, env)
    at = os.path.join(root, LINK_NAME)
    if os.path.islink(at) or os.path.exists(at):
        if os.path.islink(at) and os.readlink(at) == directory:
            return directory
        if not os.path.islink(at):
            raise EspressifError(f"{at} exists and is not a link; remove it")
        os.unlink(at)
    os.symlink(directory, at)
    return directory


def main(argv):
    try:
        directory = link()
    except EspressifError as e:
        print(f"espressif: {e}", file=sys.stderr)
        return 1
    print(directory)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
