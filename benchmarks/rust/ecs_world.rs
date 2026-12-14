// Entity-component-system: 50,000 entities in sparse-set stores, 300 frames of a movement
// system and a damage system with despawn/spawn churn (same work as the other versions;
// World and Store follow Soarer's std `ecs` module).
const SIZE: i64 = 1_000_000;
const N: i64 = 50_000;
const FRAMES: i64 = 300;
#[derive(Clone, Copy)]
struct V2 { x: i64, y: i64 }
#[derive(Clone, Copy)]
struct Entity { index: i64, gen: i64 }

#[derive(Default)]
struct World { gens: Vec<i64>, alive: Vec<bool>, free: Vec<i64>, count: i64 }
impl World {
    fn spawn(&mut self) -> Entity {
        self.count += 1;
        if let Some(i) = self.free.pop() {
            self.alive[i as usize] = true;
            return Entity { index: i, gen: self.gens[i as usize] };
        }
        self.gens.push(0);
        self.alive.push(true);
        Entity { index: self.gens.len() as i64 - 1, gen: 0 }
    }
    fn is_alive(&self, e: Entity) -> bool {
        (e.index as usize) < self.gens.len() && self.alive[e.index as usize] && self.gens[e.index as usize] == e.gen
    }
    fn despawn(&mut self, e: Entity) {
        if !self.is_alive(e) { panic!("despawn of a dead entity"); }
        let i = e.index as usize;
        self.alive[i] = false;
        self.gens[i] += 1;
        self.free.push(e.index);
        self.count -= 1;
    }
}

struct Store<T> { items: Vec<T>, ids: Vec<i64>, gens: Vec<i64>, sparse: Vec<i64> }
impl<T: Copy> Store<T> {
    fn new() -> Self { Store { items: Vec::new(), ids: Vec::new(), gens: Vec::new(), sparse: Vec::new() } }
    fn has(&self, e: Entity) -> bool {
        let i = e.index as usize;
        i < self.sparse.len() && self.sparse[i] >= 0 && self.gens[self.sparse[i] as usize] == e.gen
    }
    fn add(&mut self, e: Entity, item: T) {
        while self.sparse.len() <= e.index as usize { self.sparse.push(-1); }
        let i = self.sparse[e.index as usize];
        if i >= 0 {
            self.items[i as usize] = item;
            self.gens[i as usize] = e.gen;
            return;
        }
        self.sparse[e.index as usize] = self.items.len() as i64;
        self.items.push(item);
        self.ids.push(e.index);
        self.gens.push(e.gen);
    }
    fn remove(&mut self, e: Entity) {
        if !self.has(e) { return; }
        let i = self.sparse[e.index as usize] as usize;
        let last = self.items.len() - 1;
        if i != last {
            self.items[i] = self.items[last];
            self.ids[i] = self.ids[last];
            self.gens[i] = self.gens[last];
            let moved = self.ids[i] as usize;
            self.sparse[moved] = i as i64;
        }
        self.items.pop();
        self.ids.pop();
        self.gens.pop();
        self.sparse[e.index as usize] = -1;
    }
    fn slot(&self, index: i64) -> i64 {
        if (index as usize) < self.sparse.len() { self.sparse[index as usize] } else { -1 }
    }
}

struct Game { world: World, pos: Store<V2>, vel: Store<V2>, hp: Store<i64>, seed: i64 }
impl Game {
    fn rnd(&mut self) -> i64 {
        self.seed = (self.seed * 1103515245 + 12345) % 2147483648;
        self.seed / 65536
    }
    fn spawn_one(&mut self) {
        let e = self.world.spawn();
        let (x, y) = (self.rnd() % SIZE, self.rnd() % SIZE);
        self.pos.add(e, V2 { x, y });
        let (vx, vy) = (self.rnd() % 2001 - 1000, self.rnd() % 2001 - 1000);
        self.vel.add(e, V2 { x: vx, y: vy });
        if e.index % 3 == 0 {
            let h = 20 + self.rnd() % 200;
            self.hp.add(e, h);
        }
    }
}

fn main() {
    let mut g = Game { world: World::default(), pos: Store::new(), vel: Store::new(), hp: Store::new(), seed: 12345 };
    for _ in 0..N { g.spawn_one(); }
    let mut despawned = 0;
    let mut dead: Vec<Entity> = Vec::new();
    for _ in 0..FRAMES {
        for i in 0..g.vel.items.len() {
            let s = g.pos.slot(g.vel.ids[i]) as usize;
            let (p, v) = (g.pos.items[s], g.vel.items[i]);
            let (mut x, mut y, mut vx, mut vy) = (p.x + v.x, p.y + v.y, v.x, v.y);
            if x < 0 || x >= SIZE { vx = -vx; x = p.x; }
            if y < 0 || y >= SIZE { vy = -vy; y = p.y; }
            g.pos.items[s] = V2 { x, y };
            if vx != v.x || vy != v.y { g.vel.items[i] = V2 { x: vx, y: vy }; }
        }
        dead.clear();
        for i in 0..g.hp.items.len() {
            let h = g.hp.items[i] - 1 - g.hp.ids[i] % 3;
            g.hp.items[i] = h;
            if h <= 0 { dead.push(Entity { index: g.hp.ids[i], gen: g.hp.gens[i] }); }
        }
        for &e in &dead {
            g.pos.remove(e);
            g.vel.remove(e);
            g.hp.remove(e);
            g.world.despawn(e);
        }
        despawned += dead.len();
        for _ in 0..dead.len() { g.spawn_one(); }
    }
    let (sx, sy): (i64, i64) = (g.pos.items.iter().map(|p| p.x).sum(), g.pos.items.iter().map(|p| p.y).sum());
    let th: i64 = g.hp.items.iter().sum();
    println!("alive {}, despawned {}, with health {}", g.world.count, despawned, g.hp.items.len());
    println!("position sums {} {}, health sum {}", sx, sy, th);
}
