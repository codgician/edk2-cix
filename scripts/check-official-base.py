#!/usr/bin/env python3
"""Check that the firmware is based on the latest official Radxa release.

    check-official-base.py [--rev REV] [--release TAG] [--ledger FILE]
                           [--repo SUBMODULE=PATH ...]
                           [--offline --official wrapper=SHA [--official SUBMODULE=SHA ...]]
                           [--image cix_flash_all.bin (--official-deb DEB|release | --official-image BIN)]
                           [--image-only]

The official release is the latest published, non-prerelease release of
radxa-pkg/edk2-cix (GitHub releases API; `git ls-remote --tags` as fallback).
Its tag and the commits its tree pins for src/edk2, src/edk2-platforms and
src/edk2-non-osi are fetched into refs/official-base/ of the repositories
checked out under the wrapper. The check then requires of REV (default HEAD):

- the release tag commit is an ancestor of REV;
- the official src/edk2-platforms and src/edk2-non-osi pins are ancestors of
  (or equal to) ours;
- src/edk2 is a tianocore fork: ours contains the newest tianocore
  edk2-stable* tag the official pin contains, and every commit reachable from
  the official pin but from no edk2-stable* tag has an entry in
  .github/upstream/edk2-vendor-ledger.json (read from REV) with disposition
  taken, equivalent or declined and a reason.

With --image, every flash-header entry of our cix_flash_all.bin except
bootloader3 (type 7) must match the official release's image byte for byte.
Build stamps (timestamp and checksum of TZCF/PMCF config blocks) are ignored;
FIP payloads that differ only in X.509 certificates fail with their own
message naming the certificates. Our bootloader3 must not overlap the OP-TEE secure
storage configured by the image's own trustzone_config (the rule of
src/scripts/check-flash-layout.sh). --image-only runs only this comparison,
without git, so it can gate flashing on the board.

--offline uses no network: the official wrapper commit (and optionally the
submodule pins, which default to the gitlinks of that commit) come from
--official, and tianocore tags from local refs/tags/edk2-stable*.

Exit status: 0 when every check passes, 1 otherwise.
"""
import argparse
import io
import json
import os
import re
import struct
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import uuid

OFFICIAL_URL = "https://github.com/radxa-pkg/edk2-cix.git"
OFFICIAL_API = "https://api.github.com/repos/radxa-pkg/edk2-cix"
OFFICIAL_DOWNLOAD = "https://github.com/radxa-pkg/edk2-cix/releases/download"
TIANOCORE_URL = "https://github.com/tianocore/edk2.git"
SUBMODULES = ("src/edk2", "src/edk2-platforms", "src/edk2-non-osi")
REFS = "refs/official-base"
LEDGER = ".github/upstream/edk2-vendor-ledger.json"
DISPOSITIONS = ("taken", "equivalent", "declined")
DEB_IMAGE = "usr/share/edk2/radxa/orion-o6/cix_flash_all.bin"

# CIX firmware header in cix_flash_all.bin (see src/scripts/check-flash-layout.sh).
HEADER = 0x100000
HEADER_MAGIC = 0x55AA55AA
BOOTLOADER3 = 7
TRUSTZONE_CONFIG = 9
IMAGE_NAMES = {
    1: "bootloader1",
    2: "bootloader2",
    3: "memory_config",
    4: "csu_pm_config",
    6: "se_config",
    7: "bootloader3",
    8: "sfh_fw",
    9: "trustzone_config",
    100: "reserved",
}
# Config blocks generated at build time: version, timestamp, length,
# signature, two checksum words, then the data.
STAMPED = (b"TZCF", b"PMCF")
# The shipped OP-TEE NOR file system owns at least 2 MiB from secure_storage_addr.
SECURE_STORAGE_MIN = 0x200000
FIP_MAGIC = 0xAA640001


class CheckError(Exception):
    pass


class Report:
    def __init__(self):
        self.failed = False

    def line(self, kind, scope, message):
        print(f"{kind:<5} {scope}: {message}", flush=True)

    def ok(self, scope, message):
        self.line("ok", scope, message)

    def fail(self, scope, message):
        self.failed = True
        self.line("FAIL", scope, message)

    def note(self, scope, message):
        self.line("note", scope, message)


