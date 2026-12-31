# The second export of a file answers by a bare tag; the first does not.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    return answer(TAG_INVALID, 0)
}

@export("__saw_rt_b")
func rt_b() -> Int {
    return TAG_BUSY
}
== says
answers.saw: __saw_rt_b: return TAG_BUSY answers a failure with no raw code: use words.answer
