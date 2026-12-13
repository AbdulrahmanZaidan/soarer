#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <vector>
int main() {
    std::vector<int64_t> xs;
    int64_t seed = 12345;
    for (int i = 0; i < 2000000; i++) { seed = (seed * 1103515245 + 12345) % 2147483648LL; xs.push_back(seed); }
    std::sort(xs.begin(), xs.end());
    bool ok = std::is_sorted(xs.begin(), xs.end());
    std::printf("%s %lld %lld\n", ok ? "true" : "false", (long long)xs.front(), (long long)xs.back());
}
