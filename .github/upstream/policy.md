# Firmware policy

This fork adds a firmware TPM and measured boot to Radxa's Orion O6 (CIX Sky1)
UEFI firmware. Changes, ours or upstream's, are judged against the numbered
rules below. Weakening one is the owner's decision, made explicitly.

## Threat model

- Trusted: the secure world (BL31, OP-TEE, the fTPM TA), the firmware image,
  and all code that runs before EndOfDxe. The secure world can read and write
  UEFI's memory, so checking its replies protects nothing.
- Untrusted: UEFI variables the OS can write, boot options, disks, images
  loaded from them, and option ROMs. Validate these.
- Not covered: an attacker with an SPI programmer, and replay of an old flash
  image. The SoC is not fused and has no secure counter.

## Measured boot and the TPM

1. **PCR0 measures the firmware.** `FirmwareMeasureDxe` extends PCR0 with every
   extracted firmware volume. A healthy boot reproduces the PCR0 the build
   predicts (`share/edk2/radxa/orion-o6/pcr0`).
2. **One hash set.** The TA and the firmware both have exactly SHA-256 and
   SHA-384, and a new TPM turns both banks on. The set is written once per side
   (`sub.mk` in optee-ftpm-sky1, `HashInstanceLib` in `Sky1Common.dsc.inc`);
   the QEMU test fails if they differ. At run time the firmware still asks the
   TPM: every PCR_Extend carries exactly the active banks, and an active bank
   that firmware cannot hash is a fault.
3. **A fault never stops the boot and never releases a secret.** On any TPM or
   measurement fault the TPM is revoked for the boot, and the boot continues
   as if there were none.
   - `FTPMDxe` alone decides whether the TPM is usable
     (`EDKII_TPM2_TRANSPORT_PROTOCOL`). Only it, `Tcg2Dxe` (a measurement
     failed) and the boot gate in `PlatformBootManagerLib` may revoke.
   - The gate runs before any code from outside the firmware. If the TPM is
     not healthy it warns on every local console; it cannot be configured off.
   - Diagnostics are one line, on serial and in the variable `FtpmStatus`.
   - The TA enforces the revocation (`TA_FTPM_REVOKE`), because the OS can
     reach a session that firmware holds. The TA must therefore never panic: a
     new instance starts with reset PCRs. The same known gap remains when the
     session never opened: an OS that supplies the TA itself gets a fresh TPM.
4. **Physical presence.** Clearing the TPM or changing its banks or seeds needs
   F12 at the firmware prompt. `TPMVariableDxe` locks the flags that could
   waive this before the OS can write them.

## Variables and flash

5. **Setup variables are NV|BS only**, so the OS cannot read or change them.
6. **No new SPI flash writers** beyond the vendor image's. The raw
   `FlashUpdate` recovery path stays.

## Platform

7. **SMMU and ACPI.** Keep the vendor's SMMU selection and ACPI as the default
   boot description.
8. **Flash layout.** Follow the official layout. Bootloader3 must end below the
   OP-TEE secure storage at 0x600000, so `FVMAIN_COMPACT` stays at 0x1f0000;
   `scripts/check-official-base.py` rejects any other image.

## Provenance

9. **Licences.** `Neol00/edk2-cix-unlocked` is GPL-3.0: an idea source only,
   never copy its code.
10. **Upstream first.** Prefer official or tianocore code to our own, and take
    fixes with `git cherry-pick -x`.
11. **Based on the latest official release.** Our wrapper, edk2-platforms and
    edk2-non-osi contain the release's commits, and every region of
    `cix_flash_all.bin` except bootloader3 is the official release's.
    `scripts/check-official-base.py` enforces this. It also rejects a secure
    world (bootloader2) that the fTPM was not validated with on the board.
12. **One commit per topic.** `sky1` of each repository is a short series on
    the official pin (edk2: on a tianocore stable tag). Fold a fix into its
    topic. For a new release, tag `sky1` as `archive/<date>`, move the series
    onto the new pin and drop what the release made redundant.

## Tests

A change to the TPM stack must pass the QEMU boot test, which runs our firmware
against a real OP-TEE and the real TA. Host tests cover only what it cannot
reach: faults and gate decisions.
