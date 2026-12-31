# An export that returns a bare tag.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    return TAG_INVALID
}
== says
answers.saw: __saw_rt_a: return TAG_INVALID answers a failure with no raw code: use words.answer
