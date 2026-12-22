# The shell's jobs: a block in the background, a background command's
# redirections, and the shells of `$( )`. The case `toybox_jobs` runs it by
# `sh /etc/jobs.sh`. Every line the script prints starts with a tag, so a line
# that is not one of these is a command's own.

# A block in the background is a job of a subshell, and has no words to be
# listed by. The loops end when the job has: a script's job stays in the
# table, with its status, until `wait` takes it.
echo "jobs: a background subshell is listed, running and ended"
( until test -e /tmp/go; do sleep 0.1; done; exit 5 ) &
jobs
wait nosuchjob
echo > /tmp/go
while jobs | grep -q Run; do sleep 0.1; done
jobs
wait -n
echo "jobs: the background subshell is $?"

# The files are read through a substitution, so that a shell whose own output
# is left on one of them does not copy the file onto itself. Such a shell also
# goes no further than the first two: it would hold the last pipeline's write
# end and wait on itself.
echo "jobs: a background command's redirections are its own"
echo "in the first file" > /tmp/first &
echo "jobs: on the terminal"
echo "in the second file" > /tmp/second &
wait
echo "jobs: past the wait, $(cat /tmp/first), $(cat /tmp/second)"
test "$(cat /tmp/first)" = "in the first file" || exit 1
echo one > /tmp/first & wait; echo "jobs: two, $(cat /tmp/first)"
echo three > /tmp/first | cat; echo "jobs: four, $(cat /tmp/first)"

# Each shell of a substitution is reaped as it ends: more of them than
# `procd` has room for beside this one.
echo "jobs: more substitutions than there are processes"
for i in $(seq 1 64); do last=$(echo $i); done
echo "jobs: the last says $last"
last=$(exit 6)
echo "jobs: a substitution's status is $?"
last=$(exit 6); last=1; echo "jobs: a plain assignment's after it is $?"
sh -c 'exit 4' &
while jobs | grep -q Run; do last=$(echo again); done
wait -n
echo "jobs: a job that ended during a substitution is $?"

# Many jobs that wait at once, each with a timer and a waiter of its own. They
# sleep for longer than a boot may last, so one that is not running could not
# wait. They end with the machine.
for i in $(seq 1 20); do sleep 1000 & done
jobs | grep -c Run > /tmp/count
echo "jobs: $(cat /tmp/count) of 20 wait at once"
exit 7
