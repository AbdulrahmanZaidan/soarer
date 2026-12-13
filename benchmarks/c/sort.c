#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
static int cmp(const void *a, const void *b) { int64_t x = *(const int64_t *)a, y = *(const int64_t *)b; return (x > y) - (x < y); }
int main(void) {
    int n = 2000000; int64_t *xs = malloc(n * sizeof *xs); int64_t seed = 12345;
    for (int i = 0; i < n; i++) { seed = (seed * 1103515245 + 12345) % 2147483648LL; xs[i] = seed; }
    qsort(xs, n, sizeof *xs, cmp);
    int ok = 1; for (int i = 1; i < n; i++) if (xs[i - 1] > xs[i]) ok = 0;
    printf("%s %lld %lld\n", ok ? "true" : "false", (long long)xs[0], (long long)xs[n - 1]);
    return 0;
}
