/* Entity-component-system: 50,000 entities in sparse-set stores, 300 frames of a movement
   system and a damage system with despawn/spawn churn (same work as the other versions;
   World and the stores follow Soarer's std `ecs` module). */
#include <stdio.h>
#include <stdlib.h>
enum { SIZE = 1000000, N = 50000, FRAMES = 300 };
typedef struct { long x, y; } V2;
typedef struct { long index, gen; } Entity;

#define GROW(arr, len, cap) do { if ((len) == (cap)) { (cap) = (cap) ? (cap) * 2 : 16; \
    (arr) = realloc((arr), (size_t)(cap) * sizeof *(arr)); } } while (0)

typedef struct { long *gens; char *alive; long *free_; long n, cap, nfree, capfree, count; } World;
static Entity spawn(World *w) {
    w->count++;
    if (w->nfree) {
        long i = w->free_[--w->nfree];
        w->alive[i] = 1;
        return (Entity){i, w->gens[i]};
    }
    if (w->n == w->cap) {
        w->cap = w->cap ? w->cap * 2 : 16;
        w->gens = realloc(w->gens, w->cap * sizeof *w->gens);
        w->alive = realloc(w->alive, w->cap);
    }
    w->gens[w->n] = 0;
    w->alive[w->n] = 1;
    return (Entity){w->n++, 0};
}
static void despawn(World *w, Entity e) {
    if (!(e.index < w->n && w->alive[e.index] && w->gens[e.index] == e.gen)) { fputs("dead\n", stderr); exit(1); }
    w->alive[e.index] = 0;
    w->gens[e.index]++;
    GROW(w->free_, w->nfree, w->capfree);
    w->free_[w->nfree++] = e.index;
    w->count--;
}

/* one sparse-set store per component type */
#define STORE(NAME, T)                                                                      \
    typedef struct { T *items; long *ids, *gens, *sparse; long n, cap, ns, caps; } NAME;    \
    static int NAME##_has(NAME *s, Entity e) {                                              \
        return e.index < s->ns && s->sparse[e.index] >= 0 && s->gens[s->sparse[e.index]] == e.gen; \
    }                                                                                       \
    static void NAME##_add(NAME *s, Entity e, T item) {                                     \
        while (s->ns <= e.index) { GROW(s->sparse, s->ns, s->caps); s->sparse[s->ns++] = -1; } \
        long i = s->sparse[e.index];                                                        \
        if (i >= 0) { s->items[i] = item; s->gens[i] = e.gen; return; }                     \
        if (s->n == s->cap) {                                                               \
            s->cap = s->cap ? s->cap * 2 : 16;                                              \
            s->items = realloc(s->items, s->cap * sizeof *s->items);                        \
            s->ids = realloc(s->ids, s->cap * sizeof *s->ids);                              \
            s->gens = realloc(s->gens, s->cap * sizeof *s->gens);                           \
        }                                                                                   \
        s->sparse[e.index] = s->n;                                                          \
        s->items[s->n] = item; s->ids[s->n] = e.index; s->gens[s->n] = e.gen; s->n++;       \
    }                                                                                       \
    static void NAME##_remove(NAME *s, Entity e) {                                          \
        if (!NAME##_has(s, e)) return;                                                      \
        long i = s->sparse[e.index], last = s->n - 1;                                       \
        if (i != last) {                                                                    \
            s->items[i] = s->items[last]; s->ids[i] = s->ids[last]; s->gens[i] = s->gens[last]; \
            s->sparse[s->ids[i]] = i;                                                       \
        }                                                                                   \
        s->n--;                                                                             \
        s->sparse[e.index] = -1;                                                            \
    }                                                                                       \
    static long NAME##_slot(NAME *s, long index) { return index < s->ns ? s->sparse[index] : -1; }
STORE(V2Store, V2)
STORE(IntStore, long)

static long seed = 12345;
static long rnd(void) { seed = (seed * 1103515245 + 12345) % 2147483648L; return seed / 65536; }
static World world; static V2Store pos, vel; static IntStore hp;
static void spawn_one(void) {
    Entity e = spawn(&world);
    long x = rnd() % SIZE, y = rnd() % SIZE;
    V2Store_add(&pos, e, (V2){x, y});
    long vx = rnd() % 2001 - 1000, vy = rnd() % 2001 - 1000;
    V2Store_add(&vel, e, (V2){vx, vy});
    if (e.index % 3 == 0) IntStore_add(&hp, e, 20 + rnd() % 200);
}
int main(void) {
    for (int i = 0; i < N; i++) spawn_one();
    long despawned = 0;
    Entity *dead = NULL; long ndead = 0, capdead = 0;
    for (int frame = 0; frame < FRAMES; frame++) {
        for (long i = 0; i < vel.n; i++) {
            long s = V2Store_slot(&pos, vel.ids[i]);
            V2 p = pos.items[s], v = vel.items[i];
            long x = p.x + v.x, y = p.y + v.y, vx = v.x, vy = v.y;
            if (x < 0 || x >= SIZE) { vx = -vx; x = p.x; }
            if (y < 0 || y >= SIZE) { vy = -vy; y = p.y; }
            pos.items[s] = (V2){x, y};
            if (vx != v.x || vy != v.y) vel.items[i] = (V2){vx, vy};
        }
        ndead = 0;
        for (long i = 0; i < hp.n; i++) {
            long h = hp.items[i] - 1 - hp.ids[i] % 3;
            hp.items[i] = h;
            if (h <= 0) { GROW(dead, ndead, capdead); dead[ndead++] = (Entity){hp.ids[i], hp.gens[i]}; }
        }
        for (long k = 0; k < ndead; k++) {
            V2Store_remove(&pos, dead[k]); V2Store_remove(&vel, dead[k]); IntStore_remove(&hp, dead[k]);
            despawn(&world, dead[k]);
        }
        despawned += ndead;
        for (long k = 0; k < ndead; k++) spawn_one();
    }
    long sx = 0, sy = 0, th = 0;
    for (long i = 0; i < pos.n; i++) { sx += pos.items[i].x; sy += pos.items[i].y; }
    for (long i = 0; i < hp.n; i++) th += hp.items[i];
    printf("alive %ld, despawned %ld, with health %ld\n", world.count, despawned, hp.n);
    printf("position sums %ld %ld, health sum %ld\n", sx, sy, th);
    return 0;
}
