#pragma once
#ifdef NDEBUG
#define assert(x) ((void)0)
#elif defined(SRH_CBMC)
void __CPROVER_assert(_Bool, const char *);
#define assert(x) __CPROVER_assert((_Bool)(x), #x)
#else
extern void __assert_fail(const char *, const char *, unsigned, const char *) __attribute__((noreturn));
#define assert(x) ((x) ? (void)0 : __assert_fail(#x, __FILE__, __LINE__, __func__))
#endif
