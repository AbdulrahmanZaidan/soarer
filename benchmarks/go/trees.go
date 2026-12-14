// Allocation: binary trees built and walked (same work as the other versions; Go frees
// them with its garbage collector).
package main

import "fmt"

type Node struct{ left, right *Node }

func make_(d int) *Node {
	if d == 0 {
		return &Node{}
	}
	return &Node{make_(d - 1), make_(d - 1)}
}

func count(n *Node) int64 {
	t := int64(1)
	if n.left != nil {
		t += count(n.left)
	}
	if n.right != nil {
		t += count(n.right)
	}
	return t
}

const minDepth, maxDepth = 4, 16

func main() {
	stretch := make_(maxDepth + 1)
	fmt.Printf("stretch tree of depth %d: %d nodes\n", maxDepth+1, count(stretch))
	stretch = nil
	longLived := make_(maxDepth)
	for d := minDepth; d <= maxDepth; d += 2 {
		trees := int64(1) << (maxDepth - d + minDepth)
		nodes := int64(0)
		for i := int64(0); i < trees; i++ {
			nodes += count(make_(d))
		}
		fmt.Printf("%d trees of depth %d: %d nodes\n", trees, d, nodes)
	}
	fmt.Printf("long-lived tree of depth %d: %d nodes\n", maxDepth, count(longLived))
}
