// Entity-component-system: 50,000 entities in sparse-set stores, 300 frames of a movement
// system and a damage system with despawn/spawn churn (same work as the other versions;
// World and Store follow Soarer's std `ecs` module).
package main

import "fmt"

const (
	size   = 1000000
	n      = 50000
	frames = 300
)

type V2 struct{ x, y int64 }
type Entity struct{ index, gen int64 }

type World struct {
	gens  []int64
	alive []bool
	free  []int64
	count int64
}

func (w *World) spawn() Entity {
	w.count++
	if len(w.free) > 0 {
		i := w.free[len(w.free)-1]
		w.free = w.free[:len(w.free)-1]
		w.alive[i] = true
		return Entity{i, w.gens[i]}
	}
	w.gens = append(w.gens, 0)
	w.alive = append(w.alive, true)
	return Entity{int64(len(w.gens) - 1), 0}
}

func (w *World) despawn(e Entity) {
	if !(e.index < int64(len(w.gens)) && w.alive[e.index] && w.gens[e.index] == e.gen) {
		panic("despawn of a dead entity")
	}
	w.alive[e.index] = false
	w.gens[e.index]++
	w.free = append(w.free, e.index)
	w.count--
}

type Store[T any] struct {
	items             []T
	ids, gens, sparse []int64
}

func (s *Store[T]) has(e Entity) bool {
	return e.index < int64(len(s.sparse)) && s.sparse[e.index] >= 0 && s.gens[s.sparse[e.index]] == e.gen
}

func (s *Store[T]) add(e Entity, item T) {
	for int64(len(s.sparse)) <= e.index {
		s.sparse = append(s.sparse, -1)
	}
	i := s.sparse[e.index]
	if i >= 0 {
		s.items[i] = item
		s.gens[i] = e.gen
		return
	}
	s.sparse[e.index] = int64(len(s.items))
	s.items = append(s.items, item)
	s.ids = append(s.ids, e.index)
	s.gens = append(s.gens, e.gen)
}

func (s *Store[T]) remove(e Entity) {
	if !s.has(e) {
		return
	}
	i := s.sparse[e.index]
	last := int64(len(s.items) - 1)
	if i != last {
		s.items[i] = s.items[last]
		s.ids[i] = s.ids[last]
		s.gens[i] = s.gens[last]
		s.sparse[s.ids[i]] = i
	}
	s.items = s.items[:last]
	s.ids = s.ids[:last]
	s.gens = s.gens[:last]
	s.sparse[e.index] = -1
}

func (s *Store[T]) slot(index int64) int64 {
	if index < int64(len(s.sparse)) {
		return s.sparse[index]
	}
	return -1
}

var (
	seed  int64 = 12345
	world World
	pos   Store[V2]
	vel   Store[V2]
	hp    Store[int64]
)

func rnd() int64 {
	seed = (seed*1103515245 + 12345) % 2147483648
	return seed / 65536
}

func spawnOne() {
	e := world.spawn()
	x := rnd() % size
	y := rnd() % size
	pos.add(e, V2{x, y})
	vx := rnd()%2001 - 1000
	vy := rnd()%2001 - 1000
	vel.add(e, V2{vx, vy})
	if e.index%3 == 0 {
		hp.add(e, 20+rnd()%200)
	}
}

func main() {
	for i := 0; i < n; i++ {
		spawnOne()
	}
	despawned := 0
	var dead []Entity
	for frame := 0; frame < frames; frame++ {
		for i := range vel.items {
			s := pos.slot(vel.ids[i])
			p, v := pos.items[s], vel.items[i]
			x, y, vx, vy := p.x+v.x, p.y+v.y, v.x, v.y
			if x < 0 || x >= size {
				vx, x = -vx, p.x
			}
			if y < 0 || y >= size {
				vy, y = -vy, p.y
			}
			pos.items[s] = V2{x, y}
			if vx != v.x || vy != v.y {
				vel.items[i] = V2{vx, vy}
			}
		}
		dead = dead[:0]
		for i := range hp.items {
			h := hp.items[i] - 1 - hp.ids[i]%3
			hp.items[i] = h
			if h <= 0 {
				dead = append(dead, Entity{hp.ids[i], hp.gens[i]})
			}
		}
		for _, e := range dead {
			pos.remove(e)
			vel.remove(e)
			hp.remove(e)
			world.despawn(e)
		}
		despawned += len(dead)
		for k := 0; k < len(dead); k++ {
			spawnOne()
		}
	}
	var sx, sy, th int64
	for _, p := range pos.items {
		sx += p.x
		sy += p.y
	}
	for _, h := range hp.items {
		th += h
	}
	fmt.Printf("alive %d, despawned %d, with health %d\n", world.count, despawned, len(hp.items))
	fmt.Printf("position sums %d %d, health sum %d\n", sx, sy, th)
}
