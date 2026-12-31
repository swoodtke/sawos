# A test in the list and the program and not linked in the image.
== base clean
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/general.list" },
]
== says
general.list: functional/a is in the list and the program's sources and not in the image's links
