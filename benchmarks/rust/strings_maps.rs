// std HashMap with its default (SipHash, DoS-resistant) hasher: the idiomatic choice.
use std::collections::HashMap;
fn main() {
    let words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"];
    let mut counts: HashMap<String, i64> = HashMap::new();
    let mut total: i64 = 0;
    for i in 0..1_000_000i64 {
        let w = format!("{}{}", words[((i * 7 + i / 3) % 8) as usize], i % 100);
        total += w.len() as i64;
        *counts.entry(w).or_insert(0) += 1;
    }
    println!("{} {}", counts.len(), total);
    let parts: Vec<String> = (0..200_000).map(|i: i64| i.to_string()).collect();
    let joined = parts.join(",");
    let back: Vec<String> = joined.split(',').map(String::from).collect();
    println!("{} {}", joined.len(), back.len());
}
