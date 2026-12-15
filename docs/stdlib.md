# Standard library

| Module | Import | Contents |
|---|---|---|
| prelude | always available | `show`/`ask` helpers, `clock`, `random`, `random_int`, `seed_random`, `args`, `env`, `read_line`, `min`, `max`, `clamp`, `abs`, `sign`, `map`, `filter`, `reduce`, `any`, `all`, `count`, `find_first`, `sum`, `product`, `min_of`, `max_of`, `join`, `range_list`, `zip`, `enumerate`, `reversed`, `unique`, `sort`, `sorted`, `sort_by`, `search`, `Error`, `Mutex`, `Atomic` |
| math | `use math` | constants, trigonometry and other libm functions, vectors, quaternions, 4x4 matrices with inverse, `Transform`, colors, rectangles, boxes, rays, planes, view frustums, picking rays and collision tests |
| mesh | `use mesh` | `Mesh` (vertices with normals and UVs, triangle indices), `mesh_cube`, `mesh_plane`, `mesh_sphere`, `mesh_capsule`, `parse_obj`, `load_obj`, smooth normals, transforms, bounds, ray picking |
| scene | `use scene` | `Node` scene graph: local transforms, children, weak parents, `flatten` to world matrices, `find`, `path`, `detach` |
| physics | `use physics` | `PhysicsWorld`, `Body` (turning spheres, boxes, capsules and convex hulls; static triangle meshes), `sphere_body`, `box_body`, `capsule_body`, `hull_body`, `convex_hull`, `mesh_body`, swept motion of fast bodies, contact points, impulses with restitution and friction, sleeping, ray casts, `Joint` (ball, hinge with limits and motor, distance, rope, spring), `Character` (a capsule controller: slides, steps, slopes, jumps, platforms, pushing) |
| spatial | `use spatial` | `SpatialGrid`: broad-phase collision over 3D boxes (`insert`, `remove`, `query`, `pairs`) |
| fs | `use fs` | `read_file`, `write_file`, `append_file`, `read_lines` (lazy), `exists`, `is_dir`, `file_size`, `remove_file`, `make_dir`, `list_dir`, `temp_dir`, `join_path`, `base_name`, `extension` |
| json | `use json` | `parse_json`, `to_json`, the `Json` value type (`get`, `at`, `size`, `members`, `text_or`, `number_or`, `bool_or`, `is_null`), `json_object`, `with_member` |
| net | `use net` | `connect`, `listen` (TCP `Connection` / `Listener`), `udp_open` (`UdpSocket`), `resolve`, `http_get`, `http_post`, `http_request` (HTTP/1.1, no TLS) |
| time | `use time` | `now`, `local_time`, `utc_time`, `time_of`, `DateTime`, `format_time`, `iso_time`, `format_duration`, `Stopwatch`, `FixedStep` (a fixed-rate game step), `is_leap_year`, `days_in_month` |
| window | `use window` | SDL2 window, keyboard and mouse input, 2D drawing, text, screenshots |
| gl | `use gl` | OpenGL window/context and OpenGL functions |
| ecs | `use ecs` | `World` with generational `Entity` handles, `Store<T>` component storage (a stale handle to a despawned entity never sees another entity's component) |
| memory | `use memory` | `Arena` and `Pool` allocators |
| process | `use process` | `run`, `output` (`Output`), `run_files` (input and output from files, time limit), `measure` (wall and CPU time, peak memory: `Measured`, `Usage`), `set_env`, `cpu_count`, `pid`, `cwd`, `exe_path`, `eprint`, `write_out`, `input_ended`, `read_in`, `is_terminal`, `host_os`, `host_arch`; POSIX processes and pipes: `fork`, `exit_now`, `wait_child` (with a time limit), `kill`, `pipe`, `fd_write`, `fd_read_line`, `fd_close`, `ignore_broken_pipes` |

`soarer docs` generates browsable API pages for all of them from their doc comments.

## Files

```soarer
use fs

path = join_path(temp_dir(), "soarer-example.txt")
write_file(path, "one\ntwo\n")
append_file(path, "three\n")
each line in read_lines(path)        -- lines are read one at a time
    show line.upper()
end
attempt
    show read_file("/no/such/file")
recover e
    show "could not read: ${e.message}"
end
remove_file(path)
```

Every `fs` task that touches the disk can fail; the error message includes the path and the
operating system's reason.

## JSON

```soarer
use json

doc = parse_json("""{"player": "ada", "scores": [12, 40, 7], "active": true}""")
show doc.get("player").text_or("?")
show doc.get("scores").size(), doc.get("scores").at(1).number_or(0.0)
show doc.get("missing").is_null()

saved = with_member(json_object(), "level", Json.Number(3.0))
show to_json(saved)

attempt
    parse_json("[1, 2,")
recover e
    show e.message                 -- includes the position of the problem
end
```

The parser follows the JSON standard (RFC 8259) strictly:
- Numbers must match the JSON grammar, so `01`, `1.` and `+1` are rejected.
- Control characters inside strings must be escaped.
- Only the standard escapes are accepted. `\uD83D\uDE00` surrogate pairs become one
  character; a lone surrogate is an error.
- Nesting deeper than 512 levels is an error, not a stack overflow.

`to_json` escapes every control character. It prints whole numbers up to 2^53 without a
fraction, and NaN and infinity as `null`, as JavaScript does.

`Json` is a `choices` type (`Null`, `Bool`, `Number`, `Text`, `Array`, `Object`), so it can
also be taken apart with `match`. Objects keep their members in the order they appeared;
`==` compares values structurally (member order included).

## Networking

```soarer
use net

task echo_once(server: Listener)
    client = server.accept()
    line = client.read_line()
    when line is empty => give
    client.send_line("echo: $line")
end

task demo()
    server = listen(0, "127.0.0.1")        -- port 0: the system picks a free port
    worker = spawn(task() => echo_once(server))
    conn = connect("127.0.0.1", server.port())
    conn.set_nodelay()                     -- send small messages right away
    conn.send_line("hello")
    show conn.read_line() ?? "(closed)"
    wait worker
end
demo()
```

- Calls block the task that makes them. Serve many connections by handing each one to
  `spawn`; poll without blocking with `ready(timeout)`.
- `read_line()` buffers input and gives `empty` when the other side has closed.
  `receive(limit)` gives whatever has arrived, and `receive_all()` reads until the
  connection closes.
- Sockets close when the last reference goes away, or explicitly with `close()`.
- UDP: `udp_open(port)` returns a `UdpSocket` with `send_to(host, port, data)` and
  `receive()`, which gives a `Datagram` with `data` and `sender`.
- `http_get` and `http_post` speak plain HTTP/1.1, including chunked responses. HTTPS
  needs TLS, which is not built in: that would add a large dependency. Call a TLS
  library through `foreign` if you need it.
- A failure (connection refused, timeout, unknown host) is an error you can `recover`.
  The message includes the OS reason, for example
  `cannot connect (127.0.0.1:1): Connection refused`.

## Time

```soarer
use time

t = time_of(DateTime(2024, 2, 29, 13, 5, 9), utc: true)
show iso_time(t)                                    -- 2024-02-29T13:05:09Z
show format_time(t, "%A %d %B %Y", utc: true)       -- Thursday 29 February 2024
d = utc_time(t)
show WEEKDAYS[d.weekday], d.yearday                 -- Thursday 60
show format_duration(185.0)                         -- 3 min 05 s

sw = Stopwatch()
wait 0.01
show sw.elapsed() >= 0.01
```

Times are `float` seconds since 1970 (UTC). Use `clock()` or a `Stopwatch` to measure
durations: they use the monotonic clock, which never jumps when the system time changes.
