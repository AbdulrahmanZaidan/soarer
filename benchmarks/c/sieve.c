#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>
int main(void) {
    long n = 20000000;
    bool *flags = malloc(n + 1);
    for (long i = 0; i <= n; i++) flags[i] = true;
    flags[0] = flags[1] = false;
    for (long i = 2; i * i <= n; i++)
        if (flags[i]) for (long j = i * i; j <= n; j += i) flags[j] = false;
    long count = 0;
    for (long i = 0; i <= n; i++) count += flags[i];
    printf("%ld\n", count);
    free(flags);
    return 0;
}
