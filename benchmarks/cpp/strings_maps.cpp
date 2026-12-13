#include <cstdio>
#include <string>
#include <unordered_map>
#include <vector>
int main() {
    const char *words[] = {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"};
    std::unordered_map<std::string, long> counts;
    long total = 0;
    for (long i = 0; i < 1000000; i++) {
        std::string w = std::string(words[(i * 7 + i / 3) % 8]) + std::to_string(i % 100);
        counts[w] += 1;
        total += (long)w.size();
    }
    std::printf("%zu %ld\n", counts.size(), total);
    std::vector<std::string> parts;
    for (long i = 0; i < 200000; i++) parts.push_back(std::to_string(i));
    std::string joined;
    for (size_t i = 0; i < parts.size(); i++) { if (i) joined += ','; joined += parts[i]; }
    std::vector<std::string> back;
    size_t start = 0;
    for (;;) {
        size_t k = joined.find(',', start);
        back.emplace_back(joined, start, k == std::string::npos ? std::string::npos : k - start);
        if (k == std::string::npos) break;
        start = k + 1;
    }
    std::printf("%zu %zu\n", joined.size(), back.size());
}
