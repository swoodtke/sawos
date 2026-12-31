# An image with no `/etc/posixrun.list`.
== base clean
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
]
== says
general.toml: /etc/posixrun.list is None, not the shard's general.list
