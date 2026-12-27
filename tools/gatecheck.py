"""The check of `tools/gate.py`, which chooses between the short and the whole
run of a patch. Each scene is a repository made for it, set out as the server
sets one out: a `main` that has gained commits of the tracker's, and a patch's
commit in a detached worktree. The script runs there beside a stand-in for
`tools/suite_lock.sh`, which prints the command it is given and ends with a
status of its own, so what is held is the run that would have been made."""

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys

STATUS = 7
LOCK = ("#!/bin/sh\necho \"ran: $* (verdicts: ${SOS_VERDICTS:-none})\"\n"
        f"exit {STATUS}\n")
TREE = {"README.md": "a tree\n", "spec.md": "a rule\n",
        "docs/formats.md": "a format\n", "hal/b/ABI.md": "a fact\n",
        "kernel/main.saw": "// a comment\nfunc main() {}\n",
        "kernel/old.saw": "// some lines that a rename keeps\n" * 8,
        "docs/old.md": "some lines that a rename keeps\n" * 8,
        "templates/product/README.md": "a product\n",
        "posix/lib/upstream/README.md": "a release\n",
        "tests/motd/motd.md": "a message\n",
        ".sawtracker/docs/plan.md": "a plan\n"}
DOCS = {"README.md": "other\n", "docs/formats.md": "other\n",
        "hal/b/ABI.md": "other\n", "spec.md": "other\n"}
DOCS_LIST = [f"M {name}" for name in sorted(DOCS)]


def _env(**more):
    who = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
           for key, value in (("NAME", "t"), ("EMAIL", "t@t"))}
    # The gate that runs this check has a mode of its own.
    mine = {k: v for k, v in os.environ.items() if k != "SOS_VERDICTS"}
    return dict(mine, GIT_CONFIG_GLOBAL=os.devnull,
                GIT_CONFIG_NOSYSTEM="1", **who, **more)


def _git(where, *args):
    return subprocess.run(["git", "-C", where, *args], check=True,
                          capture_output=True, text=True,
                          env=_env()).stdout.strip()


def _write(where, files):
    """Write `files` below `where`; one whose text is None is removed."""
    for rel, body in files.items():
        path = os.path.join(where, rel)
        if body is None:
            os.remove(path)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)


def _commit(where, files):
    _write(where, files)
    _git(where, "add", "--all")
    _git(where, "commit", "--quiet", "--allow-empty", "-m", "a change")


def _script(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o755)


def _main_gains_code(repo, _tree):
    _commit(repo, {"kernel/main.saw": "// main's own\n"})


def _uncommitted(_repo, tree):
    _write(tree, {"kernel/main.saw": "// not committed\n"})


def _untracked(_repo, tree):
    _write(tree, {"kernel/new.saw": "// not committed\n"})


def _link(_repo, tree):
    os.remove(os.path.join(tree, "README.md"))
    os.symlink("kernel/main.saw", os.path.join(tree, "README.md"))
    _commit(tree, {})


def _no_main(repo, _tree):
    _git(repo, "branch", "-m", "main", "trunk")


def _apart(_repo, tree):
    _git(tree, "checkout", "--quiet", "--orphan", "apart")
    _commit(tree, {})


def _two_bases(repo, tree):
    """A patch and a `main` that each merged the other's first commit."""
    theirs, ours = _git(repo, "rev-parse", "main"), _git(tree, "rev-parse",
                                                         "HEAD")
    _git(repo, "merge", "--quiet", "--no-edit", ours)
    _git(tree, "merge", "--quiet", "--no-edit", theirs)


def _no_repository(_repo, tree):
    os.remove(os.path.join(tree, ".git"))


def _failing_git(step):
    """A `git` ahead of the real one that fails at the command `step`."""
    def change(_repo, tree):
        _script(os.path.join(tree, "bin", "git"),
                "#!/bin/sh\n"
                f"if [ \"$3\" = {step} ]; then echo broken >&2; exit 3; fi\n"
                f"exec '{shutil.which('git')}' \"$@\"\n")
    return change


