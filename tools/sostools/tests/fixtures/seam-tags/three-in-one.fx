# An export with all three forms: each is a finding, in the order of the lines.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a(status_out: Int) -> Int {
    status_out[0] = TAG_X
    if status_out == 0 {
        return TAG_INVALID
    }
    return -1
}
== says
answers.saw: __saw_rt_a: status_out[0] = TAG_X answers a failure with no raw code: use words.answer; answers.saw: __saw_rt_a: return TAG_INVALID answers a failure with no raw code: use words.answer; answers.saw: __saw_rt_a: return -1 answers a failure with no raw code: use words.answer
