// Entity-component-system: 50,000 entities in sparse-set stores, 300 frames of a movement
// system and a damage system with despawn/spawn churn (same work as the other versions;
// World and Store follow Soarer's std `ecs` module).
#include <cstdio>
#include <cstdlib>
#include <vector>
constexpr long SIZE = 1000000, N = 50000, FRAMES = 300;
struct V2 { long x, y; };
struct Entity { long index, gen; };

struct World {
    std::vector<long> gens, free_;
    std::vector<bool> alive_;
    long count = 0;
    Entity spawn() {
        count++;
        if (!free_.empty()) {
            long i = free_.back();
            free_.pop_back();
            alive_[i] = true;
            return {i, gens[i]};
        }
        gens.push_back(0);
        alive_.push_back(true);
        return {long(gens.size()) - 1, 0};
    }
    bool alive(Entity e) const { return e.index < long(gens.size()) && alive_[e.index] && gens[e.index] == e.gen; }
    void despawn(Entity e) {
        if (!alive(e)) { std::fputs("dead\n", stderr); std::exit(1); }
        alive_[e.index] = false;
        gens[e.index]++;
        free_.push_back(e.index);
        count--;
    }
};

template <class T> struct Store {
    std::vector<T> items;
    std::vector<long> ids, gens, sparse;
    bool has(Entity e) const {
        return e.index < long(sparse.size()) && sparse[e.index] >= 0 && gens[sparse[e.index]] == e.gen;
    }
    void add(Entity e, T item) {
        while (long(sparse.size()) <= e.index) sparse.push_back(-1);
        long i = sparse[e.index];
        if (i >= 0) { items[i] = item; gens[i] = e.gen; return; }
        sparse[e.index] = long(items.size());
        items.push_back(item);
        ids.push_back(e.index);
        gens.push_back(e.gen);
    }
    void remove(Entity e) {
        if (!has(e)) return;
        long i = sparse[e.index], last = long(items.size()) - 1;
        if (i != last) {
            items[i] = items[last];
            ids[i] = ids[last];
            gens[i] = gens[last];
            sparse[ids[i]] = i;
        }
        items.pop_back();
        ids.pop_back();
        gens.pop_back();
        sparse[e.index] = -1;
    }
    long slot(long index) const { return index < long(sparse.size()) ? sparse[index] : -1; }
};

static long seed = 12345;
static long rnd() { seed = (seed * 1103515245 + 12345) % 2147483648L; return seed / 65536; }
static World world;
static Store<V2> pos, vel;
static Store<long> hp;
static void spawn_one() {
    Entity e = world.spawn();
    long x = rnd() % SIZE, y = rnd() % SIZE;
    pos.add(e, {x, y});
    long vx = rnd() % 2001 - 1000, vy = rnd() % 2001 - 1000;
    vel.add(e, {vx, vy});
    if (e.index % 3 == 0) hp.add(e, 20 + rnd() % 200);
}
int main() {
    for (long i = 0; i < N; i++) spawn_one();
    long despawned = 0;
    std::vector<Entity> dead;
    for (long frame = 0; frame < FRAMES; frame++) {
        for (size_t i = 0; i < vel.items.size(); i++) {
            long s = pos.slot(vel.ids[i]);
            V2 p = pos.items[s], v = vel.items[i];
            long x = p.x + v.x, y = p.y + v.y, vx = v.x, vy = v.y;
            if (x < 0 || x >= SIZE) { vx = -vx; x = p.x; }
            if (y < 0 || y >= SIZE) { vy = -vy; y = p.y; }
            pos.items[s] = {x, y};
            if (vx != v.x || vy != v.y) vel.items[i] = {vx, vy};
        }
        dead.clear();
        for (size_t i = 0; i < hp.items.size(); i++) {
            long h = hp.items[i] - 1 - hp.ids[i] % 3;
            hp.items[i] = h;
            if (h <= 0) dead.push_back({hp.ids[i], hp.gens[i]});
        }
        for (Entity e : dead) {
            pos.remove(e);
            vel.remove(e);
            hp.remove(e);
            world.despawn(e);
        }
        despawned += long(dead.size());
        for (size_t k = 0; k < dead.size(); k++) spawn_one();
    }
    long sx = 0, sy = 0, th = 0;
    for (V2 p : pos.items) { sx += p.x; sy += p.y; }
    for (long h : hp.items) th += h;
    std::printf("alive %ld, despawned %ld, with health %zu\n", world.count, despawned, hp.items.size());
    std::printf("position sums %ld %ld, health sum %ld\n", sx, sy, th);
}
