// std::vector<char> rather than std::vector<bool> (bit-packed, slower) to match the others
#include <cstdio>
#include <vector>
int main() {
    const long n = 20000000;
    std::vector<char> flags(n + 1, 1);
    flags[0] = flags[1] = 0;
    for (long i = 2; i * i <= n; i++)
        if (flags[i])
            for (long j = i * i; j <= n; j += i) flags[j] = 0;
    long count = 0;
    for (char f : flags) count += f;
    std::printf("%ld\n", count);
}
