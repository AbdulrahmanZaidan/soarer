import time
n = 1_000_000
ps = [[i * 0.001, 0.0, 0.0, 1.0, i * 0.000001, -1.0] for i in range(n)]
t0 = time.perf_counter()
steps = 30
for _ in range(steps):
    dt = 0.016
    for p in ps:
        vy = p[4] - 9.8 * dt
        x = p[0] + p[3] * dt; y = p[1] + vy * dt; z = p[2] + p[5] * dt
        if y < 0:
            y = -y; vy = -vy * 0.8
        p[0] = x; p[1] = y; p[2] = z; p[4] = vy
t1 = time.perf_counter()
print(f"serial:   {(t1 - t0) / steps * 1000:.2f} ms/step ")
print(f"check: {round(ps[n - 1][1] * 1000)}")
