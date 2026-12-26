# toybox

toybox 0.8.15 (0BSD, `upstream/LICENSE`), vendored as a Blade package of
compiled C for aarch64: one program, `/bin/toybox`, which musl and the POSIX
backend (`posix/musl`, `posix/rt`) run under, and whose commands the image's
archive makes hard links to. `VENDOR.toml` is the pin; `tools/vendor` holds the
tree to it.

## What is here

- `upstream/`: the part of the release the package takes, byte for byte: the
  build's scripts, `lib/`, every command's source under `toys/`, toybox's own
  `tests/`, and the entry point, its headers and the licence.
  `upstream.sha256` has the SHA-256 of each file. `kconfig/`, the editor of
  `make menuconfig`, is left out: it is the release's one part under the GPL,
  and the package's build does not read it.
- `patches/spawn.patch`: everything this tree changes in toybox, held by
  its digest and by the files it changes. toybox is built for no-MMU
  (`CONFIG_TOYBOX_FORCE_NOMMU`), where every child is a `vfork` and then code
  run in the child, and a process here has no `vfork` (nor `fork`). The patch
  computes in the parent what that code did and calls `posix_spawn`:
  - `xpopen_setup` (`lib/xwrap.c`) makes the redirection of a child's stdin
    and stdout file actions, and its callback becomes a function that spawns
    (`pid_t (*spawn)(char **argv, posix_spawn_file_actions_t *fa)`). The new
    `xspawn` is `xexec` as a spawn: `posix_spawnp` of `argv`, or, for a null
    `argv`, `posix_spawn` of `TOYBOX_SELF` with `argv[0][0]`'s high bit set,
    which is how toybox starts a copy of itself. A spawn that fails says so as
    `xexec` does and returns minus the status a child would have ended with
    (126, or 127 for a missing command or a failed re-run), which `xwaitpid`
    hands back in place of a wait.
  - toysh (`toys/pending/sh.c`): `sh_spawn` in place of `sh_exec` as the
    callback of `run_command`, and `subshell_spawn` in place of
    `subshell_callback`. A subshell is `/bin/toybox` run again, and its state
    comes down a pipe the shell makes at `SUBSHELL_FD`. Upstream's fd for
    that is 254; a process here has room for 128 fds, so it is 127. A command
    or a subshell whose spawn fails has no process, and holds the exit status
    a child would have ended with. In the background it is a job that has
    ended, which `wait` takes as it takes one whose process exited: `wait_job`
    and `wait` by name look for a job with no process first, since no
    `waitpid` returns it. `take_job` removes a job from the table; upstream
    moves the entries after it by a count of bytes, which loses one of three
    or more.
  - `toys/posix/xargs.c` spawns its command with `/dev/null` (or `/dev/tty`
    for `-o`) as stdin through `posix_spawn_file_actions_addopen`.
  - `toys/other/setsid.c`, run by a process that leads a group already, spawns
    its command with `POSIX_SPAWN_SETSID` (`toybox_setsid_leader`). What `-c`
    and `-d` ask of the terminal the parent asks, once the command has started.
  - `toys/posix/find.c` keeps 4096 bytes of `ARG_MAX` for the words of an
    `-exec ... {} +` command that it does not count, as `xargs` does.

  Every child of toysh takes `SIGINT` by default (`POSIX_SPAWN_SETSIGDEF`).
  Upstream's no-MMU child, reading the shell's own flag in the memory it
  shares, leaves it ignored when the shell is interactive, so `^C` would not
  end a command typed at a prompt. A toybox command sets every signal to
  default as it starts (`toy_exec_which` in `main.c`), so the rule shows only
  on a program that is not one: `posix/tests/sigprobe`, which `toybox_sigint`
  runs.

  That holds for a command in the background too (`command &`), which is in the
  shell's own group: `^C` ends it with the one in front, where POSIX has a shell
  without job control start it with `SIGINT` ignored
  (`toybox_sigint_background`). A program in a session of its own is out of the
  terminal's reach. `setsid COMMAND &` starts one
  (`toybox_setsid`).

  The patch also mends faults of upstream's toysh, with no-MMU or without, that
  a script or a prompt meets:
  - A block in the background (`( ... ) &`) is a job with no words, which
    `jobs`, the prompt's report of an ended job and `wait NAME` read through a
    null pointer. It is listed as `( ... )`, and a wait by name passes over it.
    A listing is the whole line (upstream's `jobs` prints its last word alone),
    and a job that has ended with status 0 says `Done`, not `Run`.
  - A command's redirections are undone in the shell once the command has run
    or its process is started (`end_fcall`). Upstream undoes them when the
    process is reaped, so the shell's own output went to the file of a
    background command until then, and stayed there for good after two such
    jobs were reaped in the order they started; and `cmd > file | cat` waited
    on itself for ever, the shell holding the pipe's write end.
  - The shell of a `$( )` is waited for as it ends, and is no zombie. Its
    status is `$?` after a command that is only assignments and redirections,
    as POSIX has it; upstream's is 0.
  - A script's background job that ends before the script waits for it stays in
    the job table with its status until `wait` takes it. Upstream reaps it
    after the next command and drops the status. A prompt reports it and lets
    it go, as upstream does.
- `patched/`: `upstream/` less `tests/`, with the patch applied. It is the tree
  the package compiles, and the tree toybox's scripts read. Never edit it:
  change the patch and run the import.
- `miniconfig` and `generated/`: the configuration (`CONFIG_` symbols, the
  commands of the image and `TOYBOX_FLOAT`, which `seq` needs) and the
  headers toybox's own scripts make of it (`config.h`, `flags.h`,
  `globals.h`, `help.h`, `newtoys.h`, `tags.h`).
