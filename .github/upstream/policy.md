# Firmware hardening policy

This fork builds the Radxa Orion O6 (CIX Sky1) UEFI firmware with a firmware
TPM, measured boot and related hardening. Upstream changes are welcome only when
they keep every invariant below. Reviews, triage and pull requests are judged
against this list; a change that weakens one needs an explicit, documented
decision by the owner.

## Measured boot and the TPM

1. **PCR0 measures the firmware.** `FirmwareMeasureDxe` extends PCR0 with the
   extracted FVMAIN before the ReadyToBoot separator. The NUR package predicts
   the resulting PCR0 (`share/edk2/radxa/orion-o6/pcr0`); a healthy boot must
   reproduce it. Changes that alter what is measured, the order of the
   measurement and the separator, or the event types need an explanation.
2. **Measured boot stays on.** `Tcg2Dxe` performs measured boot through the
   `FTPMDxe` transport to the OP-TEE firmware TPM. Do not disable, stub or
   reorder these drivers, and do not change their DEPEX without a reason.
3. **TPM boot gate.** `PlatformBootManagerLib` checks the TPM before any boot
   option runs, and an fTPM or measurement fault does not stop the boot.
   - Faults are: a failed start or probe of the fTPM; a fatal transport
     failure, i.e. any exchange that leaves the fTPM session or the OP-TEE
     client unusable; a failed measurement or setup step in Tcg2Dxe; a
     failed firmware-volume measurement in FirmwareMeasureDxe; a failed
     image measurement in DxeTpm2MeasureBootLib caused by the TPM, the hash
     engine or resources; FTPMDxe failing to publish its protocols; and, in
     the boot manager, a live transport while Tcg2 is missing or reports
     the TPM absent, an unusable Tcg2, or failed hierarchy protection.
   - A fault after the fTPM session opened revokes the TPM for the boot,
     once; the first reason is kept. Tcg2 then reports the TPM absent
     (`TPMPresentFlag = FALSE`, `ActivePcrBanks = 0`), no TPM I/O follows,
     and the boot continues. A start that never opened a session has
     nothing to revoke: Tcg2 does not start, and the gate warns and
     continues.
   - Revocation (`EDKII_TPM2_REVOKE_PROTOCOL`, produced by FTPMDxe) makes the
     firmware transport refuse every later command, holds the session
     through ExitBootServices so the OS cannot open the TA, and asks the TA
     to refuse every later command and session (`TA_FTPM_REVOKE`). Only a
     successful `TA_FTPM_REVOKE` shows the TA refuses; the protocol's
     success does not. Later images load unmeasured (signature verification
     still applies), and the OS sees no TPM. No secret sealed to any PCR
     can be released in that boot.
   - A PE image that is malformed for measurement is not a TPM fault. If
     its measurement fails PE-format validation before the PCR extend, the
     image is denied, as upstream does: it is not loaded and the TPM is not
     revoked. That rejection is `EFI_UNSUPPORTED`, which the hash router
     also returns when no hash instance is linked, so every fTPM build must
     link them.
   - Warnings depend on the phase. A fault before the boot manager's gate
     gets the red warning on every local console, with the reason when one
     is available. A fault after the gate (image measurement) gets no red
     warning, only plain status lines (FTPMDxe's decision, and Tcg2Dxe's
     or the image measurement's where they report one); FTPMDxe records it
     on serial, in FtpmStatus and, once installed, in OEMF. Once
     ExitBootServices has started, faults are reported on serial and in
     OEMF only; the firmware writes neither the console nor FtpmStatus.
   - Only a missing or refused revocation stops the boot. That keeps the
     upstream fail-closed stop for builds without the revoke protocol (Sky1
     builds without the fTPM). On Sky1 fTPM builds it is neither missing nor
     refused: FTPMDxe revokes internally, the other callers run only while
     its protocols are installed (Tcg2Dxe depends on them, image measurement
     needs Tcg2Dxe, the boot manager needs Tcg2 or a live transport), and
     revocation always succeeds.
   - Known gaps: revocation needs a live session and a working OP-TEE
     client. If the fTPM never opened a session, or the TA instance already
     died, nothing holds the TA; an OS running tee-supplicant with the TA
     binary could load a fresh instance with reset PCRs. If the client
     broke, the session is still held but the TA is not told to refuse.
     Serial records which case occurred, as do FtpmStatus and OEMF when
     published: a failed start in `open` and `opens`, `ta=dead` when the
     revoke found the TA dead, and a broken client as the client's refusal
     in `ta-revoke` (OEMF also shows `client-broken=1`).
   - Neither the gate nor the revocation may be bypassed, made optional or
     skipped on error paths.
4. **Physical presence.** TPM operations that need physical presence (clear,
   hierarchy changes) require confirmation with F12 in the firmware. The vendor
   `Tcg2Config` page stays. No path may confirm PP requests without a key press.

## Variables and flash

5. **Setup variables are NV|BS only.** Platform setup variables must never gain
   `EFI_VARIABLE_RUNTIME_ACCESS`, so the OS cannot read or change them.
6. **No new SPI flash writers.** Do not add drivers, protocols, runtime services
   or applications that can write the SPI flash, beyond what the vendor image
   already contains. The raw `FlashUpdate` recovery path stays.

## Platform policy

7. **SMMU selection.** Keep the vendor SMMU/no-SMMU IORT selection
   (`ConfigureIortForSmmu`) and ACPI boot as the default boot description.
8. **Flash layout and FV capacity.** Follow upstream's SPI flash layout
   (`spi_flash_config_{all,ota}.json`, trustzone_config) so that upstream
   firmware and ours stay interchangeable on the board; adjust our side,
   with a migration plan, when upstream changes it. Bootloader3 must never
   overlap the OP-TEE secure storage: the shipped OP-TEE NOR file system
   owns a fixed 2 MiB from `secure_storage_addr` (0x600000), and
   `src/scripts/check-flash-layout.sh` fails the build otherwise. Hence
   FVMAIN_COMPACT stays at `0x1f0000` while secure storage sits at
   0x600000; a vendor change that enlarges the FD (for example "increase
   FvMain size") is only taken together with a secure-storage layout that
   leaves room for it.

## Provenance

9. **Licences.** `Neol00/edk2-cix-unlocked` is GPL-3.0 at its root. It is an
   idea source only: never copy its code. Reimplement from specifications,
   upstream tianocore, or our own reasoning.
10. **Upstream picks.** tianocore fixes are taken with `git cherry-pick -x`,
    keeping the original subject, so later triage recognises them.
11. **Based on the latest official release.** The firmware builds on the
    latest published release of radxa-pkg/edk2-cix: its tag is merged into
    this wrapper, and our edk2-platforms and edk2-non-osi pins contain the
    release's pins. Our edk2 is a tianocore fork: it contains the tianocore
    release the official edk2 pin is based on, and every vendor commit of
    that pin (reachable from it but from no `edk2-stable*` tag) is listed in
    `.github/upstream/edk2-vendor-ledger.json` as `taken`, `equivalent` or
    `declined`, with a reason. The ledger is the only allowed way to diverge
    from vendor edk2 commits. Every flash-header entry of our
    `cix_flash_all.bin` except bootloader3 matches the official image, build
    stamps aside; the bootloader3 and secure-storage layout follows
    invariant 8. `scripts/check-official-base.py` enforces this in CI.