def git(repo, *args):
    result = subprocess.run(["git", "-C", repo, *args], check=False, capture_output=True, text=True)
    if result.returncode:
        detail = result.stderr.strip().splitlines()
        raise CheckError(f"git {args[0]} failed in {repo}: {detail[-1] if detail else result.returncode}")
    return result.stdout.strip()


def has_commit(repo, rev):
    return subprocess.run(["git", "-C", repo, "cat-file", "-e", f"{rev}^{{commit}}"],
                          check=False, capture_output=True).returncode == 0


def is_ancestor(repo, ancestor, rev):
    status = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", ancestor, rev],
                            check=False, capture_output=True).returncode
    if status > 1:
        raise CheckError(f"cannot compare {ancestor[:12]} with {rev[:12]} in {repo}")
    return status == 0


def open_repo(path):
    """Return the repository at path, refusing a parent repository or a shallow clone."""
    if not os.path.isdir(path):
        raise CheckError(f"{path} is not checked out")
    top = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                         check=False, capture_output=True, text=True)
    if top.returncode or os.path.realpath(top.stdout.strip()) != os.path.realpath(path):
        raise CheckError(f"{path} is not a checked-out submodule")
    if git(path, "rev-parse", "--is-shallow-repository") == "true":
        raise CheckError(f"{path} is a shallow clone; check out with full history")
    return path


def ensure_commit(repo, rev, url, ref):
    if has_commit(repo, rev):
        return
    if url is None:
        raise CheckError(f"commit {rev[:12]} is not in {repo} (offline)")
    git(repo, "fetch", "--no-tags", "--quiet", url, f"+{rev}:{REFS}/{ref}")


def api(path):
    request = urllib.request.Request(OFFICIAL_API + path, headers={"Accept": "application/vnd.github+json"})
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def version_key(name):
    return tuple(int(part) for part in re.findall(r"\d+", name))


