# An image whose `/etc/posixrun.list` is another shard's.
== base clean
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/math.list" },
]
== says
general.toml: /etc/posixrun.list is sawos:posix/libc-test/math.list, not the shard's general.list
