"""The seams std asks of the runtime, held to the list of them that
`rt/stdport/src/unsupported.saw` answers as unsupported.

Every module of the toolchain's std is read but the sockets' (`net.saw`), which
a program that names one does not link, and the two accessors of the program's
arguments, which the compiler emits into each hosted program itself.

A program is one image, so every command of one links with every seam that any
of them reaches: a release of the toolchain whose std asks for one seam more
stops them all at the link, and this check finds it by its name before that.

`check` holds these:
  - each seam the modules' `extern "C"` blocks name, but for the ones the
    runtime serves beside (`exports` of the tree), is in the list;
  - each entry of the list is a seam one of the modules asks for, so that
    an entry whose family has a real answer is taken out;
  - no seam is both in the list and served elsewhere.

`check_red` holds each of those comparisons to a text that breaks it.
"""

import os
import re
import tempfile

LEFT_OUT = ("net.saw",)
COMPILER_EMITTED = frozenset(("__saw_rt_get_argc", "__saw_rt_get_argv"))
LIST = os.path.join("rt", "stdport", "src", "unsupported.saw")
SERVED = ("rt/stdport/src", "kernel/sysapi/src", "rt/common/src")

_EXTERN = re.compile(r'extern\s+"C"\s*\{(.*?)\n\}', re.S)
_NAME = re.compile(r"\bfunc\s+(__saw_rt_[a-z0-9_]+)\s*\(")
_EXPORT = re.compile(r'@export\("(__saw_rt_[a-z0-9_]+)"\)')


class SeamsError(Exception):
    pass


def asked(texts):
    """The seams the externs of the modules' `texts` name."""
    names = set()
    for text in texts:
        for block in _EXTERN.findall(text):
            names.update(_NAME.findall(block))
    return names - COMPILER_EMITTED


def modules(std_dir):
    """The files of std whose seams are held to the list."""
    return sorted(m for m in os.listdir(std_dir)
                  if m.endswith(".saw") and m not in LEFT_OUT)


def exports(text):
    """The seams a file of the runtime defines."""
    return set(_EXPORT.findall(text))


def problems(asked_by_std, listed, served):
    """What is wrong with the three sets, as lines."""
    out = []
    for name in sorted(asked_by_std - listed - served):
        out.append(f"std asks for `{name}`, which nothing defines: add it to "
                   f"{LIST}")
    for name in sorted(listed - asked_by_std):
        out.append(f"`{name}` is in {LIST} and no module of std asks for it")
    for name in sorted(listed & served):
        out.append(f"`{name}` is in {LIST} and is served elsewhere too")
    return out


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _served(tree):
    names = set()
    for rel in SERVED:
        root = os.path.join(tree, rel)
        for base, _dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(base, name)
                if name.endswith(".saw") and path != os.path.join(tree, LIST):
                    names |= exports(_read(path))
    return names


def check(tree, std_dir):
    """Raise `SeamsError` naming each seam that the list and std disagree on."""
    texts = [_read(os.path.join(std_dir, m)) for m in modules(std_dir)]
    found = problems(asked(texts), exports(_read(os.path.join(tree, LIST))),
                     _served(tree))
    if found:
        raise SeamsError("; ".join(found))


def check_red():
    """Each comparison refuses the text that breaks it."""
    std = ['extern "C" {\n    func __saw_rt_a(x: Int) -> Int\n'
           '    func __saw_rt_b() safe\n}\n']
    base = asked(std)
    if base != {"__saw_rt_a", "__saw_rt_b"}:
        raise SeamsError(f"the externs of a module were read as {base}")
    emitted = asked(['extern "C" {\n    func __saw_rt_get_argc() safe\n'
                     '    func __saw_rt_c()\n}\n'])
    if emitted != {"__saw_rt_c"}:
        raise SeamsError(f"the compiler's accessors were read as {emitted}")
    if problems(base, {"__saw_rt_a"}, {"__saw_rt_b"}):
        raise SeamsError("a list and a served seam that cover std were refused")
    with tempfile.TemporaryDirectory() as d:
        for name in ("net.saw", "env.saw", "terminal.saw", "notes.txt"):
            with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                f.write("")
        if modules(d) != ["env.saw", "terminal.saw"]:
            raise SeamsError(f"the modules read were {modules(d)}: every "
                             f"module of std but the sockets' is held to the list")
    cases = [
        ("a seam std asks for that nothing defines",
         problems(base, {"__saw_rt_a"}, set()), "__saw_rt_b"),
        ("an entry no module asks for",
         problems(base, {"__saw_rt_a", "__saw_rt_c"}, {"__saw_rt_b"}),
         "__saw_rt_c"),
        ("a seam in the list and served elsewhere",
         problems(base, {"__saw_rt_a", "__saw_rt_b"}, {"__saw_rt_b"}),
         "served elsewhere"),
    ]
    for what, found, text in cases:
        if not any(text in line for line in found):
            raise SeamsError(f"{what} was not refused: {found}")