# Each scene: what the patch writes, what else happens, the run it must get,
# what the first line must say, and the files listed after it.
SCENES = {
    "documents alone": (DOCS, None, "short", "only documents", DOCS_LIST),
    "a new and a deleted document":
        ({"drivers/x/README.md": "new\n", "docs/old.md": None}, None, "short",
         "only documents", ["D docs/old.md", "A drivers/x/README.md"]),
    "documents, and code on main since":
        (DOCS, _main_gains_code, "short", "only documents", DOCS_LIST),
    "documents and a source comment":
        ({**DOCS, "kernel/main.saw": "// another\nfunc main() {}\n"}, None,
         "whole", "kernel/main.saw is no document",
         sorted([*DOCS_LIST, "M kernel/main.saw"], key=lambda s: s[2:])),
    "a document renamed to source":
        ({"docs/old.md": None, "docs/old.saw": TREE["docs/old.md"]}, None,
         "whole", "docs/old.saw is no document",
         ["D docs/old.md", "A docs/old.saw"]),
    "source renamed to a document":
        ({"kernel/old.saw": None, "kernel/README.md": TREE["kernel/old.saw"]},
         None, "whole", "kernel/old.saw is no document",
         ["A kernel/README.md", "D kernel/old.saw"]),
    "a deleted source file":
        ({"README.md": "other\n", "kernel/old.saw": None}, None, "whole",
         "kernel/old.saw is no document",
         ["M README.md", "D kernel/old.saw"]),
    "no difference": ({}, None, "whole", "nothing differs", []),
    "the product template's document":
        ({"templates/product/README.md": "other\n"}, None, "whole",
         "is no document", ["M templates/product/README.md"]),
    "a vendored document":
        ({"posix/lib/upstream/README.md": "other\n"}, None, "whole",
         "is no document", ["M posix/lib/upstream/README.md"]),
    "a document where an import writes":
        ({"posix/lib/absent/ucb/README.md": "new\n"}, None, "whole",
         "is no document", ["A posix/lib/absent/ucb/README.md"]),
    "a Markdown file of a test":
        ({"tests/motd/motd.md": "other\n"}, None, "whole", "is no document",
         ["M tests/motd/motd.md"]),
    "a file of the tracker's":
        ({".sawtracker/docs/plan.md": "other\n"}, None, "whole",
         "is no document", ["M .sawtracker/docs/plan.md"]),
    "a name with a line's end in it":
        ({"kernel/a\nREADME.md": "new\n"}, None, "whole", "is no document",
         ["A 'kernel/a\\nREADME.md'"]),
    "a document made a link":
        ({}, _link, "whole", "README.md is no plain file", ["T README.md"]),
    "source changed and not committed":
        (DOCS, _uncommitted, "whole", "not committed", []),
    "source added and not committed":
        (DOCS, _untracked, "whole", "not committed", []),
    "no main": (DOCS, _no_main, "whole", "git merge-base failed", []),
    "a history apart from main's":
        (DOCS, _apart, "whole", "git merge-base failed", []),
    "a history that left main twice":
        (DOCS, _two_bases, "whole", "HEAD left main at 2 commits", []),
    "no repository":
        (DOCS, _no_repository, "whole", "git merge-base failed (128)", []),
    "git merge-base failing": (DOCS, _failing_git("merge-base"), "whole",
                               "git merge-base failed (3): broken", []),
    "git status failing": (DOCS, _failing_git("status"), "whole",
                           "git status failed (3): broken", []),
    "git diff-tree failing": (DOCS, _failing_git("diff-tree"), "whole",
                              "git diff-tree failed (3): broken", []),
    "no git": (DOCS, None, "whole", "git did not run", []),
    "the run at night": (DOCS, None, "whole", "every case, at night", []),
    "every verdict doubted":
        ({"kernel/main.saw": "// another\n"}, None, "whole",
         "kernel/main.saw is no document", ["M kernel/main.saw"]),
}

