#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <math.h>
typedef struct { double x, y, z; } V3;
typedef struct { V3 pos, vel; } P;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
int main(void) {
    int n = 1000000; P *ps = malloc(n * sizeof *ps);
    for (int i = 0; i < n; i++) { double f = i; ps[i] = (P){{f * 0.001, 0, 0}, {1, f * 0.000001, -1}}; }
    double t0 = now();
    for (int s = 0; s < 30; s++) {
        double dt = 0.016;
        for (int i = 0; i < n; i++) {
            V3 v = ps[i].vel; v.y += -9.8 * dt;
            V3 p = {ps[i].pos.x + v.x * dt, ps[i].pos.y + v.y * dt, ps[i].pos.z + v.z * dt};
            if (p.y < 0) { p.y = -p.y; v.y = -v.y * 0.8; }
            ps[i].pos = p; ps[i].vel = v;
        }
    }
    double t1 = now();
    printf("serial:   %.2f ms/step\ncheck: %.0f\n", (t1 - t0) / 30 * 1000, round(ps[n - 1].pos.y * 1000));
    return 0;
}
