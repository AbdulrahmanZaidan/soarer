# Game development with Soarer

Soarer ships with the foundations for games: a window with input and 2D drawing, vector and
matrix math with transforms, frustum culling and picking, triangle meshes with OBJ loading,
a scene graph, rigid-body physics with a fixed time step, a broad-phase collision grid,
an entity-component store, custom allocators, parallel loops,
and direct OpenGL access. Everything below compiles and runs today; the demos are in
[examples/games](../examples/games).

Windowed programs need SDL2 (`brew install sdl2`).

## The window module

```soarer
use window
use math

win = Window("Hello window", 640, 360)
x = 100.0
loop while win.is_open()
    win.poll()                                   -- handle events; Esc or closing quits
    when win.key_down(KEY_RIGHT) => x += 200.0 * win.dt
    when win.key_down(KEY_LEFT) => x -= 200.0 * win.dt
    win.clear(rgb(18, 20, 28))
    win.fill_rect(x, 160.0, 40.0, 40.0, rgb(90, 200, 140))
    win.draw_text("ARROWS TO MOVE", 20.0, 20.0, 2.0, rgb(230, 230, 240))
    win.present()                                -- show the frame (vsync by default)
end
```

| Task / field | Purpose |
|---|---|
| `Window(title, w, h, vsync = true)` | open a window with a hardware-accelerated renderer |
| `is_open()`, `close()`, `poll()` | the main loop |
| `dt` | seconds since the previous frame (capped at 0.1) |
| `key_down(KEY_X)`, `key_pressed(KEY_X)` | held this frame / went down this frame |
| `mouse_x`, `mouse_y`, `mouse_clicked()` | mouse state |
| `clear`, `fill_rect`, `draw_rect`, `draw_line`, `draw_point`, `fill_circle`, `fill_triangle` | 2D drawing |
| `draw_triangles([Vertex])` | batched colored triangles (used by the 3D demo) |
| `draw_text(text, x, y, scale, color)`, `text_width` | built-in 5x7 pixel font |
| `present()`, `screenshot(path)` | finish a frame; save a BMP |
| `frame()`, `set_title(t)` | frame counter; window title |

Key constants: `KEY_A` to `KEY_Z`, `KEY_0` to `KEY_9`, `KEY_SPACE`, `KEY_RETURN`, `KEY_ESCAPE`,
`KEY_BACKSPACE`, `KEY_TAB`, `KEY_LEFT/RIGHT/UP/DOWN`, `KEY_LSHIFT`, `KEY_LCTRL`, `KEY_LALT`.

**Automated runs.** `SOARER_FRAMES=N` closes the window after N frames and
`SOARER_SCREENSHOT=file.bmp` saves the last frame. With `SDL_VIDEODRIVER=dummy` and
`SDL_RENDER_DRIVER=software` the demos run without a display; the toolchain tests use this.

## Math

`use math` provides `Vec2`, `Vec3`, `Vec4`, `Quat`, `Mat4` (column-major), `Color`,
`Rect`, `AABB` and `Ray`, with operators and helpers: `dot`, `cross`, `length`,
`normalized`, `lerp`, `smoothstep`, `radians`, `quat_axis_angle`, `quat_slerp`,
`mat4_perspective`, `mat4_look_at`, `Mat4.point`, `Mat4.transform`, `mat4_translate/scale/rotate_x/y/z`, `ray_sphere`,
`ray_aabb`, `circles_overlap`, `circle_rect`.

```soarer
use math

a = Vec3(1.0, 0.0, 0.0)
b = Vec3(0.0, 1.0, 0.0)
show a.cross(b), (a + b).length(), a.dot(b)
mvp = mat4_perspective(radians(60.0), 16.0 / 9.0, 0.1, 100.0) * mat4_translate(Vec3(0.0, 0.0, -5.0))
show mvp.point(Vec3(0.0, 0.0, 0.0))
hit = ray_sphere(Ray(Vec3(0.0, 0.0, 0.0), Vec3(0.0, 0.0, -1.0)), Vec3(0.0, 0.0, -5.0), 1.0)
show hit ?? -1.0
```

### Transforms, culling and picking

`Transform` holds a position, a rotation (`Quat`) and a scale; `matrix()` gives the model
matrix, `point` and `direction` apply it, `combine(child)` composes a scene hierarchy and
`inverse()` undoes it. `quat_euler(pitch, yaw, roll)` and `quat_between(a, b)` build
rotations. `Mat4.inverse()` gives `Mat4?` (empty for a singular matrix).

