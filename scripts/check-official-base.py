#!/usr/bin/env python3
"""Check that the firmware is built on the latest official Radxa release.

    check-official-base.py --release TAG [--rev REV]
    check-official-base.py --image-only --image OURS --official-image OFFICIAL

The first form fetches release TAG of radxa-pkg/edk2-cix and requires that REV
(default HEAD) contains it and that our src/edk2-platforms and src/edk2-non-osi
pins contain the release's. src/edk2 is a tianocore fork and is not compared.

The second form compares two cix_flash_all.bin: every byte outside bootloader3
(type 7) must equal the official image's, except the build stamp of a TZCF or
PMCF config block whose checksum is valid. Our bootloader3 must end before the
OP-TEE secure storage that the image's trustzone_config places (0x600000), and
the closed secure world must be the one the fTPM was validated with. Both forms
can be combined. Exit status 1 on any failure.
"""
import argparse
import hashlib
import struct
import subprocess
import sys

OFFICIAL_URL = "https://github.com/radxa-pkg/edk2-cix.git"
SUBMODULES = ("src/edk2-platforms", "src/edk2-non-osi")
HEADER = 0x100000
BOOTLOADER2, BOOTLOADER3, TRUSTZONE_CONFIG = 2, 7, 9
# TF-A and OP-TEE of releases 1.3.1 to 1.3.3. The QEMU test runs an upstream
# OP-TEE, so only the board can validate another one: run the TPM checks of
# .github/pr-gate/checklist.json on it before changing this value.
VALIDATED_BOOTLOADER2 = "e1f259b94a5ca36926d8520ecfcbe3acddc67c281a09058e0debf06d34a21385"
NAMES = {1: "bootloader1", 2: "bootloader2", 3: "memory_config", 4: "csu_pm_config", 6: "se_config",
         7: "bootloader3", 8: "sfh_fw", 9: "trustzone_config", 100: "reserved"}
failed = False


def report(ok, message):
    global failed
    failed |= not ok
    print(f"{'ok  ' if ok else 'FAIL'} {message}", flush=True)


def git(repo, *args, check=True):
    result = subprocess.run(["git", "-C", repo, *args], check=False, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"git {' '.join(args)} in {repo}: {result.stderr.strip()}")
    return result


def contains(repo, ours, theirs, url):
    if git(repo, "cat-file", "-e", f"{theirs}^{{commit}}", check=False).returncode:
        git(repo, "fetch", "--quiet", "--no-tags", url, theirs)
    result = git(repo, "merge-base", "--is-ancestor", theirs, ours, check=False)
    if result.returncode > 1:
        sys.exit(f"{repo}: {result.stderr.strip()} (submodules checked out?)")
    return result.returncode == 0


def check_history(rev, tag):
    git(".", "fetch", "--quiet", "--no-tags", OFFICIAL_URL, f"+refs/tags/{tag}:refs/official/{tag}")
    official = git(".", "rev-parse", f"refs/official/{tag}^{{commit}}").stdout.strip()
    ours = git(".", "rev-parse", f"{rev}^{{commit}}").stdout.strip()
    report(contains(".", ours, official, OFFICIAL_URL), f"wrapper {ours[:12]} contains official {tag}")
    for sub in SUBMODULES:
        mine = git(".", "rev-parse", f"{ours}:{sub}").stdout.strip()
        theirs = git(".", "rev-parse", f"{official}:{sub}").stdout.strip()
        url = git(".", "config", "--blob", f"{official}:.gitmodules", f"submodule.{sub}.url").stdout.strip()
        report(contains(sub, mine, theirs, url), f"{sub} {mine[:12]} contains official pin {theirs[:12]}")


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def entries(data, label):
    if len(data) != 8 << 20 or u32(data, HEADER) != 0x55AA55AA:
        sys.exit(f"{label}: not an 8 MiB image with a firmware header at {HEADER:#x}")
    table = {}
    for i in range(u32(data, HEADER + 8)):
        kind, base, length = struct.unpack_from("<3I", data, HEADER + 16 + 16 * i)
        table[kind] = (i, base, length)
    return table


