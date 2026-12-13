/* A C host for the freestanding Mica module in kernel.mica.
 *   mica build --freestanding examples/freestanding/kernel.mica -o kernel.o
 *   cc examples/freestanding/host.c kernel.o -o host && ./host
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct { int32_t x, v; } Particle;  /* same layout as `shape Particle` */

int32_t mica_step(Particle *ps, int32_t count);
uint16_t mica_fletcher16(const uint8_t *data, int64_t len);
int64_t mica_table(int64_t i);

/* replaces the default handler (which executes a trap instruction) */
void mica_on_panic(const char *message, const char *location) {
    printf("panic caught by host: %s at %s\n", message, location ? location : "?");
    exit(0);
}

int main(void) {
    Particle ps[3] = {{10, 5}, {998, 4}, {3, -7}};
    int32_t bounced = mica_step(ps, 3);
    printf("bounced=%d  x: %d %d %d  v: %d %d %d\n", bounced, ps[0].x, ps[1].x, ps[2].x, ps[0].v, ps[1].v, ps[2].v);
    const char *msg = "abcde";
    printf("fletcher16(\"abcde\") = %u (expected 51440)\n", mica_fletcher16((const uint8_t *)msg, (int64_t)strlen(msg)));
    printf("table(7) = %lld\n", (long long)mica_table(7));
    printf("table(8) = ...\n");
    fflush(stdout);
    printf("%lld\n", (long long)mica_table(8));
    return 1;
}
