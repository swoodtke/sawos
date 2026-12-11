// The link check's host half for the library log filter (`tools/radiolink.py`,
// check 9): reads one format a line, as hex digits, and answers a line of 1
// when the radio's rule (`logfilter.h`, compiled in) withholds its arguments
// and 0 when it does not.

#include <stdio.h>

#include "logfilter.h"

static int digit(int c) {
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    return -1;
}

int main(void) {
    static char line[1 << 16];
    static char format[1 << 15];
    while (fgets(line, sizeof line, stdin) != NULL) {
        unsigned n = 0;
        for (unsigned i = 0; digit(line[i]) >= 0 && digit(line[i + 1]) >= 0 &&
                             n + 1 < sizeof format;
             i = i + 2) {
            format[n] = (char)(digit(line[i]) * 16 + digit(line[i + 1]));
            n = n + 1;
        }
        format[n] = '\0';
        printf("%d\n", radio_log_names_a_network(format));
    }
    return 0;
}