```soarer
use math

proj = mat4_perspective(radians(60.0), 16.0 / 9.0, 0.1, 100.0)
view = mat4_look_at(Vec3(0.0, 2.0, 8.0), Vec3(0.0, 0.0, 0.0), Vec3(0.0, 1.0, 0.0))
vp = proj * view
frustum = frustum_from(vp)                     -- six planes facing inwards
show frustum.aabb_visible(AABB(Vec3(-1.0, -1.0, -1.0), Vec3(1.0, 1.0, 1.0)))   -- true
inv = vp.inverse() ?? mat4_identity()
ray = screen_ray(640.0, 360.0, 1280.0, 720.0, inv)   -- the ray under the mouse
show ray_aabb(ray, AABB(Vec3(-1.0, -1.0, -1.0), Vec3(1.0, 1.0, 1.0))) ?? -1.0
```

Also: `Frustum.sphere_visible`, `Plane`, `plane_at`, `ray_plane`, `ray_triangle`,
`AABB.union`, `expand`, `size`, `transformed(Mat4)` and `aabb_of(points)`.

## Meshes

`use mesh` gives `Mesh`: `vertices` (`MeshVertex` with position, normal and UV) and
`indices` (three per triangle, counter-clockwise from outside).

| Task | Purpose |
|---|---|
| `mesh_cube(size)`, `mesh_plane(w, d, segments)`, `mesh_sphere(radius, rings, segments)` | built-in shapes with normals and UVs |
| `parse_obj(text)`, `load_obj(path)` | Wavefront OBJ: `v`, `vt`, `vn`, `f` (polygons are split, negative indices work); errors name the line |
| `add_vertex`, `add_triangle`, `append(other)` | build meshes |
| `compute_normals()` | smooth, area-weighted normals |
| `transformed(Mat4)` | a moved copy; normals use the inverse transpose |
| `bounds()`, `raycast(ray)` | bounding box; nearest triangle hit as `(distance, triangle)` |

```soarer
use mesh

ship = parse_obj("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
show ship.triangle_count(), ship.vertices[0].normal      -- 1 (0.0, 0.0, 1.0)
```

## Broad-phase collision

`use spatial` gives `SpatialGrid(cell)`, a uniform grid over 3D boxes. `insert(id, box)`
(again to move), `remove(id)`, `clear()`, `query(box)` for the ids in a region, and
`pairs()` for every pair of ids whose boxes overlap, each once. Use a cell about the size of
a typical object; then the exact test runs only on the pairs the grid returns.
`tests/run/spatial_grid.soar` checks it against a brute-force search.

## Scene graph

`use scene` gives `Node`: a name, a `local` transform relative to its parent, `children`,
`visible` and a free `tag`. Parents are held weakly, so a tree never forms a reference cycle.

```soarer
use math
use scene

root = Node("world")
ship = root.add(Node("ship"))
ship.local = Transform(Vec3(10.0, 0.0, 0.0), quat_euler(0.0, PI / 2.0, 0.0))
gun = ship.add(Node("gun"))
gun.local = Transform(Vec3(0.0, 0.0, -2.0))
show gun.path(), gun.to_world(Vec3(0.0, 0.0, 0.0))      -- world/ship/gun, about (8, 0, 0)
each item in root.flatten()                             -- (node, world matrix), parents first
    show item.0.name
end
```

Also `detach()`, `get_parent()`, `root()`, `find(name)`, `count()` and `world_matrix()`.
`add` moves a node from its old parent and refuses to make a node its own ancestor.

## Physics

`use physics` gives `PhysicsWorld` with `Body` values: spheres (`sphere_body(pos, radius,
mass)`), boxes (`box_body(pos, half_size, mass)`) and capsules (`capsule_body(pos, radius,
half_height, mass)`, standing along y: good for characters, limbs, logs and barrels); mass
0 makes a body static. Bodies turn: each has an orientation `rot` (a `Quat`) and an
angular velocity `ang_vel`, with the inertia of a solid sphere, box or capsule.
`b.matrix()` is the model matrix for a unit cube or unit sphere mesh, or for a capsule
mesh built at its size with `mesh_capsule(radius, half_height)` (std mesh), so drawing a
body is one call.

