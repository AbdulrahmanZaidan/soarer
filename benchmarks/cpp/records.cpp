// Objects, strings and collections: 300,000 records with names and tag lists, grouped by
// category in a map, tags counted, each group sorted by price, and a text report built
// (same work as the other versions).
#include <algorithm>
#include <cstdio>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>
struct Item {
    long id;
    std::string name, category;
    std::vector<std::string> tags;
    long price;
};
int main() {
    const std::vector<std::string> CATEGORIES = {"weapon", "armor", "potion", "scroll", "food", "tool", "gem", "key"};
    const std::vector<std::string> TAGS = {"rare", "common", "heavy", "light", "magic", "cursed", "blessed", "old", "new", "shiny"};
    std::vector<std::shared_ptr<Item>> items;
    long seed = 12345;
    for (long i = 0; i < 300000; i++) {
        seed = (seed * 1103515245 + 12345) % 2147483648L;
        std::vector<std::string> tags = {TAGS[seed % 10], TAGS[(seed / 10) % 10], TAGS[(seed / 100) % 10]};
        items.push_back(std::make_shared<Item>(
            Item{i, "item" + std::to_string(i), CATEGORIES[(seed / 1000) % 8], std::move(tags), (seed / 8000) % 10000}));
    }
    std::unordered_map<std::string, std::vector<std::shared_ptr<Item>>> by_category;
    std::unordered_map<std::string, long> tag_counts;
    for (auto &it : items) {
        by_category[it->category].push_back(it);
        for (auto &t : it->tags) tag_counts[t]++;
    }
    for (auto &c : CATEGORIES) {
        auto &xs = by_category[c];
        std::sort(xs.begin(), xs.end(), [](const auto &a, const auto &b) {
            return a->price < b->price || (a->price == b->price && a->id < b->id);
        });
        long total = 0;
        for (auto &x : xs) total += x->price;
        std::printf("%s: %zu items, total %ld, cheapest %s %s %s\n", c.c_str(), xs.size(), total,
                    xs[0]->name.c_str(), xs[1]->name.c_str(), xs[2]->name.c_str());
    }
    for (auto &t : TAGS) std::printf("%s: %ld\n", t.c_str(), tag_counts[t]);
    std::vector<std::string> lines;
    for (auto &x : items) {
        std::string tags = x->tags[0] + "|" + x->tags[1] + "|" + x->tags[2];
        lines.push_back(std::to_string(x->id) + ";" + x->name + ";" + x->category + ";" +
                        std::to_string(x->price) + ";" + tags);
    }
    std::string report;
    for (size_t i = 0; i < lines.size(); i++) {
        if (i) report += "\n";
        report += lines[i];
    }
    std::printf("report: %zu bytes\n", report.size());
}