def latest_release(report, use_git=True):
    try:
        release = api("/releases/latest")
        if not release["draft"] and not release["prerelease"]:
            return release["tag_name"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
        if not use_git:
            raise CheckError(f"GitHub releases API unavailable ({error}); pass --release TAG") from None
        report.note("release", f"GitHub releases API unavailable ({error}); using the highest version tag")
    tags = []
    for line in git(".", "ls-remote", "--tags", "--refs", OFFICIAL_URL).splitlines():
        name = line.split("\t")[1].removeprefix("refs/tags/")
        if re.fullmatch(r"\d+(\.\d+)*", name):
            tags.append(name)
    if not tags:
        raise CheckError(f"no release tags at {OFFICIAL_URL}")
    return max(tags, key=version_key)


def load_ledger(root, rev, path):
    try:
        text = read_file(path).decode() if path else git(root, "show", f"{rev}:{LEDGER}")
        commits = json.loads(text)["commits"]
    except (OSError, ValueError, KeyError) as error:
        raise CheckError(f"cannot read {path or LEDGER}: {error}") from None
    return commits


def check_edk2(repo, ours, theirs, label, ledger, offline, report):
    scope = "src/edk2"
    if not offline:
        git(repo, "fetch", "--no-tags", "--quiet", TIANOCORE_URL,
            f"+refs/tags/edk2-stable*:{REFS}/tianocore/edk2-stable*")
    tags = {}
    for line in git(repo, "for-each-ref", "--format=%(refname:lstrip=-1) %(objectname) %(*objectname)",
                    "refs/tags/edk2-stable*", f"{REFS}/tianocore").splitlines():
        name, target, peeled = (line.split() + [""])[:3]
        tags[name] = peeled or target
    if not tags:
        raise CheckError(f"no tianocore edk2-stable* tags in {repo}")

    bases = [name for name, commit in tags.items() if is_ancestor(repo, commit, theirs)]
    if bases:
        base = max(bases, key=version_key)
        if is_ancestor(repo, tags[base], ours):
            report.ok(scope, f"{ours[:12]} contains {base}, the tianocore base of official {label} pin {theirs[:12]}")
        else:
            report.fail(scope, f"{ours[:12]} does not contain {base}, the tianocore base of official {label} pin {theirs[:12]}")

    vendor = {}
    log = git(repo, "log", "--format=%H %s", theirs, "--not", *sorted(set(tags.values())))
    for line in log.splitlines():
        commit, _, subject = line.partition(" ")
        vendor[commit] = subject

    entries = {}
    for entry in ledger:
        commit = entry.get("commit", "")
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            report.fail("ledger", f"entry {commit or entry!r}: commit must be a full SHA-1")
            continue
        entries[commit] = entry
        disposition = entry.get("disposition")
        if disposition not in DISPOSITIONS:
            report.fail("ledger", f"{commit[:12]} \"{entry.get('subject', '')}\" is '{disposition}'; "
                        f"classify it as {', '.join(DISPOSITIONS)}")
        elif not entry.get("reason", "").strip():
            report.fail("ledger", f"{commit[:12]} \"{entry.get('subject', '')}\" has no reason")
        if commit not in vendor:
            report.note("ledger", f"{commit[:12]} is not a vendor commit of official {label} pin {theirs[:12]}")

    missing = [commit for commit in vendor if commit not in entries]
    for commit in missing:
        report.fail(scope, f"vendor commit {commit[:12]} \"{vendor[commit]}\" of official {label} pin "
                    f"{theirs[:12]} has no entry in {LEDGER}")
    if not missing:
        report.ok(scope, f"all {len(vendor)} vendor commits of official {label} pin {theirs[:12]} are in the ledger")


def check_history(args, root, tag, report):
    official = dict(args.official)
    repos = dict(args.repo)
    rev = git(root, "rev-parse", "--verify", f"{args.rev}^{{commit}}")
    if args.offline:
        if "wrapper" not in official:
            raise CheckError("--offline needs --official wrapper=SHA")
        wrapper = official["wrapper"]
        if not has_commit(root, wrapper):
            raise CheckError(f"official wrapper commit {wrapper[:12]} is not in {root}")
        wrapper = git(root, "rev-parse", f"{wrapper}^{{commit}}")
    else:
        git(root, "fetch", "--no-tags", "--quiet", OFFICIAL_URL, f"+refs/tags/{tag}:{REFS}/release")
        wrapper = git(root, "rev-parse", f"{REFS}/release^{{commit}}")
    label = tag or wrapper[:12]

    if is_ancestor(root, wrapper, rev):
        report.ok("wrapper", f"{rev[:12]} contains official release {label} ({wrapper[:12]})")
    else:
        report.fail("wrapper", f"{rev[:12]} does not contain official release {label} ({wrapper[:12]}); merge it")

    for sub in SUBMODULES:
        try:
            theirs = official.get(sub) or git(root, "rev-parse", f"{wrapper}:{sub}")
            ours = git(root, "rev-parse", f"{rev}:{sub}")
            repo = open_repo(repos.get(sub) or os.path.join(root, sub))
            urls = (None, None) if args.offline else (
                git(root, "config", "--blob", f"{rev}:.gitmodules", f"submodule.{sub}.url"),
                git(root, "config", "--blob", f"{wrapper}:.gitmodules", f"submodule.{sub}.url"))
            ensure_commit(repo, ours, urls[0], "ours")
            ensure_commit(repo, theirs, urls[1], "official")
            if sub == "src/edk2":
                check_edk2(repo, ours, theirs, label, load_ledger(root, rev, args.ledger), args.offline, report)
            elif is_ancestor(repo, theirs, ours):
                report.ok(sub, f"{ours[:12]} contains official {label} pin {theirs[:12]}")
            else:
                report.fail(sub, f"{ours[:12]} does not contain official {label} pin {theirs[:12]}; "
                            "merge the official branch up to it")
        except CheckError as error:
            report.fail(sub, str(error))


def deb_member(data, name):
    if data[:8] != b"!<arch>\n":
        raise CheckError("official package is not a Debian archive")
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset:offset + 60]
        member, size = header[:16].decode().strip().rstrip("/"), int(header[48:58])
        offset += 60
        if member.startswith("data.tar"):
            try:
                with tarfile.open(fileobj=io.BytesIO(data[offset:offset + size])) as tar:
                    for info in tar:
                        if info.isfile() and info.name.removeprefix("./") == name:
                            return tar.extractfile(info).read()
            except tarfile.TarError as error:
                raise CheckError(f"cannot read {member}: {error}") from None
            raise CheckError(f"official package has no {name}")
        offset += size + size % 2
    raise CheckError("official package has no data.tar member")


