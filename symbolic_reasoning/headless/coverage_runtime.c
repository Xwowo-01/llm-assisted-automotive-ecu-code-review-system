/* Linked only into the native coverage replay executable. */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct binding { unsigned test; const char *name; size_t size; const unsigned char *data; };
#include "coverage_bindings.inc"
static unsigned test_id;
static FILE *trace;
static unsigned long long evaluated[SRH_DECISIONS], truth[SRH_DECISIONS];
static unsigned char statements[SRH_STATEMENTS];
static unsigned char switches[SRH_SWITCH_ARMS];
/* Store unique observed vectors, not one log entry per loop iteration. */
struct vector { unsigned id, value; unsigned long long seen, bits; };
static struct vector vectors[8192];
static unsigned used;

int srh_cov_driver(void);

void klee_make_symbolic(void *out, unsigned long size, const char *name) {
    for (const struct binding *p = bindings; p->name; ++p) {
        if (p->test == test_id && p->size == size && strcmp(p->name, name) == 0) {
            memcpy(out, p->data, size);
            return;
        }
    }
    exit(121);
}
void klee_assume(unsigned long ok) { if (!ok) exit(122); }
void srh_observe(const char *name, const void *data, unsigned long size) {
    fprintf(trace, "O %s ", name);
    for (unsigned long i = 0; i < size; ++i)
        fprintf(trace, "%02x", ((const unsigned char *)data)[i]);
    fputc('\n', trace);
}
void srh_cov_stmt(unsigned id) { statements[id] = 1; }
void srh_cov_begin(unsigned id) { evaluated[id] = truth[id] = 0; }
int srh_cov_atom(unsigned id, unsigned atom, int value) {
    evaluated[id] |= 1ULL << atom;
    if (value) truth[id] |= 1ULL << atom;
    return value;
}
int srh_cov_end(unsigned id, int value) {
    for (unsigned i = 0; i < used; ++i)
        if (vectors[i].id == id && vectors[i].seen == evaluated[id] &&
            vectors[i].bits == truth[id] && vectors[i].value == (unsigned)value) return value;
    if (used == sizeof(vectors)/sizeof(vectors[0])) exit(123);
    vectors[used++] = (struct vector){id, (unsigned)value, evaluated[id], truth[id]};
    return value;
}
void srh_cov_switch(unsigned id, unsigned arm) { switches[switch_offsets[id] + arm] = 1; }

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    test_id = (unsigned)strtoul(argv[1], NULL, 10);
    trace = fdopen(atoi(argv[2]), "w");
    if (!trace) return 3;
    int result = srh_cov_driver();
    (void)result;
#ifdef SRH_SOURCE_MAIN
    srh_observe("return/main", &result, sizeof(result));
#endif
    for (unsigned i = 0; i < SRH_STATEMENTS; ++i)
        if (statements[i]) fprintf(trace, "S %u\n", i);
    for (unsigned i = 0; i < used; ++i)
        fprintf(trace, "D %u %llu %llu %u\n", vectors[i].id, vectors[i].seen, vectors[i].bits, vectors[i].value);
    for (unsigned i = 0; i < SRH_SWITCH_ARMS; ++i)
        if (switches[i]) fprintf(trace, "W %u\n", i);
    fputs("END\n", trace);
    return fclose(trace) == 0 ? 0 : 4;
}