# The scenes with arguments, with an environment of their own, and with
# another mode of the verdicts than their run's own.
ARGUMENTS = {"the run at night": ["--night"]}
ENVIRONMENT = {"every verdict doubted": {"SOS_VERDICTS": "off"}}
MODES = {"the run at night": "whole", "every verdict doubted": "off"}

# A script with one rule broken: the edit, and the scenes it must then get the
# wrong run in.
MUTANTS = (
    ('return True, "only', 'return False, "only', ["documents alone"]),
    ("if not document(path):", "if False:",
     ["documents and a source comment", "a file of the tracker's",
      "a name with a line's end in it"]),
    ('"--no-renames",', '"--no-renames", "--diff-filter=d",',
     ["source renamed to a document", "a deleted source file"]),
    ('"--no-renames",', '"--no-renames", "--diff-filter=a",',
     ["a document renamed to source"]),
    ("if not files:", "if False:", ["no difference"]),
    ("short, why = False, f\"cannot", "short, why = True, f\"cannot",
     ["no main", "a history apart from main's",
      "a history that left main twice", "no repository",
      "git merge-base failing", "git status failing", "git diff-tree failing",
      "no git", "source changed and not committed"]),
    ("if git(\"status\", \"--porcelain\", \"--untracked-files=all\"):",
     "if False:",
     ["source changed and not committed", "source added and not committed"]),
    ('"--untracked-files=all"', '"--untracked-files=no"',
     ["source added and not committed"]),
    ("d.startswith(\".\") or d in NOT_DOCUMENTS", "d.startswith(\".\")",
     ["the product template's document", "a vendored document",
      "a document where an import writes"]),
    ('"builtins", "absent")', '"builtins")',
     ["a document where an import writes"]),
    ("and where in ([], [\"docs\"])", "",
     ["a Markdown file of a test"]),
    ("if not set(modes)", "if False and not set(modes)",
     ["a document made a link"]),
    ('git("merge-base", "--all", MAIN, "HEAD")', 'git("rev-parse", MAIN)',
     ["documents alone", "documents, and code on main since"]),
    ("        if night:\n", "        if False:\n", ["the run at night"]),
)

# A script that makes the right run and gives it the wrong mode.
WRONG_MODES = (
    ('"whole" if night else "gate"', '"gate"', "the run at night"),
    ('"whole" if night else "gate"', '"whole"', "a deleted source file"),
    ("    if not short:\n", "    if False:\n", "a deleted source file"),
    ('os.environ.setdefault("SOS_VERDICTS", "whole" if night else "gate")',
     'os.environ["SOS_VERDICTS"] = "gate"', "every verdict doubted"),
)


def _judge(scratch, name, text):
    """Make the scene `name` in `scratch`, run the script `text` there, and
    answer the run it chose and what is wrong with it, or None."""
    files, more, want, says, listed = SCENES[name]
    repo, tree = os.path.join(scratch, "clone"), os.path.join(scratch, "patch")
    os.makedirs(repo)
    _git(repo, "init", "--quiet", "--initial-branch=main")
    with open(os.path.join(repo, ".git", "info", "exclude"), "w") as f:
        f.write("/bin/\n/tools/\n")
    _commit(repo, TREE)
    _git(repo, "worktree", "add", "--quiet", "--detach", tree)
    _commit(tree, files)
    _commit(repo, {".sawtracker/events/1.md": "an event\n"})
    if more is not None:
        more(repo, tree)
    script = os.path.join(tree, "tools", "gate.py")
    _script(script, text)
    _script(os.path.join(tree, "tools", "suite_lock.sh"), LOCK)
    path = "" if name == "no git" else os.pathsep.join(
        [os.path.join(tree, "bin"), os.environ["PATH"]])
    # A scene with no repository must not find one above it.
    done = subprocess.run([sys.executable, script, *ARGUMENTS.get(name, ())],
                          capture_output=True, text=True, cwd=scratch,
                          timeout=60,
                          env=_env(PATH=path, **ENVIRONMENT.get(name, {}),
                                   GIT_CEILING_DIRECTORIES=scratch))
    first, *rest = done.stdout.split("\n") if done.stdout else [""]
    run = first.removeprefix("gate: the ").split(" ")[0]
    targets = {"short": "sos-docs",
               "whole": "sos-test sos-smoke-esp32s3 sos-smoke-esp32"}[want]
    mode = "none" if want == "short" else MODES.get(name, "gate")
    good = (run == want and says in first and done.returncode == STATUS
            and rest == [*(f"gate:   {line}" for line in listed),
                         f"ran: make {targets} (verdicts: {mode})", ""])
    return run, None if good else (
        f"{name}: not the {want} run that says `{says}`, but "
        f"({done.returncode}) {(done.stdout + done.stderr).strip()}")


