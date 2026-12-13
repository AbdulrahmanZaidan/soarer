fn main() {
    let mut xs: Vec<i64> = Vec::new();
    let mut seed: i64 = 12345;
    for _ in 0..2_000_000 { seed = (seed * 1103515245 + 12345) % 2147483648; xs.push(seed); }
    xs.sort_unstable();
    let ok = xs.windows(2).all(|w| w[0] <= w[1]);
    println!("{} {} {}", ok, xs[0], xs[xs.len() - 1]);
}
