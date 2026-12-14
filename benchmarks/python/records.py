# Objects, strings and collections: 300,000 records with names and tag lists, grouped by
# category in a map, tags counted, each group sorted by price, and a text report built.
class Item:
    __slots__ = ("id", "name", "category", "tags", "price")

    def __init__(self, id, name, category, tags, price):
        self.id, self.name, self.category, self.tags, self.price = id, name, category, tags, price


CATEGORIES = ["weapon", "armor", "potion", "scroll", "food", "tool", "gem", "key"]
TAGS = ["rare", "common", "heavy", "light", "magic", "cursed", "blessed", "old", "new", "shiny"]
items = []
seed = 12345
for i in range(300_000):
    seed = (seed * 1103515245 + 12345) % 2147483648
    tags = [TAGS[seed % 10], TAGS[(seed // 10) % 10], TAGS[(seed // 100) % 10]]
    items.append(Item(i, "item" + str(i), CATEGORIES[(seed // 1000) % 8], tags, (seed // 8000) % 10000))
by_category = {}
tag_counts = {}
for it in items:
    by_category.setdefault(it.category, []).append(it)
    for t in it.tags:
        tag_counts[t] = tag_counts.get(t, 0) + 1
for c in CATEGORIES:
    xs = by_category[c]
    xs.sort(key=lambda x: (x.price, x.id))
    total = sum(x.price for x in xs)
    print(f"{c}: {len(xs)} items, total {total}, cheapest {xs[0].name} {xs[1].name} {xs[2].name}")
for t in TAGS:
    print(f"{t}: {tag_counts[t]}")
lines = [f"{x.id};{x.name};{x.category};{x.price};{'|'.join(x.tags)}" for x in items]
report = "\n".join(lines)
print(f"report: {len(report)} bytes")