def _judge_all(scratch, scenes):
    """`_judge` for each name and script of `scenes`, in their order."""
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(
            lambda at: _judge(os.path.join(scratch, str(at)), *scenes[at]),
            range(len(scenes))))


def check(root, scratch):
    """Hold the tree's script to every scene. Answers what was wrong, a line
    for each."""
    with open(os.path.join(root, "tools", "gate.py"), encoding="utf-8") as f:
        text = f.read()
    return [wrong for _run, wrong in _judge_all(
        scratch, [(name, text) for name in SCENES]) if wrong]


def check_red(root, scratch):
    """Hold each script of `MUTANTS` to getting the wrong run in its scenes.
    Answers what was wrong, a line for each."""
    with open(os.path.join(root, "tools", "gate.py"), encoding="utf-8") as f:
        text = f.read()
    out, broken = [], []
    for old, new, names in MUTANTS:
        if text.count(old) != 1:
            out.append(f"tools/gate.py holds {old!r} {text.count(old)} times")
            continue
        broken += [(name, text.replace(old, new), old, new) for name in names]
    runs = _judge_all(scratch, [made[:2] for made in broken])
    for (name, _text, old, new), (run, wrong) in zip(broken, runs):
        if {run, SCENES[name][2]} != {"short", "whole"}:
            out.append(f"a script with {new!r} for {old!r} did not get the "
                       f"wrong run in the scene `{name}`: {wrong or run}")
    moded = []
    for old, new, name in WRONG_MODES:
        if text.count(old) != 1:
            out.append(f"tools/gate.py holds {old!r} {text.count(old)} times")
        else:
            moded.append((name, text.replace(old, new)))
    for (name, _text), (run, wrong) in zip(moded, _judge_all(
            os.path.join(scratch, "modes"), moded)):
        if run != SCENES[name][2] or wrong is None:
            out.append("a script that gives the wrong mode was not found out "
                       f"in the scene `{name}`: {wrong or run}")
    return out


def _shipped(root, document):
    """Each TOML file that names a document in a string: an image that ships
    one, or a build that takes one in."""
    done = subprocess.run(
        ["git", "-C", root, "grep", "--untracked", "-nIE", r"\.md[\"']", "--",
         "*.toml"], capture_output=True, text=True)
    if done.returncode not in (0, 1):
        return [f"git grep failed: {done.stderr.strip()}"]
    out = []
    for line in done.stdout.splitlines():
        rel, number, text = line.split(":", 2)
        code = text.split("#")[0]
        out += [f"{rel}:{number} takes in {name}, which tools/gate.py has as "
                "a document"
                for name in re.findall(r"[\"'](?:sawos:)?([^\"']+\.md)[\"']",
                                       code)
                if document(os.path.normpath(name))
                or document(os.path.normpath(
                    os.path.join(os.path.dirname(rel), name)))]
    return out


# The programs that name a Markdown file: the two whose tests read one, which
# `make sos-docs` runs, and the choice's own.
READERS = ("tools/casefiles.py", "tools/sosimage/tests/format_doc.saw",
           "tools/gate.py", "tools/gatecheck.py")


