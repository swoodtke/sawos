# An export whose name has a capital is not one the check reads, as the Python
# reads it: its bare tag passes.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_A")
func rt_a() -> Int {
    return TAG_INVALID
}
== says