def stamp_valid(block):
    """True for a TZCF/PMCF config block whose checksum covers its contents."""
    length = u32(block, 8) if len(block) >= 24 else 0
    if block[12:16] not in (b"TZCF", b"PMCF") or length % 4 or not 24 <= length <= len(block):
        return False
    words = bytearray(block[:length])
    words[16:24] = bytes(8)
    a = b = 0
    for (word,) in struct.iter_unpack("<I", words):
        a = (a + word) & 0xFFFFFFFF
        b = (b + a) & 0xFFFFFFFF
    return struct.pack("<II", a, b) == block[16:24]


def check_image(ours, theirs):
    mine, official = entries(ours, "image"), entries(theirs, "official image")
    a, b = bytearray(ours), bytearray(theirs)

    def ignore(start, end):
        a[start:end] = b[start:end] = bytes(end - start)

    if BOOTLOADER3 not in mine or BOOTLOADER3 not in official:
        sys.exit("an image has no bootloader3 (type 7) entry")
    index, base, length = mine[BOOTLOADER3]
    ignore(HEADER + 16 + 16 * index + 8, HEADER + 16 + 16 * index + 12)
    ignore(base, max(base + length, official[BOOTLOADER3][1] + official[BOOTLOADER3][2]))
    for kind, (_, start, size) in mine.items():
        block = ours[start:start + size]
        if kind != BOOTLOADER3 and stamp_valid(block) and stamp_valid(theirs[start:start + size]):
            ignore(start + 4, start + 8)
            ignore(start + 16, start + 24)
    for kind in sorted(mine.keys() | official.keys()):
        if kind == BOOTLOADER3:
            continue
        _, start, size = official.get(kind) or mine[kind]
        report(a[start:start + size] == b[start:start + size],
               f"type {kind} ({NAMES.get(kind, 'unknown')}) at {start:#x}+{size:#x} equals the official image")
    report(a == b, "every byte outside bootloader3 equals the official image")

    _, start, size = mine.get(BOOTLOADER2, (0, 0, 0))
    digest = hashlib.sha256(ours[start:start + size]).hexdigest()
    report(digest == VALIDATED_BOOTLOADER2, f"bootloader2 {digest[:16]} is the secure world the fTPM was validated with")

    tz = mine[TRUSTZONE_CONFIG][1] if TRUSTZONE_CONFIG in mine else 0
    if ours[tz + 12:tz + 16] != b"TZCF":
        report(False, "no TZCF trustzone_config (type 9)")
    elif ours[tz + 27] != 1:
        report(True, "secure NOR storage is disabled; bootloader3 has no upper bound")
    else:
        secure = u32(ours, tz + 28)
        # Flash writes erase whole 4 KiB sectors.
        end = (base + length + 0xFFF) & ~0xFFF
        report(end <= secure, f"bootloader3 {base:#x}..{end:#x} ends below OP-TEE secure storage at {secure:#x}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--release", help="official release tag, e.g. `gh release view -R radxa-pkg/edk2-cix`")
    parser.add_argument("--rev", default="HEAD")
    parser.add_argument("--image", help="our cix_flash_all.bin")
    parser.add_argument("--official-image", help="the official release's cix_flash_all.bin")
    parser.add_argument("--image-only", action="store_true", help="skip the git checks")
    args = parser.parse_args()
    if not args.image_only and not args.release:
        parser.error("--release is required unless --image-only")
    if bool(args.image) != bool(args.official_image) or args.image_only and not args.image:
        parser.error("--image and --official-image go together")
    if not args.image_only:
        check_history(args.rev, args.release)
    if args.image:
        with open(args.image, "rb") as ours, open(args.official_image, "rb") as theirs:
            check_image(ours.read(), theirs.read())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
