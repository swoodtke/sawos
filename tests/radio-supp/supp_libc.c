// The C library functions the supplicant's units name that a test image does
// not have: the radio gets them from the mask ROM through its scripts. Plain
// loops; the groups check the units, not these.

#include <stddef.h>
#include <stdint.h>

int memcmp(const void *a, const void *b, size_t n) {
    const uint8_t *x = a;
    const uint8_t *y = b;
    for (size_t i = 0; i < n; i = i + 1) {
        if (x[i] != y[i]) {
            return (int)x[i] - (int)y[i];
        }
    }
    return 0;
}

int strcmp(const char *a, const char *b) {
    while (*a != '\0' && *a == *b) {
        a = a + 1;
        b = b + 1;
    }
    return (int)(uint8_t)*a - (int)(uint8_t)*b;
}

int strncmp(const char *a, const char *b, size_t n) {
    for (size_t i = 0; i < n; i = i + 1) {
        if (a[i] != b[i] || a[i] == '\0') {
            return (int)(uint8_t)a[i] - (int)(uint8_t)b[i];
        }
    }
    return 0;
}

static int lower(int c) {
    return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c;
}

int strcasecmp(const char *a, const char *b) {
    while (*a != '\0' && lower(*a) == lower(*b)) {
        a = a + 1;
        b = b + 1;
    }
    return lower((uint8_t)*a) - lower((uint8_t)*b);
}

size_t strlen(const char *s) {
    size_t n = 0;
    while (s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

size_t strnlen(const char *s, size_t max) {
    size_t n = 0;
    while (n < max && s[n] != '\0') {
        n = n + 1;
    }
    return n;
}

char *strcpy(char *dest, const char *src) {
    size_t i = 0;
    while ((dest[i] = src[i]) != '\0') {
        i = i + 1;
    }
    return dest;
}

char *strncpy(char *dest, const char *src, size_t n) {
    size_t i = 0;
    while (i < n && src[i] != '\0') {
        dest[i] = src[i];
        i = i + 1;
    }
    while (i < n) {
        dest[i] = '\0';
        i = i + 1;
    }
    return dest;
}

char *strchr(const char *s, int c) {
    for (;; s = s + 1) {
        if (*s == (char)c) {
            return (char *)s;
        }
        if (*s == '\0') {
            return NULL;
        }
    }
}

char *strrchr(const char *s, int c) {
    const char *found = NULL;
    for (;; s = s + 1) {
        if (*s == (char)c) {
            found = s;
        }
        if (*s == '\0') {
            return (char *)found;
        }
    }
}

char *strstr(const char *haystack, const char *needle) {
    if (*needle == '\0') {
        return (char *)haystack;
    }
    for (; *haystack != '\0'; haystack = haystack + 1) {
        size_t i = 0;
        while (needle[i] != '\0' && haystack[i] == needle[i]) {
            i = i + 1;
        }
        if (needle[i] == '\0') {
            return (char *)haystack;
        }
    }
    return NULL;
}

void bzero(void *s, size_t n) {
    uint8_t *p = s;
    for (size_t i = 0; i < n; i = i + 1) {
        p[i] = 0;
    }
}

long strtol(const char *s, char **end, int base) {
    long value = 0;
    int negative = 0;
    if (*s == '-') {
        negative = 1;
        s = s + 1;
    }
    for (;; s = s + 1) {
        int digit;
        if (*s >= '0' && *s <= '9') {
            digit = *s - '0';
        } else if (*s >= 'a' && *s <= 'f') {
            digit = *s - 'a' + 10;
        } else if (*s >= 'A' && *s <= 'F') {
            digit = *s - 'A' + 10;
        } else {
            break;
        }
        if (digit >= base) {
            break;
        }
        value = value * base + digit;
    }
    if (end != NULL) {
        *end = (char *)s;
    }
    return negative ? -value : value;
}

int atoi(const char *s) {
    return (int)strtol(s, NULL, 10);
}
