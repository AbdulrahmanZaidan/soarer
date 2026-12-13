package main

import "fmt"

func main() {
	const n = 20000000
	flags := make([]bool, n+1)
	for i := 2; i <= n; i++ {
		flags[i] = true
	}
	for i := 2; i*i <= n; i++ {
		if flags[i] {
			for j := i * i; j <= n; j += i {
				flags[j] = false
			}
		}
	}
	count := 0
	for _, f := range flags {
		if f {
			count++
		}
	}
	fmt.Println(count)
}
