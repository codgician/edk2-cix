#!/usr/bin/env python3
"""Compare two firmware builds of scripts/firmware.nix, module by module.

    fvdiff.py [--report CHECKLIST] <base-build> <head-build>

Reports the FV file set and order, DEPEX changes, modules whose code changed
beyond the per-build stack cookie (the 8 bytes of __stack_chk_guard found
through the link map), FFS payloads that changed outside the module images
(AML and other raw sections, prebuilt files), PCR0 and the FVMAIN_COMPACT free
space. --report prints a pull-request comment instead: the comparison and the
hardware checks of .github/pr-gate/checklist.json for the changed modules.
Exit status 1 when the file set, order or a DEPEX changed.
"""
import argparse
import fnmatch
import json
import os
import re
import struct
import sys
import uuid

DEPEX_OPS = {0: "BEFORE", 1: "AFTER", 2: "PUSH", 3: "AND", 4: "OR", 5: "NOT", 6: "TRUE", 7: "FALSE", 8: "END", 9: "SOR"}
FIRMWARE = "share/edk2/radxa/orion-o6"


def read(root, *path, mode="r"):
    with open(os.path.join(root, *path), mode, **({} if "b" in mode else {"errors": "replace"})) as f:
        return f.read()


def guid_names(root):
    lines = (line.split() for line in read(root, "fv", "Guid.xref").splitlines())
    return {p[0].upper(): p[1] for p in lines if len(p) >= 2 and re.fullmatch(r"[0-9A-Fa-f-]{36}", p[0])}


def cookie_offset(root, module, image):
    """File offset of __stack_chk_guard; False if the map shows none, None without a map."""
    path = os.path.join(root, "maps", module.removesuffix(".efi") + ".map")
    if not os.path.exists(path):
        return None
    match = re.search(r"^\s+0x([0-9a-f]+)\s+__stack_chk_guard$", read(path), re.MULTILINE)
    if not match:
        return False
    rva = int(match.group(1), 16)
    pe = struct.unpack_from("<I", image, 0x3C)[0]
    table = pe + 24 + struct.unpack_from("<H", image, pe + 20)[0]
    for i in range(struct.unpack_from("<H", image, pe + 6)[0]):
        vsize, va, rawsize, raw = struct.unpack_from("<IIII", image, table + 40 * i + 8)
        if va <= rva < va + min(vsize, rawsize):
            return raw + rva - va
    return None


def parse_fv(root):
    """FFS files in order: name -> (body, depex, raw sections other than PE/TE/UI/version)."""
    data = read(root, FIRMWARE, "FVMAIN.Fv", mode="rb")
    length, ext = struct.unpack_from("<Q", data, 0x20)[0], struct.unpack_from("<H", data, 0x34)[0]
    off = (ext + struct.unpack_from("<I", data, ext + 16)[0] + 7) & ~7
    files = {}
    while off + 24 <= length and data[off:off + 24] != b"\xff" * 24:
        size = int.from_bytes(data[off + 20:off + 23], "little")
        depex, other = None, b""
        sec = off + 24
        while data[off + 18] != 0xF0 and sec + 4 <= off + size:
            ssize = int.from_bytes(data[sec:sec + 3], "little")
            if ssize < 4:
                break
            if data[sec + 3] == 0x13:
                depex = data[sec + 4:sec + ssize]
            elif data[sec + 3] not in (0x10, 0x12, 0x14, 0x15):
                other += data[sec + 3:sec + ssize]
            sec = (sec + ssize + 3) & ~3
        if data[off + 18] != 0xF0:
            files[str(uuid.UUID(bytes_le=data[off:off + 16])).upper()] = (data[off + 24:off + size], depex, other)
        off = (off + size + 7) & ~7
    return files


def decode_depex(raw, names):
    if raw is None:
        return "none"
    out, i = [], 0
    while i < len(raw):
        if raw[i] in (0, 1, 2):
            guid = str(uuid.UUID(bytes_le=raw[i + 1:i + 17])).upper()
            out.append(f"{DEPEX_OPS[raw[i]]} {names.get(guid, guid)}")
            i += 17
        else:
            out.append(DEPEX_OPS.get(raw[i], hex(raw[i])))
            i += 1
    return " ".join(out)


def ndiff(x, y):
    return sum(p != q for p, q in zip(x, y)) + abs(len(x) - len(y))


def build_info(root):
    text = read(root, "fv", "FVMAIN_COMPACT.Fv.txt")
    taken, total = (int(re.search(rf"EFI_FV_{k}_SIZE = (0x[0-9a-fA-F]+)", text).group(1), 16) for k in ("TAKEN", "TOTAL"))
    pcr0 = dict(line.split(":", 1) for line in read(root, FIRMWARE, "pcr0").split())
    return pcr0["sha256"], taken, total


