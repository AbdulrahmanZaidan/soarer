/* Checks the runtime's number sort against qsort: 10 input patterns (random, sorted,
 * reversed, few distinct values, organ pipe, ...), many sizes around the thresholds, four
 * element types; lists with NaN must finish. Run by tests/tools/run_tools_tests.sh, with
 * the address and undefined-behaviour sanitizers where the C compiler has them. */
#include "soar_rt.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
void soar_sort_i64(SoarList *l); void soar_sort_i8(SoarList *l); void soar_sort_u16(SoarList *l);
void soar_sort_f64(SoarList *l); void soar_sort_u64(SoarList *l);
static uint64_t rs = 88172645463325252ULL;
static uint64_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return rs; }
#define CMP(NAME, T) static int NAME(const void *a, const void *b) { T x = *(const T *)a, y = *(const T *)b; return (x > y) - (x < y); }
CMP(c64, int64_t) CMP(c8, int8_t) CMP(cu16, uint16_t) CMP(cu64, uint64_t)
static int64_t gen(int pat, int64_t i, int64_t n) {
    switch (pat) {
    case 0: return (int64_t)rnd();
    case 1: return i;
    case 2: return n - i;
    case 3: return 7;
    case 4: return (int64_t)(rnd() % 4);
    case 5: return i < n / 2 ? i : n - i;            /* organ pipe */
    case 6: return i % 97;                           /* sawtooth */
    case 7: return (i % 50 == 0) ? (int64_t)rnd() : i; /* nearly sorted */
    case 8: return (int64_t)(rnd() % 2);
    default: return (i & 1) ? (int64_t)i : -(int64_t)i;
    }
}
#define RUN(T, FN, CM, MASK) do {                                                             \
    T *a = malloc((size_t)(n ? n : 1) * sizeof(T)), *b = malloc((size_t)(n ? n : 1) * sizeof(T)); \
    for (int64_t i = 0; i < n; i++) a[i] = b[i] = (T)(gen(pat, i, n) & (MASK));            \
    SoarList l; memset(&l, 0, sizeof l); l.len = n; l.esize = sizeof(T); l.data = (char *)a; \
    FN(&l); qsort(b, (size_t)n, sizeof(T), CM);                                              \
    if (memcmp(a, b, (size_t)n * sizeof(T)) != 0) { printf("FAIL %s n=%lld pat=%d\n", #FN, (long long)n, pat); return 1; } \
    free(a); free(b); checks++; } while (0)
int main(void) {
    int64_t sizes[] = {0, 1, 2, 3, 5, 24, 25, 26, 100, 128, 129, 130, 200, 1000, 4097, 30000, 300000};
    long checks = 0;
    for (int rep = 0; rep < 3; rep++)
    for (unsigned si = 0; si < sizeof sizes / sizeof *sizes; si++)
        for (int pat = 0; pat < 10; pat++) {
            int64_t n = sizes[si] + (rep && sizes[si] > 3 ? (int64_t)(rnd() % 7) : 0);
            RUN(int64_t, soar_sort_i64, c64, -1LL);
            RUN(int8_t, soar_sort_i8, c8, 0xFF);
            RUN(uint16_t, soar_sort_u16, cu16, 0xFFFF);
            RUN(uint64_t, soar_sort_u64, cu64, -1LL);
        }
    /* floats with NaN: must terminate */
    for (int64_t n = 0; n < 3000; n += 37) {
        double *a = malloc((size_t)(n + 1) * sizeof(double));
        for (int64_t i = 0; i < n; i++) a[i] = (rnd() % 10 == 0) ? NAN : (double)(rnd() % 1000);
        SoarList l; memset(&l, 0, sizeof l); l.len = n; l.esize = 8; l.data = (char *)a;
        soar_sort_f64(&l);
        free(a); checks++;
    }
    /* all NaN, large: must not take quadratic time */
    { int64_t n = 200000; double *a = malloc((size_t)n * sizeof(double));
      for (int64_t i = 0; i < n; i++) a[i] = NAN;
      SoarList l; memset(&l, 0, sizeof l); l.len = n; l.esize = 8; l.data = (char *)a;
      soar_sort_f64(&l); free(a); checks++; }
    printf("ok %ld checks\n", checks);
    return 0;
}
/* defined by compiled Soarer programs; the sort never calls them */
void *soar_make_error(void *msg) { (void)msg; return NULL; }
void *soar_error_text(void *e) { (void)e; return NULL; }
