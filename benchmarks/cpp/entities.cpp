#include <chrono>
#include <cmath>
#include <cstdio>
#include <vector>
struct V3 { double x, y, z; };
static V3 operator+(V3 a, V3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
static V3 operator*(V3 a, double s) { return {a.x * s, a.y * s, a.z * s}; }
struct Particle { V3 pos, vel; };
int main() {
    const int n = 1000000;
    std::vector<Particle> ps;
    ps.reserve(n);
    for (int i = 0; i < n; i++) { double f = i; ps.push_back({{f * 0.001, 0, 0}, {1, f * 0.000001, -1}}); }
    auto t0 = std::chrono::steady_clock::now();
    for (int s = 0; s < 30; s++) {
        const double dt = 0.016;
        for (auto &p : ps) {
            V3 v = p.vel + V3{0, -9.8, 0} * dt;
            V3 np = p.pos + v * dt;
            if (np.y < 0) { np.y = -np.y; v.y = -v.y * 0.8; }
            p = {np, v};
        }
    }
    double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    std::printf("serial:   %.2f ms/step\ncheck: %.0f\n", ms / 30, std::round(ps[n - 1].pos.y * 1000));
}