`step(dt)` applies gravity, forces and torques, finds contacts through a `SpatialGrid`
(spheres and capsules by the nearest points of their core segments, against boxes by the
nearest point of the box, and box-box with the separating axis test; a box resting on a
face touches at up to four points, a capsule lying on its side at two), and resolves them with impulses at each point
(restitution, and friction in two directions, per body). Then a bottom-up pass treats each
supporting body as immovable, and overlapping bodies are pushed apart. Balls lose spin to
rolling resistance (`rolling_friction`, 0.02 of their weight), so they roll to a stop.
Touching bodies fall asleep together (`sleeping`) once all of them have stayed nearly still
for half a second: a sleeping body stops being simulated and holds what rests on it until something moving touches it, a force or impulse is applied,
or the game gives it a velocity. After moving one with `pos`, call `wake()`.
`sleep_time = 0.0` turns sleeping off.

`contacts` lists the points touched in the last step; `raycast(ray)` finds the nearest body
(boxes and capsules as they are turned); `apply_force`, `apply_impulse`, `apply_force_at`,
`apply_impulse_at` and `apply_torque` push and spin bodies; `lock_rotation = true` keeps a
body upright (characters); `kinetic_energy()` (moving and turning) and `sleeping_count()`
show when a scene has settled.

Joints tie two bodies (by index; -1 for a fixed point in the world) and return a `Joint`
whose settings can be changed later:

- `add_ball_joint(a, b, anchor)`: the bodies share a point and turn freely about it
  (chains, ragdoll shoulders, pendulums).
- `add_hinge_joint(a, b, anchor, axis)`: they only turn about one axis (doors, wheels,
  knees). `limited`, `lower` and `upper` stop it at angles; `motor_speed` with
  `max_motor_torque` drives it; `world.hinge_angle(j)` reads how far a has turned
  relative to b.
- `add_distance_joint(a, b, pa, pb)`: keeps two points at their distance (a rod). With
  `rope = true` they may come closer; with `spring` (N/m) and `damping` it is a spring that
  rests at `length`.

Jointed bodies do not collide with each other unless `collide` is set, and they sleep and
wake together. `enabled = false` turns a joint off (to break a rope, say).

```soarer
use math
use physics

world = PhysicsWorld()
bob = world.add(sphere_body(Vec3(2.0, 5.0, 0.0), 0.2))
world.add_ball_joint(bob, -1, Vec3(0.0, 5.0, 0.0))        -- a pendulum 2 m long
door = world.add(box_body(Vec3(0.5, 1.0, 0.0), Vec3(0.5, 1.0, 0.05)))
hinge = world.add_hinge_joint(door, -1, Vec3(0.0, 1.0, 0.0), Vec3(0.0, 1.0, 0.0))
hinge.limited = true
hinge.lower = radians(-90.0)
hinge.upper = radians(90.0)
```

### Level geometry and convex shapes

`mesh_body(pos, verts, tris)` makes a static body of triangles: ground with hills, ramps,
rooms, a level loaded from a file. `verts` are points in the body's own space and `tris`
three indices per triangle, counter-clockwise seen from the side bodies rest on; only that
side holds them, so a body below a floor can rise through it. Spheres, capsules, boxes and
hulls collide with meshes, rays hit them, and the character controller walks on them. Each
triangle's bounds are kept, so only the triangles near a body are tested; two meshes never
collide with each other.

