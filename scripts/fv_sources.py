#!/usr/bin/env python3
"""Map the firmware volumes to the source directories compiled into them.

    fv_sources.py graph <firmware-store-path> [--graph FILE] [--manifest FILE]
    fv_sources.py check <graph> [--manifest FILE]

`graph` reads a build from scripts/firmware.nix: the FFS files named in
fv/FVMAIN.inf and fv/FVMAIN_COMPACT.inf, the link map of every module (which
names the libraries linked into it) and fv/build-dirs.txt (the build directory
of every module, which locates FFS files without a map such as ACPI tables).
A build without fv/build-dirs.txt is incomplete and refused.
Paths are relative to the package roots (edk2, edk2-platforms, edk2-non-osi),
the form upstream changes use. Prebuilt binaries have no source directory.

The full graph (per module: FV, own and library source directories) is a build
artifact. The committed manifest, .github/upstream/fv-sources.json, keeps only
the sorted directories and module names that upstream-watch matches against,
plus the sha256 of the canonical graph. Refresh it after a change to the FV
contents or the linked libraries:

    fv_sources.py graph <head-build> --manifest .github/upstream/fv-sources.json

`check` exits 1 when the manifest differs from the one the graph yields: its
directories, module names or digest.
"""
import argparse
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, ".github", "upstream", "fv-sources.json")
BUILD = re.compile(r"/Build/O6/RELEASE_GCC5/AARCH64/(\S+?)/[^/\s]+/(?:OUTPUT|DEBUG)/([^/\s()]+)\.(?:lib|dll)\b")
REFRESH = "scripts/fv_sources.py graph <head-build> --manifest .github/upstream/fv-sources.json"


def fv_files(root):
    files = {}
    for fv in ("FVMAIN", "FVMAIN_COMPACT"):
        for line in open(os.path.join(root, "fv", f"{fv}.inf")):
            match = re.search(r"/Ffs/[0-9A-Fa-f-]{36}([^/]+)/", line)
            if match and match.group(1) not in ("FVMAIN", "FVMAIN_COMPACT"):
                files.setdefault(match.group(1), fv)
    return files


def build_dirs(root):
    """Map a module or library base name to its source directory."""
    dirs = {}
    path = os.path.join(root, "fv", "build-dirs.txt")
    if not os.path.exists(path):
        sys.exit(f"{path} is missing: {root} is not a complete build. Build it with scripts/firmware.nix.")
    for line in open(path):
        source, _, base = line.strip().rpartition("/")
        if source:
            dirs.setdefault(base, set()).add(source)
    return dirs


def graph(root):
    dirs = build_dirs(root)
    modules = {}
    for name, fv in sorted(fv_files(root).items()):
        own, libraries = set(), set()
        map_path = os.path.join(root, "maps", f"{name}.map")
        if os.path.exists(map_path):
            for source, base in set(BUILD.findall(open(map_path, errors="replace").read())):
                (own if base == name else libraries).add(source)
        if not own:
            own = dirs.get(name, set())
        modules[name] = {
            "fv": fv,
            "module": sorted(own),
            "libraries": sorted(libraries - own),
        }
    union = sorted({d for m in modules.values() for d in m["module"] + m["libraries"]})
    return {"modules": modules, "dirs": union}


def digest(full):
    canonical = json.dumps(full, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def manifest(full):
    return {"dirs": full["dirs"], "modules": sorted(full["modules"]), "graph_sha256": digest(full)}


def load(path):
    with open(path) as data:
        return json.load(data)


def write(path, data):
    with open(path, "w") as out:
        json.dump(data, out, indent=1, sort_keys=True)
        out.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("graph")
    build.add_argument("build", help="firmware store path from scripts/firmware.nix")
    build.add_argument("--graph", help="write the full graph here")
    build.add_argument("--manifest", help="write the manifest here")
    check = sub.add_parser("check")
    check.add_argument("graph", help="full graph written by `graph --graph`")
    check.add_argument("--manifest", default=MANIFEST)
    args = parser.parse_args()
    if args.command == "graph":
        if not args.graph and not args.manifest:
            parser.error("graph: give --graph, --manifest or both")
        full = graph(args.build)
        if args.graph:
            write(args.graph, full)
        if args.manifest:
            write(args.manifest, manifest(full))
        return
    expected = load(args.manifest)
    actual = manifest(load(args.graph))
    if actual != expected:
        stale = ", ".join(key for key in sorted(actual.keys() | expected.keys()) if actual.get(key) != expected.get(key))
        sys.exit(f"{args.manifest} is stale ({stale} differ from the module graph's). Refresh it from the same "
                 f"build and commit the result:\n    {REFRESH}")
    print(f"{args.manifest} matches the module graph ({actual['graph_sha256']})")


if __name__ == "__main__":
    main()
