# An export that stores a bare tag in its status word.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    status_out[0] = TAG_INVALID
}
== says
answers.saw: __saw_rt_a: status_out[0] = TAG_INVALID answers a failure with no raw code: use words.answer