`hull_body(pos, points, mass)` makes a convex body: the convex hull of the points (around
the body's centre). It falls, tumbles and stacks like a box, against every kind of body;
it turns with the inertia of its bounding box. Building a hull looks at every plane through
three of the points, so it is meant for shapes of up to a few dozen points (rocks, wedges,
bevelled crates, gems). `convex_hull(points)` gives the hull itself (`verts`, `faces`,
`normals`, `edges`).

```soarer
use math
use physics

world = PhysicsWorld()
ground = [Vec3(-10.0, 0.0, -10.0), Vec3(10.0, 0.0, -10.0), Vec3(10.0, 0.0, 10.0), Vec3(-10.0, 0.0, 10.0)]
world.add(mesh_body(Vec3(0.0, 0.0, 0.0), ground, [0, 2, 1, 0, 3, 2]))
wedge = [Vec3(-0.5, -0.5, -0.5), Vec3(0.5, -0.5, -0.5), Vec3(-0.5, 0.5, -0.5),
         Vec3(-0.5, -0.5, 0.5), Vec3(0.5, -0.5, 0.5), Vec3(-0.5, 0.5, 0.5)]
w = world.add(hull_body(Vec3(0.0, 2.0, 0.0), wedge))
loop 240 times
    world.step(1.0 / 60.0)
end
show round(world.bodies[w].pos.y * 100.0) / 100.0      -- 0.5: resting on a face
```

Fast bodies are swept (`continuous`, on by default): a body that moves more than half its
smallest size in one step is cast along its path against the other bodies first, and stops
where it first touches one, so a bullet-fast ball cannot pass through a thin wall.

### Character controller

`Character(world, pos, radius, half_height)` is a capsule that walks rather than tumbles:
the game moves it, forces do not. Each frame, `move(wish, dt)` takes the wanted level
velocity and:

- slides it along walls instead of stopping dead;
- walks it up steps (edges up to `step_height`, 0.3 m) and slopes up to `max_slope` (45
  degrees), and treats steeper ground as a wall;
- keeps it on the ground walking down slopes and stairs;
- carries it on a moving body it stands on;
- pushes dynamic bodies in its way, no harder than `strength` (500 N), so a light crate
  slides and a heavy one stops it.

`on_ground`, `ground_normal` and `ground_body` say what it stands on; `jump(speed)` jumps;
`teleport(p)` puts it somewhere. It sits in the world as a static capsule (`body`), so
balls bounce off it. `examples/games/character_walk.soar` walks one through stairs, a
ramp, a ledge, a moving platform and crates.

```soarer
use math
use physics

world = PhysicsWorld()
world.add(box_body(Vec3(0.0, -0.5, 0.0), Vec3(20.0, 0.5, 20.0), 0.0))
hero = Character(world, Vec3(0.0, 1.0, 0.0))
loop frame from 0 until 60
    hero.move(Vec3(3.0, 0.0, 0.0), 1.0 / 60.0)           -- 3 m/s along x
    world.step(1.0 / 60.0)
end
show hero.on_ground, round(hero.pos().x)               -- true 3.0
```

`FixedStep(dt)` from `use time` runs the simulation at a steady rate whatever the frame rate:

```soarer
use math
use physics
use time

world = PhysicsWorld()
world.add(box_body(Vec3(0.0, -0.5, 0.0), Vec3(20.0, 0.5, 20.0), 0.0))     -- static ground
ball = world.add(sphere_body(Vec3(0.0, 5.0, 0.0), 0.5))
steps = FixedStep(1.0 / 60.0)
loop frame from 0 until 180
    loop i from 0 until steps.advance(1.0 / 60.0)      -- in a game: win.dt
        world.step(steps.dt)
    end
end
show round(world.bodies[ball].pos.y * 100.0) / 100.0   -- 0.5: resting on the ground
```

Limits, for now: the sweep of a fast body treats it as a ball of its smallest size, and
only its movement, not its turning, is swept; a capsule touches a hull at its ends and its
point nearest the hull's centre; a box or hull meets a mesh only at its own corners (a
small mesh spike can poke into a box). The solver does not
carry impulses from one step to the next, so tall stacks settle a few centimetres off
straight before they sleep; raise `iterations` (20 by default) for stiffer stacks. The
pass that pushes overlapping bodies apart moves them without changing their velocities,
which shifts angular momentum slightly (about 1% in the test below). Joints are solved
with velocities and then put back together by moving the bodies (`fix_passes`, 8 by
default); a long chain under load still stretches by a few millimetres, and the position
passes take a little energy from a swinging pendulum (2% of its speed in the test). The
change of spin of a turning body (as when a thrown stick wobbles) is kept, but never
allowed to add energy, since done step by step it would make long thin bodies spin up.
`tests/run/physics_sim.soar` checks resting, stacking, conservation of momentum and energy,
friction, forces and ray casts; `tests/run/physics_rotation.soar` checks spin from
off-centre pushes, conservation of angular momentum, tipping over, landing on a corner,
rolling (a sliding ball keeps 5/7 of its speed), ramps that hold or let a crate slide,
stacking on a turned crate, and ray casts against turned boxes;
`tests/run/physics_joints.soar` checks capsules resting, falling over and stacking,
capsule ray casts and meshes, a pendulum, a swinging chain, hinge limits and motors, ropes,
springs, joints that do not collide, and a ragdoll that falls and sleeps;
`tests/run/character.soar` checks the character controller on walls, steps, ledges,
jumps, slopes, stairs, a moving platform, crates and a thrown ball.

## Entities and components

`use ecs` gives generational entity handles and sparse-set component stores. A despawned
entity's handle stops working even if its slot is reused.

