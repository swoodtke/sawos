#ifndef RADIOSUPP_STDIO_H
#define RADIOSUPP_STDIO_H
#include <stddef.h>
#include <stdarg.h>
int snprintf(char *out, size_t cap, const char *format, ...);
int vsnprintf(char *out, size_t cap, const char *format, va_list args);
#endif
