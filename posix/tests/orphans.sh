# Subshells in the background whose shell has ended: `sh -c` starts eleven and
# ends at once, so a subshell comes to learn what it is to run when its parent
# is gone and is pid 1's. The case `toybox_orphans` runs it by
# `sh /etc/orphans.sh`. The pipe's end of file is the last holder of its write
# end having ended, the subshells included, and `grep -c` counts the lines
# they wrote.
echo "orphans: each subshell ran:"
sh -c 'for i in 1 2 3 4 5 6 7 8 9 10 11; do (echo "job $i") & done' | grep -c job
exit 7
