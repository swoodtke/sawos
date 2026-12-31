# Findings in a subdirectory, in each served directory and in two files of one
# directory: the files of a directory in byte order, its subdirectories after
# them, the served directories in the order the check names them.
== base clean
== file rt/stdport/src/b.saw
@export("__saw_rt_b")
func rt_b() -> Int {
    return TAG_B
}
== file rt/stdport/src/a.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    return TAG_A
}
== file rt/stdport/src/sub/s.saw
@export("__saw_rt_s")
func rt_s() -> Int {
    return TAG_S
}
== file kernel/sysapi/src/lib.saw
@export("__saw_rt_c")
func rt_c() -> Int {
    return TAG_C
}
== file rt/common/src/deep/inner.saw
@export("__saw_rt_d")
func rt_d() -> Int {
    return TAG_D
}
== says
a.saw: __saw_rt_a: return TAG_A answers a failure with no raw code: use words.answer; b.saw: __saw_rt_b: return TAG_B answers a failure with no raw code: use words.answer; s.saw: __saw_rt_s: return TAG_S answers a failure with no raw code: use words.answer; lib.saw: __saw_rt_c: return TAG_C answers a failure with no raw code: use words.answer; inner.saw: __saw_rt_d: return TAG_D answers a failure with no raw code: use words.answer
