/* Same work as strings_maps.mica using a simple open-addressing table. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef struct { char *k; long v; } Slot;
static Slot *tab; static size_t cap = 1024, len = 0;
static uint64_t h(const char *s) { uint64_t x = 1469598103934665603ULL; while (*s) { x ^= (unsigned char)*s++; x *= 1099511628211ULL; } return x; }
static void put(const char *k) {
    if ((len + 1) * 4 > cap * 3) {
        Slot *old = tab; size_t oc = cap; cap *= 2; tab = calloc(cap, sizeof(Slot));
        for (size_t i = 0; i < oc; i++) if (old[i].k) { size_t j = h(old[i].k) & (cap - 1); while (tab[j].k) j = (j + 1) & (cap - 1); tab[j] = old[i]; }
        free(old);
    }
    size_t j = h(k) & (cap - 1);
    while (tab[j].k) { if (!strcmp(tab[j].k, k)) { tab[j].v++; return; } j = (j + 1) & (cap - 1); }
    tab[j].k = strdup(k); tab[j].v = 1; len++;
}
int main(void) {
    const char *words[] = {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"};
    tab = calloc(cap, sizeof(Slot));
    long total = 0; char buf[64];
    for (long i = 0; i < 1000000; i++) {
        int n = snprintf(buf, sizeof buf, "%s%ld", words[(i * 7 + i / 3) % 8], i % 100);
        put(buf); total += n;
    }
    printf("%zu %ld\n", len, total);
    size_t jcap = 16, jl = 0; char *j = malloc(jcap);
    for (long i = 0; i < 200000; i++) {
        int n = snprintf(buf, sizeof buf, i ? ",%ld" : "%ld", i);
        if (jl + n + 1 > jcap) { while (jl + n + 1 > jcap) jcap *= 2; j = realloc(j, jcap); }
        memcpy(j + jl, buf, n); jl += n;
    }
    j[jl] = 0;
    long parts = 1; for (size_t i = 0; i < jl; i++) parts += j[i] == ',';
    printf("%zu %ld\n", jl, parts);
    return 0;
}
