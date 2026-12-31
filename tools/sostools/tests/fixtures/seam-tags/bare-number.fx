# An export that returns a bare negative number.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    return -22
}
== says
answers.saw: __saw_rt_a: return -22 answers a failure with no raw code: use words.answer
