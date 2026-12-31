# A runtime whose exports answer every failure through `answer`, and a
# function that is no export, which may return a bare tag.
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    return answer(TAG_INVALID, 0)
}

@export("__saw_rt_b")
func rt_b(status_out: Int) {
    answer_out(status_out, TAG_X, 0)
}

func helper() -> Int {
    return TAG_INVALID
}
== file kernel/sysapi/src/lib.saw
@export("__saw_rt_c")
func rt_c() -> Int {
    return 0
}
== file rt/common/src/deep/inner.saw
@export("__saw_rt_d")
func rt_d() -> Int {
    return answer(TAG_X, 0)
}
== says
