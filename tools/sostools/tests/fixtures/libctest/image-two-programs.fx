# An image that holds two programs of libc-test.
== base clean
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/u", package = "sawos:posix/libc-test/math" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/general.list" },
]
== says
an image of libc-test holds one of its programs, not ['sawos:posix/libc-test/general', 'sawos:posix/libc-test/math']
