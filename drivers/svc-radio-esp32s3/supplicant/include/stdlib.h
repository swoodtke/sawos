#ifndef RADIOSUPP_STDLIB_H
#define RADIOSUPP_STDLIB_H
#include <stddef.h>
void *malloc(size_t size);
void *calloc(size_t count, size_t size);
void *realloc(void *block, size_t size);
void free(void *block);
long strtol(const char *s, char **end, int base);
int atoi(const char *s);
#endif
