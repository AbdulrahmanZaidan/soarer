# Entity-component-system: 50,000 entities in sparse-set stores, 300 frames of a movement
# system and a damage system with despawn/spawn churn (same work as the other versions;
# World and Store follow Soarer's std `ecs` module).
SIZE, N, FRAMES = 1_000_000, 50_000, 300


class World:
    def __init__(self):
        self.gens, self.alive_, self.free, self.count = [], [], [], 0

    def spawn(self):
        self.count += 1
        if self.free:
            i = self.free.pop()
            self.alive_[i] = True
            return (i, self.gens[i])
        self.gens.append(0)
        self.alive_.append(True)
        return (len(self.gens) - 1, 0)

    def alive(self, e):
        i, g = e
        return i < len(self.gens) and self.alive_[i] and self.gens[i] == g

    def despawn(self, e):
        if not self.alive(e):
            raise RuntimeError("despawn of a dead entity")
        i = e[0]
        self.alive_[i] = False
        self.gens[i] += 1
        self.free.append(i)
        self.count -= 1


class Store:
    def __init__(self):
        self.items, self.ids, self.gens, self.sparse = [], [], [], []

    def has(self, e):
        i, g = e
        return i < len(self.sparse) and self.sparse[i] >= 0 and self.gens[self.sparse[i]] == g

    def add(self, e, item):
        idx, g = e
        while len(self.sparse) <= idx:
            self.sparse.append(-1)
        i = self.sparse[idx]
        if i >= 0:
            self.items[i] = item
            self.gens[i] = g
            return
        self.sparse[idx] = len(self.items)
        self.items.append(item)
        self.ids.append(idx)
        self.gens.append(g)

    def remove(self, e):
        if not self.has(e):
            return
        i = self.sparse[e[0]]
        last = len(self.items) - 1
        if i != last:
            self.items[i] = self.items[last]
            self.ids[i] = self.ids[last]
            self.gens[i] = self.gens[last]
            self.sparse[self.ids[i]] = i
        self.items.pop()
        self.ids.pop()
        self.gens.pop()
        self.sparse[e[0]] = -1

    def slot(self, index):
        return self.sparse[index] if index < len(self.sparse) else -1


class Rng:
    s = 12345

    def next(self):
        self.s = (self.s * 1103515245 + 12345) % 2147483648
        return self.s // 65536


world, pos, vel, hp, rng = World(), Store(), Store(), Store(), Rng()


def spawn_one():
    e = world.spawn()
    pos.add(e, (rng.next() % SIZE, rng.next() % SIZE))
    vel.add(e, (rng.next() % 2001 - 1000, rng.next() % 2001 - 1000))
    if e[0] % 3 == 0:
        hp.add(e, 20 + rng.next() % 200)


for _ in range(N):
    spawn_one()
despawned = 0
for frame in range(FRAMES):
    pitems, vitems, vids = pos.items, vel.items, vel.ids
    for i in range(len(vitems)):
        s = pos.slot(vids[i])
        px, py = pitems[s]
        vx0, vy0 = vitems[i]
        x, y, vx, vy = px + vx0, py + vy0, vx0, vy0
        if x < 0 or x >= SIZE:
            vx, x = -vx, px
        if y < 0 or y >= SIZE:
            vy, y = -vy, py
        pitems[s] = (x, y)
        if vx != vx0 or vy != vy0:
            vitems[i] = (vx, vy)
    dead = []
    for i in range(len(hp.items)):
        h = hp.items[i] - 1 - hp.ids[i] % 3
        hp.items[i] = h
        if h <= 0:
            dead.append((hp.ids[i], hp.gens[i]))
    for e in dead:
        pos.remove(e)
        vel.remove(e)
        hp.remove(e)
        world.despawn(e)
    despawned += len(dead)
    for _ in range(len(dead)):
        spawn_one()
sx = sum(p[0] for p in pos.items)
sy = sum(p[1] for p in pos.items)
print(f"alive {world.count}, despawned {despawned}, with health {len(hp.items)}")
print(f"position sums {sx} {sy}, health sum {sum(hp.items)}")
