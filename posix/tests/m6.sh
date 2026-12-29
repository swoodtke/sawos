# The M6 transcript, and the paths of the spawn patch, run by `sh /etc/m6.sh`.
# Every line the script prints starts with a tag, so a line that is not one of
# these is a command's own.

echo "m6: the transcript"
ls /bin
echo hi | cat
echo hello > /tmp/greeting
cat /tmp/greeting
seq 1 10 | grep 1 | wc -l
false; echo "m6: false is $?"
sh -c 'exit 7'; echo "m6: exit 7 is $?"

echo "m6: a background command's status"
sh -c 'exit 4' &
wait -n
echo "m6: background exit is $?"

echo "m6: a subshell and a command substitution see the shell's variables"
x=outer
( echo "m6: subshell sees $x"; x=inner; echo "m6: subshell sets $x" )
echo "m6: after the subshell $x"
y=$(echo "m6: substitution sees $x")
echo "$y"

echo "m6: a compound command in a pipeline"
{ echo a; echo b; } | cat

echo "m6: a here-document"
cat <<EOF
m6: line one of $x
m6: line two
EOF

echo "m6: a missing command"
nosuchcommand
echo "m6: missing is $?"

echo "m6: a script with no #! runs through sh"
printf 'echo "m6: plain script says $1"\n' > /tmp/plain.sh
chmod +x /tmp/plain.sh
/tmp/plain.sh args
echo "m6: plain script status $?"

echo "m6: a file with no execute bit under find -exec"
printf 'echo hi\n' > /tmp/noexec
chmod 644 /tmp/noexec
find /tmp/noexec -exec /tmp/noexec {} +
echo "m6: find -exec status $?"

echo "m6: xargs"
echo one two three | xargs echo "m6: xargs says"
echo input | xargs sh -c 'test -z "$(cat)" && echo "m6: xargs stdin is empty"'
echo "m6: xargs splits a long input and refuses none"
seq 1 40000 > /tmp/long
xargs echo < /tmp/long > /tmp/split
test $(wc -l < /tmp/split) -gt 1 && echo "m6: more than one command"
echo "m6: $(wc -w < /tmp/split) words"
rm /tmp/long /tmp/split

echo "m6: a spawn with thousands of arguments"
seq 1 5000 | xargs echo | wc -w

# A background command whose spawn fails is a job that has ended: `wait` takes
# it, with its status, and none is left to wait for.
echo "m6: a missing background command"
nosuchcommand &
wait -n
echo "m6: wait -n says $?"
jobs > /tmp/jobs
test -s /tmp/jobs && echo "m6: the job is left" && exit 1
nosuchcommand &
wait
echo "m6: wait went on past the command"
nosuchone & nosuchtwo & nosuchthree &
wait nosuchone nosuchthree nosuchtwo
echo "m6: wait by name says $?"

# So is a background subshell. Its environment holds PATH, and one too long for
# a spawn's arguments and environment keeps it from starting.
echo "m6: a background subshell that does not start"
path=$PATH
long=/bin:/bin:/bin:/
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14; do long=$long$long; done
PATH=$long
( echo "m6: the subshell ran" ) &
wait -n
echo "m6: wait -n says $?"
jobs > /tmp/jobs
PATH=$path
test -s /tmp/jobs && echo "m6: the job is left" && exit 1
PATH=$long
( echo "m6: the subshell ran" ) &
wait
echo "m6: wait went on past the subshell"
PATH=$path

echo "m6: the device of a file"
a=$(stat -c %d /tmp)
b=$(stat -c %d /dev/null)
test -n "$a" && test "$a" != 0 && echo "m6: a file has a device"
test "$a" != "$b" && echo "m6: /tmp and /dev/null are of two servers"
test /tmp -ef /dev/null || echo "m6: /tmp is not /dev/null"
echo x > /tmp/one
ln /tmp/one /tmp/two
test /tmp/one -ef /tmp/two && echo "m6: a hard link is one file"
test /tmp/one -ef /tmp/greeting || echo "m6: two files are two"
rm /tmp/one /tmp/two
echo "m6: null is $(stat -c %t:%T /dev/null)"
echo "m6: zero is $(stat -c %t:%T /dev/zero)"
echo "m6: urandom is $(stat -c %t:%T /dev/urandom)"
echo "m6: the console is $(stat -c %t:%T /dev/console)"

echo "m6: process substitution is cut"
cat <(echo x)
echo "m6: process substitution status $?"

echo "m6: a script with a #! line runs under env"
printf '#!/bin/sh\necho "m6: env runs $1"\n' > /tmp/shebang.sh
chmod +x /tmp/shebang.sh
env /tmp/shebang.sh args
echo "m6: env status $?"

echo "m6: end"
exit 3
