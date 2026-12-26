# The work of a script that the stock M6 image's servers are sized for: a loop
# of substitutions that leaves their shells unreaped, background commands that
# each hold a file open, pipelines that run at once, a directory copied and a
# directory of hundreds of files. The case `posix_limits` runs it by `sh
# /etc/limits.sh` at the shell's prompt. Every line the script prints starts
# with a tag, so a line that is not one of these is a command's own, and a
# check that fails prints a line with `FAILED`.
#
# Work that must be under way all at once is made so by what its commands do,
# and not by how long they take. Each command's file is opened by the shell
# before it starts, and the command then reads its input to the end, which is a
# pipe from a loop (the coordinator, ahead of the spawner in the pipeline) that
# ends once every file is there, and then writes the lines the files are to
# hold between them. The spawner's errors go to /tmp/w/err, and the loop ends
# on one too, so that a command that could not start ends the wait. The counts
# may be right all the same, since the shell has opened the command's file by
# then, so any error there fails the check.

echo "limits: a substitution's shell stays a zombie until its parent waits"
for i in $(seq 1 300); do last=$(echo $i); done
echo "limits: the last of 300 says $last"

# Twenty background commands, each with a file of its own open from the shell.
# A command is one process, so that the work is as many processes as it is
# commands: a parent may start another child only while it has fewer than there
# are places left.
echo "limits: twenty background commands writing a file each, all open at once"
rm -rf /tmp/w
mkdir /tmp/w
cat > /tmp/w/spawn.sh <<'EOF'
exec 3<&0
for i in $(seq 1 20); do
  cat <&3 > /tmp/w/f$i &
done
wait
EOF
( while :; do
    test -s /tmp/w/err && break
    ls /tmp/w | grep -c '^f[0-9]' > /tmp/w/count
    grep -qx 20 /tmp/w/count && break
  done
  cp /tmp/w/count /tmp/w/seen
  seq 1 20 ) | sh /tmp/w/spawn.sh 2> /tmp/w/err
files=$(ls /tmp/w | grep -c '^f[0-9]')
bytes=$(cat /tmp/w/f* | wc -c | tr -d ' ')
echo "limits: $(cat /tmp/w/seen) writers were open before the first went on"
echo "limits: $files files of writers, $bytes bytes"
test "$files $bytes" = "20 51" && test ! -s /tmp/w/err ||
  { echo "limits: FAILED: the writers"; cat /tmp/w/err; }
rm -rf /tmp/w

# Eight pipelines of three commands, each with its file: sixteen pipes at once.
# A line of the spawner for each, so that one that cannot start does not end
# the others.
echo "limits: eight pipelines of three commands, all running at once"
mkdir /tmp/w
echo 'exec 3<&0' > /tmp/w/spawn.sh
for i in 1 2 3 4 5 6 7 8; do
  echo "cat <&3 | cat | cat > /tmp/w/f$i &" >> /tmp/w/spawn.sh
done
echo wait >> /tmp/w/spawn.sh
( while :; do
    test -s /tmp/w/err && break
    ls /tmp/w | grep -c '^f[0-9]' > /tmp/w/count
    grep -qx 8 /tmp/w/count && break
  done
  cp /tmp/w/count /tmp/w/seen
  seq 1 8 ) | sh /tmp/w/spawn.sh 2> /tmp/w/err
files=$(ls /tmp/w | grep -c '^f[0-9]')
bytes=$(cat /tmp/w/f* | wc -c | tr -d ' ')
echo "limits: $(cat /tmp/w/seen) pipelines were running before the first went on"
echo "limits: $files files of pipelines, $bytes bytes"
test "$files $bytes" = "8 16" && test ! -s /tmp/w/err ||
  { echo "limits: FAILED: the pipelines"; cat /tmp/w/err; }
rm -rf /tmp/w

# A directory of a hundred small files, copied and removed.
echo "limits: cp -r of a directory of 100 files, and its removal"
mkdir /tmp/src
for i in $(seq 1 100); do echo "file $i" > /tmp/src/f$i; done
cp -r /tmp/src /tmp/dst
copied=$(ls /tmp/dst | grep -c .)
bytes=$(cat /tmp/dst/* | wc -c | tr -d ' ')
echo "limits: copied $copied files, $bytes bytes"
test "$copied $bytes" = "100 792" || echo "limits: FAILED: the copy"
rm -r /tmp/src /tmp/dst
left=$(ls /tmp | grep -c .)
echo "limits: $left entries of /tmp left"
test "$left" = 0 || echo "limits: FAILED: the removal"

# A directory of some hundreds of files, made, listed and removed.
echo "limits: a directory of 500 files, listed and removed"
mkdir /tmp/many
for i in $(seq 1 500); do : > /tmp/many/entry-$i; done
made=$(ls /tmp/many | grep -c .)
found=$(find /tmp/many -name 'entry-*' | grep -c .)
echo "limits: $made entries made, $found found"
test "$made $found" = "500 500" || echo "limits: FAILED: the directory"
rm -r /tmp/many
left=$(ls /tmp | grep -c .)
echo "limits: $left entries of /tmp left"
test "$left" = 0 || echo "limits: FAILED: the removal"
echo "limits: end"
exit 7
