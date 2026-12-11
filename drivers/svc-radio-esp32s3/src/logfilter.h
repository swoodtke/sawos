// Which of the libraries' log formats name a network or print an address, and
// so are logged without their arguments (`wifi_entries.c`). The radio's log is
// the console's, and a network's name and address are the neighbours' and the
// owner's.
//
// This is the one statement of the rule. The radio calls it, and so does the
// link check (`tools/radiolink.py`, check 9), which compiles this file for the
// host and puts every format the pinned archives hold through it, so the rule
// the check holds the archives to is the rule that runs. The file includes
// nothing and is plain C for that reason.
//
// A format names a network when it
//   - says "ssid" or "bssid" in any case, or "connected with" (the library's
//     line for an association, which names the network and its BSSID), or
//   - prints a MAC address: `RADIO_LOG_MAC_RUN` hex conversions (`%x`, `%02X`,
//     `%lx`, any flags and width) in a row, each followed by at most
//     `RADIO_LOG_MAC_SEP` characters that are not `%` before the next.
// ESP-IDF's `MACSTR` is six `%02x` joined by colons, so the macro is caught in
// any form it is expanded to.

#ifndef RADIO_LOGFILTER_H
#define RADIO_LOGFILTER_H

#ifndef RADIO_LOG_MAC_RUN
#define RADIO_LOG_MAC_RUN 6
#endif
#ifndef RADIO_LOG_MAC_SEP
#define RADIO_LOG_MAC_SEP 4
#endif

// The words, lower case.
static const char *const radio_log_words[] = {"ssid", "connected with"};

// The format after a hex conversion at `p`, or 0 when none is there.
static inline const char *radio_log_hex_conversion(const char *p) {
    if (*p != '%') {
        return 0;
    }
    p = p + 1;
    while ((*p >= '0' && *p <= '9') || *p == '-' || *p == '#') {
        p = p + 1;
    }
    while (*p == 'l' || *p == 'h' || *p == 'z') {
        p = p + 1;
    }
    if (*p == 'x' || *p == 'X') {
        return p + 1;
    }
    return 0;
}

static inline int radio_log_has_word(const char *format, const char *word) {
    for (unsigned at = 0; format[at] != '\0'; at = at + 1) {
        unsigned k = 0;
        while (word[k] != '\0' && format[at + k] != '\0') {
            char c = format[at + k];
            if (c >= 'A' && c <= 'Z') {
                c = (char)(c - 'A' + 'a');
            }
            if (c != word[k]) {
                break;
            }
            k = k + 1;
        }
        if (word[k] == '\0') {
            return 1;
        }
    }
    return 0;
}

static inline int radio_log_prints_mac(const char *format) {
    for (unsigned at = 0; format[at] != '\0'; at = at + 1) {
        const char *q = format + at;
        unsigned run = 0;
        const char *after;
        while ((after = radio_log_hex_conversion(q)) != 0) {
            run = run + 1;
            if (run >= RADIO_LOG_MAC_RUN) {
                return 1;
            }
            q = after;
            for (unsigned k = 0; k < RADIO_LOG_MAC_SEP && *q != '\0' && *q != '%';
                 k = k + 1) {
                q = q + 1;
            }
        }
    }
    return 0;
}

// Whether `format` names a network or prints an address.
static inline int radio_log_names_a_network(const char *format) {
    for (unsigned w = 0; w < sizeof radio_log_words / sizeof radio_log_words[0];
         w = w + 1) {
        if (radio_log_has_word(format, radio_log_words[w])) {
            return 1;
        }
    }
    return radio_log_prints_mac(format);
}

#endif