def release_deb(tag):
    url = f"{OFFICIAL_DOWNLOAD}/{tag}/edk2-cix_{tag}_all.deb"
    try:
        assets = api(f"/releases/tags/{tag}")["assets"]
        url = next((asset["browser_download_url"] for asset in assets if asset["name"].endswith(".deb")), url)
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        pass
    try:
        with urllib.request.urlopen(url, timeout=300) as response:
            return response.read()
    except (urllib.error.URLError, OSError) as error:
        raise CheckError(f"cannot download {url}: {error}") from None


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def flash_entries(data, label):
    if len(data) < HEADER + 16 or u32(data, HEADER) != HEADER_MAGIC:
        raise CheckError(f"{label} has no firmware header at {HEADER:#x}")
    entries = {}
    for index in range(u32(data, HEADER + 8)):
        kind, base, length, flags = struct.unpack_from("<4I", data, HEADER + 16 + 16 * index)
        if base + length > len(data):
            raise CheckError(f"{label}: type {kind} at {base:#x}+{length:#x} runs past the image")
        entries[kind] = (base, length, flags)
    return entries


def unstamped(payload):
    """Payload with its build timestamp and checksum cleared, if it is a valid stamped config block."""
    if len(payload) < 24 or payload[12:16] not in STAMPED:
        return None
    length = u32(payload, 8)
    if length % 4 or not 24 <= length <= len(payload):
        return None
    block = bytearray(payload)
    expected = bytes(block[16:24])
    block[16:24] = bytes(8)
    cka = ckb = 0
    for (word,) in struct.iter_unpack("<I", block[:length]):
        cka = (cka + word) & 0xFFFFFFFF
        ckb = (ckb + cka) & 0xFFFFFFFF
    if struct.pack("<II", cka, ckb) != expected:
        return None
    block[4:8] = bytes(4)
    return bytes(block)


def fip_entries(payload):
    if len(payload) < 16 or u32(payload, 0) != FIP_MAGIC:
        return None
    entries = {}
    for offset in range(16, len(payload) - 39, 40):
        key = payload[offset:offset + 16]
        if key == bytes(16):
            return entries
        start, size = struct.unpack_from("<QQ", payload, offset + 16)
        if start + size > len(payload):
            return None
        entries[str(uuid.UUID(bytes=key))] = payload[start:start + size]
    return None


def is_certificate(blob):
    return len(blob) >= 4 and blob[:2] == b"\x30\x82" and 4 + int.from_bytes(blob[2:4], "big") <= len(blob)


def check_secure_storage(data, entries, report):
    scope = "image"
    if TRUSTZONE_CONFIG not in entries or BOOTLOADER3 not in entries:
        report.fail(scope, "image has no trustzone_config (type 9) or bootloader3 (type 7) entry")
        return
    tz = entries[TRUSTZONE_CONFIG][0]
    if data[tz + 12:tz + 16] != b"TZCF":
        report.fail(scope, f"type 9 (trustzone_config) at {tz:#x} has no TZCF table")
        return
    if data[tz + 27] != 1:
        report.note(scope, "secure NOR storage disabled in trustzone_config; no layout constraint")
        return
    secure_base, secure_size = struct.unpack_from("<II", data, tz + 28)
    secure_end = secure_base + max(secure_size, SECURE_STORAGE_MIN)
    base, length, _ = entries[BOOTLOADER3]
    # Flash writes erase whole 4 KiB sectors.
    end = (base + length + 0xFFF) & ~0xFFF
    if base < secure_end and end > secure_base:
        report.fail(scope, f"type 7 (bootloader3) at {base:#x}..{end:#x} overlaps secure storage "
                    f"{secure_base:#x}..{secure_end:#x}")
    else:
        report.ok(scope, f"type 7 (bootloader3) at {base:#x}..{end:#x} is clear of secure storage "
                  f"{secure_base:#x}..{secure_end:#x}")


