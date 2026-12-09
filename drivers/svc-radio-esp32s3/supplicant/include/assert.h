#ifndef RADIOSUPP_ASSERT_H
#define RADIOSUPP_ASSERT_H
void __assert_func(const char *file, int line, const char *func,
                   const char *expr);
#define assert(e) ((e) ? (void)0 : __assert_func(__FILE__, __LINE__, __func__, #e))
#endif
