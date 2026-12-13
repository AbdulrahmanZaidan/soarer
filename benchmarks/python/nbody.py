import math
SOLAR = 39.47841760435743
DAYS = 365.24
B = [[0, 0, 0, 0, 0, 0, SOLAR],
     [4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01, 1.66007664274403694e-03 * DAYS, 7.69901118419740425e-03 * DAYS, -6.90460016972063023e-05 * DAYS, 9.54791938424326609e-04 * SOLAR],
     [8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01, -2.76742510726862411e-03 * DAYS, 4.99852801234917238e-03 * DAYS, 2.30417297573763929e-05 * DAYS, 2.85885980666130812e-04 * SOLAR],
     [1.28943695621391310e+01, -1.51111514016986312e+01, -2.23307578892655734e-01, 2.96460137564761618e-03 * DAYS, 2.37847173959480950e-03 * DAYS, -2.96589568540237556e-05 * DAYS, 4.36624404335156298e-05 * SOLAR],
     [1.53796971148509165e+01, -2.59193146099879641e+01, 1.79258772950371181e-01, 2.68067772490389322e-03 * DAYS, 1.62824170038242295e-03 * DAYS, -9.51592254519715870e-05 * DAYS, 5.15138902046611451e-05 * SOLAR]]
def energy():
    e = 0.0
    for i, b in enumerate(B):
        e += 0.5 * b[6] * (b[3] ** 2 + b[4] ** 2 + b[5] ** 2)
        for c in B[i + 1:]:
            e -= b[6] * c[6] / math.sqrt((b[0] - c[0]) ** 2 + (b[1] - c[1]) ** 2 + (b[2] - c[2]) ** 2)
    return e
def advance(dt, steps):
    pairs = [(B[i], B[j]) for i in range(5) for j in range(i + 1, 5)]
    for _ in range(steps):
        for b, c in pairs:
            dx, dy, dz = b[0] - c[0], b[1] - c[1], b[2] - c[2]
            d2 = dx * dx + dy * dy + dz * dz
            mag = dt / (d2 * math.sqrt(d2))
            mc, mb = c[6] * mag, b[6] * mag
            b[3] -= dx * mc; b[4] -= dy * mc; b[5] -= dz * mc
            c[3] += dx * mb; c[4] += dy * mb; c[5] += dz * mb
        for b in B:
            b[0] += dt * b[3]; b[1] += dt * b[4]; b[2] += dt * b[5]
px = sum(b[3] * b[6] for b in B); py = sum(b[4] * b[6] for b in B); pz = sum(b[5] * b[6] for b in B)
B[0][3], B[0][4], B[0][5] = -px / SOLAR, -py / SOLAR, -pz / SOLAR
print(f"{energy():.9f}")
advance(0.01, 2_000_000)
print(f"{energy():.9f}")