- `Saw.toml`, `src/main.saw`: the build. `TOYBOX_SELF` is defined as
  `/bin/toybox`, the path the image's archive holds the program at.
  `src/main.saw` imports the backend into the image. `__linux__` is defined,
  since the target is not a Linux one and toybox reads the Linux system
  headers by it.

## The configuration

`miniconfig` names the symbols; `generated/` is what its build makes. To change
the commands, edit `miniconfig`, list the command's source in `Saw.toml`'s
`c-sources`, and run the import (below). A command that starts a child other
than through `xpopen_setup`, `xspawn` or toysh needs the same conversion as
`xargs` had: `XVFORK` stays in `lib/xwrap.c`, and a program that reaches it
fails at its first run, since `vfork` answers `ENOSYS`.

## Re-importing

Nothing here reaches the network, and neither does the tool. Fetch and unpack
the release outside the tree, check the tarball, and run the tool on the
unpacked directory:

    curl -fsSLO https://landley.net/toybox/downloads/toybox-0.8.15.tar.gz
    echo "44e2bab43dfe2c171743297631ce558c6d9ed38b87a66fd751cef617574b375e  toybox-0.8.15.tar.gz" | shasum -a 256 -c -
    tar -xzf toybox-0.8.15.tar.gz

    # in tools/vendor: blade build
    vendor toybox import toybox-0.8.15 posix/toybox

`import` holds the release to `upstream.sha256` (each file and each digest) and
the patch to its digest, then in a scratch directory applies the patch and runs
toybox's scripts, and only then replaces `upstream/`, `patched/` and
`generated/` whole. A hunk that does not fit the file it changes stops the
import and names the patch, as does a file the patch changes that `touches` does
not list, or the reverse. Which files it changes is read off the two trees, the
release's and the patched one, and not off the patch. The scripts need `sh`,
`bash` and a C compiler on the host; they build a host `toybox` whose `sed` the
rest of the generation uses, so the host's own `sed` does not matter.

For a new release, change `[release]` in `VENDOR.toml` and run `vendor toybox
pin` on the unpacked tree first, which writes `upstream.sha256`; then make the
patch fit (toysh is in `pending`, and changes upstream), record its new
digest in `[patch]`, run the import, and review the diff.

`vendor toybox check posix/toybox` holds the vendored tree to the pin, the
patch to its digest and to the files `touches` lists, and `patched/` and
`generated/` to what the import writes.
The runner runs it, and refuses an edited upstream file, an edited patched file,
an edited header and a hunk that does not apply, each by name.
