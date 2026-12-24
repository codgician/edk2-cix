# edk2-cix (codgician)

[![Firmware](https://github.com/codgician/edk2-cix/actions/workflows/firmware.yaml/badge.svg?branch=sky1)](https://github.com/codgician/edk2-cix/actions/workflows/firmware.yaml)

UEFI firmware for the Radxa Orion O6, built from Radxa's latest release with a
firmware TPM and measured boot. The rules it keeps are in
`.github/upstream/policy.md`. The default branch `sky1` pins `sky1` of
[codgician/edk2](https://github.com/codgician/edk2) (edk2-stable202502 with
backports and CIX's changes) and of
[codgician/edk2-platforms](https://github.com/codgician/edk2-platforms), and
Radxa's edk2-non-osi unchanged.

### Build

`scripts/firmware.nix` builds reproducibly from committed revisions, on AArch64 Linux:

```sh
git clone --recurse-submodules -b sky1 https://github.com/codgician/edk2-cix.git && cd edk2-cix
nix build --impure -f scripts/firmware.nix --argstr wrapper "$(git rev-parse HEAD)" \
  --argstr edk2 "$(git rev-parse HEAD:src/edk2)" --argstr platforms "$(git rev-parse HEAD:src/edk2-platforms)" \
  --argstr nonOsi "$(git rev-parse HEAD:src/edk2-non-osi)" firmware -o result
```

`result/share/edk2/radxa/orion-o6` holds the images and `pcr0`, the PCR0 a
healthy boot produces. CI builds the same and runs the host tests on every push
and pull request, and releases the images with checksums for `v*` tags. On pull
requests it compares base and head with `scripts/fvdiff.py` and lists the
hardware checks for the changed modules (`.github/pr-gate/checklist.json`).

Before flashing, check the image against the official release's: every region
but our UEFI (bootloader3) must be identical, and bootloader3 must end below
the OP-TEE secure storage at 0x600000. Flash `cix_flash_ota.bin` only with a
way back: an SPI programmer, or Radxa's image with `FlashUpdate.efi`.

```sh
scripts/check-official-base.py --image-only --image result/share/edk2/radxa/orion-o6/cix_flash_all.bin \
  --official-image <official>/usr/share/edk2/radxa/orion-o6/cix_flash_all.bin
```

### Upstream tracking

"Watch upstreams" checks daily the `cix_p1_dev_*` branches of Radxa's edk2,
edk2-platforms and edk2-non-osi, the radxa-pkg/edk2-cix release tags,
tianocore's `edk2-stable*` tags and security advisories, and
Neol00/edk2-cix-unlocked (GPL-3.0: ideas only, never copy its code). Each range
of commits our pins lack has one issue labelled `upstream`; closing it
acknowledges them. With the repository variable `UPSTREAM_TRIAGE=true`, a
read-only Pi agent classifies new commits. Dry run:
`.github/scripts/upstream_watch.py check --build-dirs result/fv/build-dirs.txt --cache /tmp/upstream`.

## Upstream

[![Release](https://github.com/radxa-pkg/edk2-cix/actions/workflows/release.yaml/badge.svg)](https://github.com/radxa-pkg/edk2-cix/actions/workflows/release.yaml)
### Build

1. `git clone --recurse-submodules https://github.com/radxa-pkg/edk2-cix.git`
2. Open in [`devcontainer`](https://code.visualstudio.com/docs/devcontainers/containers)
3. `make deb`

