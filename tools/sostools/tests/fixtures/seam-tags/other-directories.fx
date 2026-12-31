# A bare tag in a file of a directory the check does not serve, and in a file
# that is no `.saw`: neither is read.
== base clean
== file rt/other/src/x.saw
@export("__saw_rt_x")
func rt_x() -> Int {
    return TAG_X
}
== file rt/stdport/src/notes.txt
@export("__saw_rt_x")
func rt_x() -> Int {
    return TAG_X
}
== says