def _reads(root):
    """Each tool in Python and each test in Saw, `READERS` aside, that names a
    Markdown file in a string, so that a test which begins to read a document
    is not left out of the short run. A document under `.sawlang` is the
    toolchain's: only a new pin changes it, which is no document."""
    done = subprocess.run(
        ["git", "-C", root, "grep", "--untracked", "-nIE",
         r"[\"'][^\"' ]*\.md[\"']", "--", "*.py", ":(glob)**/tests/**/*.saw"],
        capture_output=True, text=True)
    if done.returncode not in (0, 1):
        return [f"git grep failed: {done.stderr.strip()}"]
    out = []
    for line in done.stdout.splitlines():
        rel, number, text = line.split(":", 2)
        named = re.findall(r"[\"']([^\"' ]*\.md)[\"']", text)
        ours = [name for name in named
                if not re.match(r"(\.\./)*\.sawlang/", name)]
        if ours and rel not in READERS:
            out.append(f"{rel}:{number} names a Markdown file: a test that "
                       "reads one goes into `make sos-docs`, and the program "
                       "into READERS of tools/gatecheck.py")
    return out


def check_tree(root, scratch):
    """Hold the script to the tree around it: the server runs it, `make` has
    the targets it names, no TOML file takes in a document and no program but
    `READERS` names one, with a file that does as each one's red case."""
    import gate
    out = []
    with open(os.path.join(root, ".sawtracker", "tests.json"),
              encoding="utf-8") as f:
        tests = json.load(f)
    if tests["command"] != ["tools/gate.py"]:
        out.append(".sawtracker/tests.json does not run tools/gate.py")
    lock = "tools/suite_lock.sh"
    for key, want in (("command", ["tools/gate.py", "--night"]),
                      ("cleanup", [lock, "release-if", "--run"]),
                      ("idle_check", [lock, "free"])):
        if tests.get("periodic", {}).get(key) != want:
            out.append(f".sawtracker/tests.json's run at night has not the "
                       f"{key} {want}")
    with open(os.path.join(root, "Makefile"), encoding="utf-8") as f:
        makefile = f.read()
    out += [f"the Makefile has no target {target}"
            for target in (*gate.SHORT, *gate.WHOLE)
            if not re.search(rf"^{target}:", makefile, re.M)]
    out += _shipped(root, gate.document) + _reads(root)
    os.makedirs(scratch)
    _git(scratch, "init", "--quiet")
    _write(scratch, {"tests/images/a.toml":
                     '# "spec.md"\nfile = "sawos:README.md"\n'
                     'other = "sawos:tests/motd/motd.md"\n'})
    want = ["tests/images/a.toml:2 takes in README.md, which tools/gate.py "
            "has as a document"]
    if _shipped(scratch, gate.document) != want:
        out.append("a TOML file that ships a document is not found: "
                   f"{_shipped(scratch, gate.document)}")
    _write(scratch, {"tools/gate.py": 'A = "README.md"\n',
                     "tools/reader.py": 'A = "docs/plan.md"\n',
                     "tools/x/tests/deep/reader.saw": 'let a = "spec.md"\n',
                     "tools/x/src/reader.saw": 'let a = "spec.md"\n',
                     "tools/x/tests/pin.saw": 'let a = "../../.sawlang/A.md"\n',
                     "tools/x/tests/two.saw":
                     'let a = ["../../.sawlang/A.md", "spec.md"]\n',
                     "tools/x/tests/up.saw": 'let a = "../../sawlang/A.md"\n',
                     "tools/talk.py": "# spec.md's first part\n"})
    found = [line.split(" ")[0] for line in _reads(scratch)]
    if found != ["tools/reader.py:1", "tools/x/tests/deep/reader.saw:1",
                 "tools/x/tests/two.saw:1", "tools/x/tests/up.saw:1"]:
        out.append(f"a program that names a document is not found: {found}")
    return out
