// Allocation: binary trees built and walked, then freed (same work as the other versions).
#include <cstdio>
#include <memory>
struct Node {
    std::unique_ptr<Node> left, right;
};
static std::unique_ptr<Node> make(int d) {
    auto n = std::make_unique<Node>();
    if (d > 0) {
        n->left = make(d - 1);
        n->right = make(d - 1);
    }
    return n;
}
static long count(const Node &n) {
    long t = 1;
    if (n.left) t += count(*n.left);
    if (n.right) t += count(*n.right);
    return t;
}
constexpr int MIN_DEPTH = 4, MAX_DEPTH = 16;
int main() {
    {
        auto stretch = make(MAX_DEPTH + 1);
        std::printf("stretch tree of depth %d: %ld nodes\n", MAX_DEPTH + 1, count(*stretch));
    }
    auto long_lived = make(MAX_DEPTH);
    for (int d = MIN_DEPTH; d <= MAX_DEPTH; d += 2) {
        long trees = 1L << (MAX_DEPTH - d + MIN_DEPTH), nodes = 0;
        for (long i = 0; i < trees; i++) nodes += count(*make(d));
        std::printf("%ld trees of depth %d: %ld nodes\n", trees, d, nodes);
    }
    std::printf("long-lived tree of depth %d: %ld nodes\n", MAX_DEPTH, count(*long_lived));
}
