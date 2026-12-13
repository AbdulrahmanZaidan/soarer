"""Projects and packages.

A project is a directory with a `soarer.toml` manifest:

    [package]
    name = "game"
    version = "0.1.0"
    entry = "src/main.soar"

    [dependencies]
    physics = { path = "../physics" }     # a local directory
    utils = "1.2.0"                         # from the package registry

The registry is a directory (default `~/.soarer/registry`, override with
SOARER_REGISTRY) holding `<name>/<version>/` package copies plus an index.
`soarer.lock` pins each dependency to an exact version and a SHA-256 of its files,
so builds are reproducible; `soarer update` refreshes it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

from .diagnostics import CompileError

MANIFEST = "soarer.toml"
LOCK = "soarer.lock"


def registry_dir():
    return os.environ.get("SOARER_REGISTRY") or os.path.join(os.path.expanduser("~"), ".soar", "registry")


def find_root(start="."):
    d = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(d, MANIFEST)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def load_manifest(root):
    path = os.path.join(root, MANIFEST)
    with open(path, "rb") as fh:
        try:
            data = tomllib.loads(fh.read().decode("utf-8"))
        except Exception as ex:
            raise CompileError(f"{path}: invalid manifest: {ex}")
    pkg = data.get("package", {})
    if "name" not in pkg:
        raise CompileError(f"{path}: [package] needs a `name`")
    pkg.setdefault("version", "0.1.0")
    pkg.setdefault("entry", "src/main.soar")
    data.setdefault("dependencies", {})
    return data


def write_manifest(root, data):
    lines = ["[package]"]
    for k, v in data["package"].items():
        lines.append(f"{k} = {json.dumps(v)}")
    lines += ["", "[dependencies]"]
    for name, spec in sorted(data["dependencies"].items()):
        if isinstance(spec, dict):
            inner = ", ".join(f"{k} = {json.dumps(v)}" for k, v in spec.items())
            lines.append(f"{name} = {{ {inner} }}")
        else:
            lines.append(f"{name} = {json.dumps(spec)}")
    with open(os.path.join(root, MANIFEST), "w") as fh:
        fh.write("\n".join(lines) + "\n")


def tree_hash(d):
    h = hashlib.sha256()
    for base, dirs, files in sorted(os.walk(d)):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for f in sorted(files):
            if f.endswith(".soar") or f == MANIFEST:
                p = os.path.join(base, f)
                h.update(os.path.relpath(p, d).encode())
                with open(p, "rb") as fh:
                    h.update(fh.read())
    return h.hexdigest()


def _vkey(v):
    return tuple(int(x) if x.isdigit() else x for x in re.split(r"[.\-]", v))


def registry_versions(name):
    d = os.path.join(registry_dir(), name)
    if not os.path.isdir(d):
        return []
    return sorted((v for v in os.listdir(d) if os.path.isdir(os.path.join(d, v))), key=_vkey)


def match_version(req, versions):
    """Requirement forms: "1.2.3" (exact or compatible ^), "^1.2", "~1.2", "*", ">=1.0"."""
    if req in ("*", ""):
        return versions[-1] if versions else None
    op = "^"
    if req[0] in "^~=" or req.startswith(">="):
        op = ">=" if req.startswith(">=") else req[0]
        req = req[2:] if op == ">=" else req[1:]
    want = _vkey(req)
    ok = []
    for v in versions:
        k = _vkey(v)
        if op == "=" and k == want:
            ok.append(v)
        elif op == ">=" and k >= want:
            ok.append(v)
        elif op == "~" and k[:2] == want[:2] and k >= want:
            ok.append(v)
        elif op == "^" and k[:1] == want[:1] and k >= want:
            ok.append(v)
    return ok[-1] if ok else None


def resolve_deps(root, update=False):
    """Resolve dependencies (transitively); returns {name: source_dir} and writes soarer.lock."""
    lock_path = os.path.join(root, LOCK)
    old = {}
    if os.path.exists(lock_path) and not update:
        with open(lock_path) as fh:
            old = {p["name"]: p for p in json.load(fh).get("package", [])}
    resolved, lock = {}, []

    def visit(r, data):
        for name, spec in data["dependencies"].items():
            if name in resolved:
                continue
            if isinstance(spec, dict) and "path" in spec:
                d = os.path.normpath(os.path.join(r, spec["path"]))
                if not os.path.isfile(os.path.join(d, MANIFEST)):
                    raise CompileError(f"dependency `{name}`: no {MANIFEST} in {d}")
                version = load_manifest(d)["package"]["version"]
                source = "path:" + os.path.relpath(d, root)
            else:
                req = spec if isinstance(spec, str) else spec.get("version", "*")
                locked = old.get(name)
                versions = registry_versions(name)
                if locked and locked["version"] in versions and match_version(req, [locked["version"]]):
                    version = locked["version"]
                else:
                    version = match_version(req, versions)
                if version is None:
                    raise CompileError(f"dependency `{name}` ({req}) is not in the registry at {registry_dir()}"
                                       f"\n  help: publish it with `soarer publish` from the package's directory")
                d = os.path.join(registry_dir(), name, version)
                source = "registry"
            digest = tree_hash(d)
            if name in old and old[name]["version"] == version and old[name]["sha256"] != digest and not update:
                raise CompileError(f"dependency `{name}` {version} changed since it was locked "
                                   f"(checksum mismatch); run `soarer update` if this is expected")
            resolved[name] = d
            lock.append({"name": name, "version": version, "source": source, "sha256": digest})
            visit(d, load_manifest(d))

    visit(root, load_manifest(root))
    with open(lock_path, "w") as fh:
        json.dump({"version": 1, "package": sorted(lock, key=lambda p: p["name"])}, fh, indent=2)
        fh.write("\n")
    return resolved


def search_paths(root):
    """Directories searched for `use name` in a project: the deps' src folders, keyed by name."""
    out = {}
    for name, d in resolve_deps(root).items():
        entry = load_manifest(d)["package"].get("lib", "src/lib.soar")
        out[name] = os.path.join(d, entry)
    return out


