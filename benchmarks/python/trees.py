# Allocation: binary trees built and walked, then freed (same work as the other versions).
class Node:
    __slots__ = ("left", "right")

    def __init__(self, left=None, right=None):
        self.left = left
        self.right = right


def make(d):
    if d == 0:
        return Node()
    return Node(make(d - 1), make(d - 1))


def count(n):
    t = 1
    if n.left is not None:
        t += count(n.left)
    if n.right is not None:
        t += count(n.right)
    return t


MIN_DEPTH, MAX_DEPTH = 4, 16
stretch = make(MAX_DEPTH + 1)
print(f"stretch tree of depth {MAX_DEPTH + 1}: {count(stretch)} nodes")
del stretch
long_lived = make(MAX_DEPTH)
for d in range(MIN_DEPTH, MAX_DEPTH + 1, 2):
    trees = 1 << (MAX_DEPTH - d + MIN_DEPTH)
    nodes = 0
    for _ in range(trees):
        nodes += count(make(d))
    print(f"{trees} trees of depth {d}: {nodes} nodes")
print(f"long-lived tree of depth {MAX_DEPTH}: {count(long_lived)} nodes")
