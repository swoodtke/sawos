# Two links of one name to something that is not the shard's program: each is
# said, as the Python says it.
== base clean
== file tests/images/general.toml
[archive]
files = [
  { path = "/bin/t", package = "sawos:posix/libc-test/general" },
  { path = "/bin/sh", link = "/bin/toybox" },
  { path = "/libc-test/functional/a", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/t" },
  { path = "/libc-test/regression/p", link = "/bin/t" },
  { path = "/libc-test/functional/b", link = "/bin/sh" },
  { path = "/libc-test/functional/b", link = "/bin/sh" },
  { path = "/etc/posixrun.list", file = "sawos:posix/libc-test/general.list" },
]
== says
general.list: functional/b is linked in the image to something that is not the shard's program
general.list: functional/b is linked in the image to something that is not the shard's program
