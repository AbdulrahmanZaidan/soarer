# Getting started

## Install

You need:

- macOS (Apple silicon or Intel), Linux or Windows (x86_64 or arm64).
- clang. On macOS it comes with the Xcode command-line tools: `xcode-select --install`.
  On Debian or Ubuntu: `sudo apt-get install clang`. On Windows: `winget install
  LLVM.LLVM`, and the Visual Studio Build Tools for the C libraries: `winget install
  Microsoft.VisualStudio.2022.BuildTools` (choose "Desktop development with C++").
- SDL2, only for windowed programs: `brew install sdl2`, or `sudo apt-get install libsdl2-dev`
  (add `libgl-dev` for the OpenGL demos).

Then install a release:

```bash
curl -fsSL https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.sh | sh
```

It puts Soarer in `~/.soarer` and prints the line that adds it to your `PATH`. On
Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/AbdulrahmanZaidan/soarer/master/install.ps1 | iex"
```

which installs it in `%LOCALAPPDATA%\Soarer` and adds it to your user `PATH`. Or build
it from source: clone the repository, run `bootstrap/build.sh` (clang only, no Python) and
put the repository's `bin` folder on your `PATH`.

```bash
soarer --version
```

Every change is tested on macOS (Apple silicon, and x86_64 through Rosetta), on Linux
x86_64 and arm64, and on Windows x86_64 and arm64 (GitHub's runners). See
[Platforms](tooling.md#platforms-and-cross-compiling).

## Your first program

Create `hello.soar`:

```soarer
show "Hello World"
ask "What is your name?" into name
show "Nice to meet you, $name!"
```

```bash
soarer run hello.soar
```

`soarer build hello.soar` produces a native executable `hello` that runs without Soarer
installed.

## A tour in ten small steps

```soarer
-- 1. variables and constants
fixed TAX = 0.2
price = 50.0
show "total: ${price * (1.0 + TAX)}"

-- 2. decisions
when price > 40.0
    show "expensive"
otherwise
    show "cheap"
end

-- 3. loops
loop i from 1 to 3
    show "round $i"
end

-- 4. lists
scores = [72, 95, 88]
scores.push(60)
each s in scores
    when s >= 90 => show "excellent: $s"
end

-- 5. tasks (functions)
task average(xs: [int]) -> float
    give sum(xs) / (xs.len as float)
end
show average(scores)

-- 6. objects
object Pet
    name: str
    hunger: int = 5
    task feed()
        hunger = max(0, hunger - 2)
    end
end
cat = Pet("Mochi")
cat.feed()
show "${cat.name} hunger: ${cat.hunger}"

-- 7. missing values
task first_long(words: [str]) -> str?
    each w in words
        when w.len > 5 => give w
    end
    give empty
end
show first_long(["hi", "elephant"]) ?? "none"

-- 8. errors
attempt
    n = "12x".toInt()
    show n
recover e
    show "not a number: ${e.message}"
end

-- 9. pattern matching
show match scores.len
    0 => "no scores"
    1..3 => "a few scores"
    default => "many scores"
end

-- 10. parallel work
squares: [int] = [0, 0, 0, 0]
parallel each i, v in squares
    squares[i] = i * i
end
show squares
```

## When something goes wrong

Soarer's error messages point at the exact place and usually suggest a fix:

```text
error: unknown name `scoer`
 --> game.soar:5:6
  |
5 | show scoer
  |      ^^^^^
  help: did you mean `score`?
```

Run-time bugs such as an index past the end of a list stop the program with a *panic*
that shows where it happened and the chain of calls that led there.

## Next steps

- Create a project: `soarer new mygame` (see [tooling](tooling.md)).
- Read the [language reference](reference.md) and the [keyword list](keywords.md).
- Make a game: [game development](gamedev.md).
