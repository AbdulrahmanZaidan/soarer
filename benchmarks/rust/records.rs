// Objects, strings and collections: 300,000 records with names and tag lists, grouped by
// category in a map, tags counted, each group sorted by price, and a text report built
// (same work as the other versions).
use std::collections::HashMap;
use std::rc::Rc;
struct Item {
    id: i64,
    name: String,
    category: String,
    tags: Vec<String>,
    price: i64,
}
fn main() {
    let categories = ["weapon", "armor", "potion", "scroll", "food", "tool", "gem", "key"];
    let tag_names = ["rare", "common", "heavy", "light", "magic", "cursed", "blessed", "old", "new", "shiny"];
    let mut items: Vec<Rc<Item>> = Vec::new();
    let mut seed: i64 = 12345;
    for i in 0..300_000i64 {
        seed = (seed * 1103515245 + 12345) % 2147483648;
        let tags = vec![
            tag_names[(seed % 10) as usize].to_string(),
            tag_names[((seed / 10) % 10) as usize].to_string(),
            tag_names[((seed / 100) % 10) as usize].to_string(),
        ];
        items.push(Rc::new(Item {
            id: i,
            name: format!("item{}", i),
            category: categories[((seed / 1000) % 8) as usize].to_string(),
            tags,
            price: (seed / 8000) % 10000,
        }));
    }
    let mut by_category: HashMap<String, Vec<Rc<Item>>> = HashMap::new();
    let mut tag_counts: HashMap<String, i64> = HashMap::new();
    for it in &items {
        by_category.entry(it.category.clone()).or_default().push(Rc::clone(it));
        for t in &it.tags {
            *tag_counts.entry(t.clone()).or_insert(0) += 1;
        }
    }
    for c in categories {
        let xs = by_category.get_mut(c).unwrap();
        xs.sort_by(|a, b| (a.price, a.id).cmp(&(b.price, b.id)));
        let total: i64 = xs.iter().map(|x| x.price).sum();
        println!("{}: {} items, total {}, cheapest {} {} {}", c, xs.len(), total, xs[0].name, xs[1].name, xs[2].name);
    }
    for t in tag_names {
        println!("{}: {}", t, tag_counts[t]);
    }
    let lines: Vec<String> = items
        .iter()
        .map(|x| format!("{};{};{};{};{}", x.id, x.name, x.category, x.price, x.tags.join("|")))
        .collect();
    let report = lines.join("\n");
    println!("report: {} bytes", report.len());
}
