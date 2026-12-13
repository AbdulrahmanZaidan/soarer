package main

import (
	"fmt"
	"strconv"
	"strings"
)

func main() {
	words := []string{"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"}
	counts := map[string]int64{}
	var total int64
	for i := int64(0); i < 1000000; i++ {
		w := words[(i*7+i/3)%8] + strconv.FormatInt(i%100, 10)
		counts[w]++
		total += int64(len(w))
	}
	fmt.Println(len(counts), total)
	parts := make([]string, 0, 200000)
	for i := 0; i < 200000; i++ {
		parts = append(parts, strconv.Itoa(i))
	}
	joined := strings.Join(parts, ",")
	back := strings.Split(joined, ",")
	fmt.Println(len(joined), len(back))
}
