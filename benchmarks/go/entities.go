package main

import (
	"fmt"
	"math"
	"time"
)

type V3 struct{ x, y, z float64 }

func (a V3) add(b V3) V3      { return V3{a.x + b.x, a.y + b.y, a.z + b.z} }
func (a V3) mul(s float64) V3 { return V3{a.x * s, a.y * s, a.z * s} }

type Particle struct{ pos, vel V3 }

func main() {
	const n = 1000000
	ps := make([]Particle, 0, n)
	for i := 0; i < n; i++ {
		f := float64(i)
		ps = append(ps, Particle{V3{f * 0.001, 0, 0}, V3{1, f * 0.000001, -1}})
	}
	t0 := time.Now()
	for s := 0; s < 30; s++ {
		const dt = 0.016
		for k := range ps {
			p := &ps[k]
			v := p.vel.add(V3{0, -9.8, 0}.mul(dt))
			np := p.pos.add(v.mul(dt))
			if np.y < 0 {
				np.y = -np.y
				v.y = -v.y * 0.8
			}
			*p = Particle{np, v}
		}
	}
	ms := float64(time.Since(t0).Microseconds()) / 1000
	fmt.Printf("serial:   %.2f ms/step\ncheck: %.0f\n", ms/30, math.Round(ps[n-1].pos.y*1000))
}
