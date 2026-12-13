use std::ops::{Add, Mul};
use std::time::Instant;
#[derive(Clone, Copy)]
struct V3 { x: f64, y: f64, z: f64 }
impl Add for V3 { type Output = V3; fn add(self, b: V3) -> V3 { V3 { x: self.x + b.x, y: self.y + b.y, z: self.z + b.z } } }
impl Mul<f64> for V3 { type Output = V3; fn mul(self, s: f64) -> V3 { V3 { x: self.x * s, y: self.y * s, z: self.z * s } } }
#[derive(Clone, Copy)]
struct Particle { pos: V3, vel: V3 }
fn main() {
    let n = 1_000_000;
    let mut ps: Vec<Particle> = Vec::with_capacity(n);
    for i in 0..n {
        let f = i as f64;
        ps.push(Particle { pos: V3 { x: f * 0.001, y: 0.0, z: 0.0 }, vel: V3 { x: 1.0, y: f * 0.000001, z: -1.0 } });
    }
    let t0 = Instant::now();
    for _ in 0..30 {
        let dt = 0.016;
        for p in ps.iter_mut() {
            let mut v = p.vel + V3 { x: 0.0, y: -9.8, z: 0.0 } * dt;
            let mut np = p.pos + v * dt;
            if np.y < 0.0 { np.y = -np.y; v.y = -v.y * 0.8; }
            *p = Particle { pos: np, vel: v };
        }
    }
    let ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!("serial:   {:.2} ms/step\ncheck: {:.0}", ms / 30.0, (ps[n - 1].pos.y * 1000.0).round());
}