def compare(a, b):
    """Text lines, changed module and file names, and whether the FV structure changed."""
    names = {**guid_names(a), **guid_names(b)}
    fa, fb = parse_fv(a), parse_fv(b)
    common_a, common_b = [g for g in fa if g in fb], [g for g in fb if g in fa]
    added, removed = [names.get(g, g) for g in fb if g not in fa], [names.get(g, g) for g in fa if g not in fb]
    lines = [f"FV files: {len(fa)} -> {len(fb)}; added {added or 'none'}; removed {removed or 'none'}; "
             + f"common order identical: {common_a == common_b}"]
    changed = set(added + removed)
    depex = [g for g in common_a if fa[g][1] != fb[g][1]]
    for g in depex:
        changed.add(names.get(g, g))
        lines += [f"DEPEX changed: {names.get(g, g)}", f"  A: {decode_depex(fa[g][1], names)}",
                  f"  B: {decode_depex(fb[g][1], names)}"]

    identical = cookie = 0
    details = []
    modules = sorted(set(os.listdir(os.path.join(a, "modules"))) | set(os.listdir(os.path.join(b, "modules"))))
    for name in modules:
        pa, pb = os.path.join(a, "modules", name), os.path.join(b, "modules", name)
        if not (os.path.exists(pa) and os.path.exists(pb)):
            details.append((name, "only in " + ("B" if os.path.exists(pb) else "A")))
            continue
        x, y = read(pa, mode="rb"), read(pb, mode="rb")
        ca, cb = cookie_offset(a, name, x), cookie_offset(b, name, y)
        if x == y:
            identical += 1
        elif len(x) == len(y) and ca and ca == cb and x[:ca] + x[ca + 8:] == y[:cb] + y[cb + 8:]:
            cookie += 1
        elif ca is False and cb is False:
            details.append((name, f"{ndiff(x, y)} bytes, size {len(x)} -> {len(y)} (no stack cookie)"))
        elif ca is None or cb is None:
            details.append((name, f"{ndiff(x, y)} bytes, no link map to rule out a code change"))
        else:
            details.append((name, f"{ndiff(x, y)} bytes, size {len(x)} -> {len(y)}"))
    lines.append(f"modules: {identical} identical, {cookie} differ only by the stack cookie, {len(details)} changed")
    lines += [f"  {name}: {detail}" for name, detail in details]
    changed |= {name.removesuffix(".efi") for name, _ in details}

    # Images are compared above; compare the other sections of every FFS, or
    # the whole file when no module image exists (prebuilt drivers, raw files).
    built = {m.removesuffix(".efi") for m in modules}
    for g in common_a:
        name = names.get(g, g)
        x, y = (fa[g][2], fb[g][2]) if name in built else (fa[g][0], fb[g][0])
        if x != y:
            changed.add(name)
            lines.append(f"  FFS {name} {'raw sections' if name in built else 'file'}: "
                         f"{ndiff(x, y)} bytes, size {len(x)} -> {len(y)}")
    info = []
    for label, root in (("A", a), ("B", b)):
        pcr0, taken, total = build_info(root)
        info.append(pcr0)
        lines.append(f"{label}: sha256:{pcr0} FVMAIN_COMPACT {taken:#x}/{total:#x} ({total - taken} bytes free)")
    # It cannot grow: the OP-TEE secure storage follows it in the flash.
    if total - taken < 0x8000:
        lines.append("WARNING: less than 32 KiB free in FVMAIN_COMPACT")
    return lines, changed, bool(added or removed or depex) or common_a != common_b, info


def report(lines, changed, pcr0, checklist):
    with open(checklist) as f:
        rules = json.load(f)
    out = ["## Firmware comparison", "", "Base and head built with `scripts/firmware.nix`, compared with "
           + "`scripts/fvdiff.py`:", "", "```", *lines, "```", "", "## Hardware checks after flashing the head build", ""]
    out += [f"- [ ] {check.format(pcr0_sha256=pcr0)}" for check in rules["always"]]
    matched = set()
    for rule in rules["rules"]:
        hits = {n for n in changed if any(fnmatch.fnmatchcase(n, p) for p in rule["match"])}
        if hits:
            matched |= hits
            out += [f"- [ ] {check} ({', '.join(sorted(hits))})" for check in rule["checks"]]
    if changed - matched:
        out.append(f"- [ ] Exercise what these changed modules do: {', '.join(sorted(changed - matched))}.")
    return "\n".join(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", metavar="CHECKLIST", help="print a pull-request comment")
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()
    lines, changed, failed, pcr0 = compare(args.base, args.head)
    print(report(lines, changed, pcr0[1], args.report) if args.report else "\n".join(lines))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