```soarer
use ecs
use math

world = World()
positions = Store<Vec2>()
velocities = Store<Vec2>()

loop i from 0 until 5
    e = world.spawn()
    positions.add(e, Vec2(i * 1.0, 0.0))
    when i % 2 == 0 => velocities.add(e, Vec2(0.0, 1.0))
end

-- a "system": move everything that has a velocity.
-- Stores keep items densely packed; `ids[k]` is the entity index of `items[k]`.
each k, index in velocities.ids
    s = positions.slot(index)          -- position of that entity in `positions`, or -1
    when s >= 0
        positions.items[s] = positions.items[s] + velocities.items[k] * 0.5
    end
end
show positions.items
```

`examples/games/ecs_swarm.soar` runs 20,000 entities (set `SWARM=n`) with flocking forces
computed in a `parallel each`. The `ecs_world` benchmark (50,000 entities, 300 frames of
movement and damage with despawn and respawn churn) compares the same sparse-set design in
C, C++, Rust, Go and Python: see [the results](../benchmarks/RESULTS.md).

## Allocators

`use memory` provides `Arena` and `Pool` (see [memory.md](memory.md) and
`examples/games/allocators.soar`).

## GPU access with OpenGL

`use gl` opens a window with an OpenGL context and declares the OpenGL functions the demo
uses. Soarer lists are contiguous, so `list.data()` (inside `unsafe`) passes them straight to
the driver without copying. `examples/games/gpu_interop.soar` draws a rotating, depth-tested
cube and reads the center pixel back from the GPU to verify the result:

```text
$ SOARER_FRAMES=30 soarer run examples/games/gpu_interop.soar
GPU: Apple M4 / OpenGL 2.1 Metal - 91.7
center pixel read back from GPU: 240, 90, 80
cube rendered: yes
gl errors: 0
```

`examples/games/gpu_particles.soar` simulates a fountain of 100,000 particles with SIMD
vectors. Each particle is one `f32x4` (x, y, z, 1) in a plain `[f32]` list, the layout
OpenGL reads, so the driver draws the simulation's own list with no copy. With
`SOARER_FRAMES` set, it also runs a scalar version of the same arithmetic, checks the two
agree exactly, times both, and counts lit pixels in the frame read back from the GPU:

```text
$ SOARER_FRAMES=5 soarer run --release examples/games/gpu_particles.soar
particles: 100000, 120 steps
simd matches scalar: yes
ms per step: simd 0.20225, scalar 0.27590832
GPU: Apple M4 / OpenGL 2.1 Metal - 91.7
lit pixels in the last frame: 37832
particles rendered: yes
gl errors: 0
```

These timings are from one run on an Apple M4 and will differ on other machines. The
scalar loop is already partly vectorized by LLVM, which is why the gap is small here; on
a plain loop like `y = a*x + y` over 4M floats, `f32x4` is about 2.7x faster than the
scalar Soarer loop.

Other OpenGL functions, or Vulkan/Metal wrappers, can be declared the same way with a
`foreign` block.

## The demos

| Demo | What it shows |
|---|---|
| `bounce.soar` | the smallest windowed program |
| `window_input.soar` | keyboard and mouse input, text, shapes |
| `comet_garden.soar` | a complete original arcade game: thrust physics, collisions, particles, scoring, game over and restart; `COMET_BOT=1` lets an autopilot play |
| `render3d.soar` | a software 3D pipeline in Soarer: model/view/projection matrices, back-face culling, flat lighting, depth sorting, drawn through `draw_triangles` |
| `ecs_swarm.soar` | 20k entities in an ECS with parallel physics; prints timing |
| `allocators.soar` | arena vs pool vs reference-counted allocation |
| `gpu_interop.soar` | OpenGL rendering with zero-copy vertex upload and GPU read-back |
| `scene_picking.soar` | 400 moving bodies from `mesh` shapes: transforms, a `SpatialGrid` finding the ones that touch, frustum culling, and mouse picking against bounding boxes then triangles |
| `character_walk.soar` | a capsule character controller: WASD and Space through stairs, a ramp, a ledge, a sliding platform and crates, with a following camera |
| `physics_playground.soar` | crate towers knocked down (they tumble, then sleep) by a wrecking ball on a chain of capsules and by balls fired from a turret built as a scene graph that aims at the mouse; capsule logs and a gate on a motor-driven hinge; physics at a fixed 120 steps per second |
| `gpu_particles.soar` | 100k particles simulated with `f32x4` SIMD vectors, drawn by OpenGL straight from the simulation's list; checked against a scalar version |

```bash
soarer run --release examples/games/comet_garden.soar
```
