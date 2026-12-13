package main

import (
	"fmt"
	"slices"
)

func main() {
	var xs []int64
	var seed int64 = 12345
	for i := 0; i < 2000000; i++ {
		seed = (seed*1103515245 + 12345) % 2147483648
		xs = append(xs, seed)
	}
	slices.Sort(xs)
	fmt.Println(slices.IsSorted(xs), xs[0], xs[len(xs)-1])
}
