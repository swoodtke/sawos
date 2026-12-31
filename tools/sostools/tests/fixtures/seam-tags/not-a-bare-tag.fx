# Returns that are not bare tags: a number that is not negative, a call that
# holds a tag, and a tag that is only a prefix.
== base clean
== file rt/stdport/src/answers.saw
@export("__saw_rt_a")
func rt_a() -> Int {
    if x { return 7 }
    if y { return answer(TAG_X, 0) }
    return -2x
}
== says
