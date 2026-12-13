# Standard library

| Module | Import | Contents |
|---|---|---|
| prelude | always available | `show`/`ask` helpers, `clock`, `random`, `random_int`, `seed_random`, `args`, `env`, `read_line`, `min`, `max`, `clamp`, `abs`, `sign`, `map`, `filter`, `reduce`, `any`, `all`, `count`, `find_first`, `sum`, `product`, `min_of`, `max_of`, `join`, `range_list`, `zip`, `enumerate`, `reversed`, `unique`, `sort`, `sorted`, `sort_by`, `search`, `Error`, `Mutex`, `Atomic` |
| math | `use math` | constants, trigonometry and other libm functions, vectors, quaternions, 4x4 matrices, colors, rectangles, boxes, rays and collision tests |
| fs | `use fs` | `read_file`, `write_file`, `append_file`, `read_lines` (lazy), `exists`, `is_dir`, `file_size`, `remove_file`, `make_dir`, `list_dir`, `join_path`, `base_name`, `extension` |
| window | `use window` | SDL2 window, keyboard and mouse input, 2D drawing, text, screenshots |
| gl | `use gl` | OpenGL window/context and OpenGL functions |
| ecs | `use ecs` | `World` with generational `Entity` handles, `Store<T>` component storage |
| memory | `use memory` | `Arena` and `Pool` allocators |

`mica docs` generates browsable API pages for all of them from their doc comments.

## Files

```mica
use fs

path = join_path(env("TMPDIR") ?? "/tmp", "mica-example.txt")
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
