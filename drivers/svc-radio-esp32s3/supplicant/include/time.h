#include <sys/types.h>
struct tm {
    int tm_sec, tm_min, tm_hour, tm_mday, tm_mon, tm_year, tm_wday, tm_yday,
        tm_isdst;
};
struct tm *gmtime(const time_t *t);
time_t mktime(struct tm *tm);
