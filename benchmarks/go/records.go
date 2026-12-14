// Objects, strings and collections: 300,000 records with names and tag lists, grouped by
// category in a map, tags counted, each group sorted by price, and a text report built
// (same work as the other versions).
package main

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
)

type Item struct {
	id       int64
	name     string
	category string
	tags     []string
	price    int64
}

func main() {
	categories := []string{"weapon", "armor", "potion", "scroll", "food", "tool", "gem", "key"}
	tagNames := []string{"rare", "common", "heavy", "light", "magic", "cursed", "blessed", "old", "new", "shiny"}
	items := []*Item{}
	seed := int64(12345)
	for i := int64(0); i < 300000; i++ {
		seed = (seed*1103515245 + 12345) % 2147483648
		tags := []string{tagNames[seed%10], tagNames[(seed/10)%10], tagNames[(seed/100)%10]}
		items = append(items, &Item{i, "item" + strconv.FormatInt(i, 10), categories[(seed/1000)%8], tags, (seed / 8000) % 10000})
	}
	byCategory := map[string][]*Item{}
	tagCounts := map[string]int64{}
	for _, it := range items {
		byCategory[it.category] = append(byCategory[it.category], it)
		for _, t := range it.tags {
			tagCounts[t]++
		}
	}
	for _, c := range categories {
		xs := byCategory[c]
		sort.Slice(xs, func(a, b int) bool {
			return xs[a].price < xs[b].price || (xs[a].price == xs[b].price && xs[a].id < xs[b].id)
		})
		total := int64(0)
		for _, x := range xs {
			total += x.price
		}
		fmt.Printf("%s: %d items, total %d, cheapest %s %s %s\n", c, len(xs), total, xs[0].name, xs[1].name, xs[2].name)
	}
	for _, t := range tagNames {
		fmt.Printf("%s: %d\n", t, tagCounts[t])
	}
	lines := make([]string, 0, len(items))
	for _, x := range items {
		lines = append(lines, strconv.FormatInt(x.id, 10)+";"+x.name+";"+x.category+";"+
			strconv.FormatInt(x.price, 10)+";"+strings.Join(x.tags, "|"))
	}
	report := strings.Join(lines, "\n")
	fmt.Printf("report: %d bytes\n", len(report))
}
