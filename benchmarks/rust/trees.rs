// Allocation: binary trees built and walked, then freed (same work as the other versions).
struct Node {
    left: Option<Box<Node>>,
    right: Option<Box<Node>>,
}
fn make(d: i32) -> Box<Node> {
    if d == 0 {
        return Box::new(Node { left: None, right: None });
    }
    Box::new(Node { left: Some(make(d - 1)), right: Some(make(d - 1)) })
}
fn count(n: &Node) -> i64 {
    let mut t = 1;
    if let Some(l) = &n.left { t += count(l); }
    if let Some(r) = &n.right { t += count(r); }
    t
}
const MIN_DEPTH: i32 = 4;
const MAX_DEPTH: i32 = 16;
fn main() {
    let stretch = make(MAX_DEPTH + 1);
    println!("stretch tree of depth {}: {} nodes", MAX_DEPTH + 1, count(&stretch));
    drop(stretch);
    let long_lived = make(MAX_DEPTH);
    let mut d = MIN_DEPTH;
    while d <= MAX_DEPTH {
        let trees: i64 = 1 << (MAX_DEPTH - d + MIN_DEPTH);
        let mut nodes = 0;
        for _ in 0..trees { nodes += count(&make(d)); }
        println!("{} trees of depth {}: {} nodes", trees, d, nodes);
        d += 2;
    }
    println!("long-lived tree of depth {}: {} nodes", MAX_DEPTH, count(&long_lived));
}