def compare_images(ours, theirs, label, report):
    scope = "image"
    mine, official = flash_entries(ours, "image"), flash_entries(theirs, f"official {label} image")
    check_secure_storage(ours, mine, report)
    if ours[HEADER:HEADER + 16] != theirs[HEADER:HEADER + 16]:
        report.fail(scope, f"firmware header fields differ from official {label}")
    for kind in sorted(mine.keys() | official.keys()):
        name = f"type {kind} ({IMAGE_NAMES.get(kind, 'unknown')})"
        if kind == BOOTLOADER3:
            placement = [f"{side} at {entries[kind][0]:#x}+{entries[kind][1]:#x}"
                         for side, entries in (("ours", mine), (f"official {label}", official)) if kind in entries]
            report.note(scope, f"{name} is ours; not compared ({', '.join(placement)})")
            continue
        if kind not in mine or kind not in official:
            report.fail(scope, f"{name} is only in {'ours' if kind in mine else f'official {label}'}")
            continue
        if mine[kind] != official[kind]:
            base, length, flags = mine[kind]
            obase, olength, oflags = official[kind]
            report.fail(scope, f"{name} at {base:#x}+{length:#x} flags {flags:#x}, "
                        f"official {label} at {obase:#x}+{olength:#x} flags {oflags:#x}")
            continue
        base, length, _ = mine[kind]
        a, b = ours[base:base + length], theirs[base:base + length]
        if a == b:
            report.ok(scope, f"{name} at {base:#x}+{length:#x} matches official {label}")
            continue
        stripped = unstamped(a)
        if stripped is not None and stripped == unstamped(b):
            report.ok(scope, f"{name} at {base:#x}+{length:#x} matches official {label} apart from its build stamp")
            continue
        fa, fb = fip_entries(a), fip_entries(b)
        if fa is not None and fb is not None and fa.keys() == fb.keys():
            changed = sorted(key for key in fa if fa[key] != fb[key])
            if changed and all(is_certificate(fa[key]) and is_certificate(fb[key]) for key in changed):
                report.fail(scope, f"{name} at {base:#x}+{length:#x} differs from official {label} "
                            f"only in certificates {', '.join(changed)}")
                continue
        diff = [offset for offset in range(length) if a[offset] != b[offset]]
        report.fail(scope, f"{name} payload differs from official {label} in {len(diff)} bytes, "
                    f"first at {base + diff[0]:#x}")


def read_file(path):
    with open(path, "rb") as file:
        return file.read()


def check_image(args, tag, report):
    ours = read_file(args.image)
    if args.official_image:
        label, theirs = args.official_image, read_file(args.official_image)
    else:
        deb = release_deb(tag) if args.official_deb == "release" else read_file(args.official_deb)
        label, theirs = tag or args.official_deb, deb_member(deb, DEB_IMAGE)
    compare_images(ours, theirs, label, report)


def pair(text):
    name, sep, value = text.partition("=")
    if not sep or not value:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {text!r}")
    return name, value


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rev", default="HEAD", help="wrapper revision to check (default HEAD)")
    parser.add_argument("--release", help="official release tag (default: latest published release)")
    parser.add_argument("--ledger", help=f"vendor edk2 ledger (default: {LEDGER} at REV)")
    parser.add_argument("--repo", type=pair, action="append", default=[], metavar="SUBMODULE=PATH",
                        help="repository of a submodule (default: its path under the wrapper)")
    parser.add_argument("--offline", action="store_true", help="use no network; needs --official wrapper=SHA")
    parser.add_argument("--official", type=pair, action="append", default=[], metavar="NAME=SHA",
                        help="official pin for wrapper or a submodule path (offline tests)")
    parser.add_argument("--image", help="our cix_flash_all.bin")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--official-deb", metavar="DEB|release",
                       help="official edk2-cix .deb, or 'release' to download the official release's")
    group.add_argument("--official-image", metavar="BIN", help="official cix_flash_all.bin")
    parser.add_argument("--image-only", action="store_true",
                        help="run only the image comparison, without git (gates flashing)")
    args = parser.parse_args()

    names = {"wrapper", *SUBMODULES}
    for name, _ in args.official + args.repo:
        if name not in names:
            parser.error(f"unknown name {name!r}; expected one of {', '.join(sorted(names))}")
    if args.image and not (args.official_deb or args.official_image):
        parser.error("--image needs --official-deb or --official-image")
    if args.image_only and not args.image:
        parser.error("--image-only needs --image")
    if args.offline and args.official_deb == "release":
        parser.error("--official-deb release needs the network")

    report = Report()
    tag = args.release
    try:
        needs_tag = not args.image_only and not args.offline or args.official_deb == "release"
        if needs_tag and not tag:
            tag = latest_release(report, use_git=not args.image_only)
            report.note("release", f"latest official release is {tag}")
    except CheckError as error:
        report.fail("release", str(error))
        return 1
    if not args.image_only:
        try:
            check_history(args, git(".", "rev-parse", "--show-toplevel"), tag, report)
        except CheckError as error:
            report.fail("wrapper", str(error))
    if args.image:
        try:
            check_image(args, tag, report)
        except (CheckError, OSError) as error:
            report.fail("image", str(error))
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