def new_project(path, name=None):
    if os.path.exists(path) and os.listdir(path):
        raise CompileError(f"`{path}` already exists and is not empty")
    name = name or os.path.basename(os.path.abspath(path))
    os.makedirs(os.path.join(path, "src"), exist_ok=True)
    os.makedirs(os.path.join(path, "tests"), exist_ok=True)
    write_manifest(path, {"package": {"name": name, "version": "0.1.0", "entry": "src/main.soar",
                                      "lib": "src/lib.soar"}, "dependencies": {}})
    with open(os.path.join(path, "src", "main.soar"), "w") as fh:
        fh.write(f'-- {name}: entry point\nuse lib\n\nshow greet("world")\n')
    with open(os.path.join(path, "src", "lib.soar"), "w") as fh:
        fh.write('-- Library code for this package (what other packages get with `use ' + name + '`).\n\n'
                 'task greet(who: str) -> str\n    give "Hello, $who!"\nend\n')
    with open(os.path.join(path, "tests", "greet_test.soar"), "w") as fh:
        fh.write('use "../src/lib.soar"\n\nassert(greet("Soarer") == "Hello, Soarer!", "greet works")\n')
    with open(os.path.join(path, ".gitignore"), "w") as fh:
        fh.write("/build/\n")
    return path


def publish(root):
    data = load_manifest(root)
    name, version = data["package"]["name"], data["package"]["version"]
    dest = os.path.join(registry_dir(), name, version)
    if os.path.exists(dest):
        raise CompileError(f"{name} {version} is already published; bump `version` in {MANIFEST}")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns(".*", "build", LOCK))
    index = os.path.join(registry_dir(), "index.json")
    idx = {}
    if os.path.exists(index):
        with open(index) as fh:
            idx = json.load(fh)
    idx.setdefault(name, [])
    idx[name].append({"version": version, "sha256": tree_hash(dest)})
    with open(index, "w") as fh:
        json.dump(idx, fh, indent=2)
    return dest
