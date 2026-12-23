# Boots our FTPMDxe, Tcg2Dxe and FirmwareMeasureDxe (in ArmVirtQemuKernel) on
# QEMU virt with TF-A, OP-TEE 3.17 and our fTPM TA; Linux then checks that
# PCRs 0-7 of every active bank equal the replayed TCG2 event log and that
# PCR0 holds the firmware volume. Pass/fail comes from the serial output.
#
#   nix build --impure -L -f tests/qemu check
#
# Options: --argstr edk2/platforms <full rev> (reachable in src/edk2,
# src/edk2-platforms, or --argstr edk2Repo/platformsRepo <path>), --argstr ta
# github:codgician/optee-ftpm-sky1/<rev>, --arg sha1 false (SHA-1 bank not
# allocated), --arg sha512 true (link HashInstanceLibSha512), --arg withTa false
# (TA missing: Linux must find no TPM). Add --option
# access-tokens '' if GitHub answers 401.
{
  root ? toString ../..,
  edk2Repo ? "${root}/src/edk2",
  platformsRepo ? "${root}/src/edk2-platforms",
  edk2 ? "93bdc8ae845b31ba978194afe236281c79b78a24",
  platforms ? "827e7ec9373374f42f4eccfe2734bc3c4190b237",
  ta ? "github:codgician/optee-ftpm-sky1/3b1fa70fdce0ad26ab58a84e17449f5855fc22e4",
  sha1 ? true,
  sha512 ? false,
  withTa ? true,
  # The board runs RELEASE; DEBUG adds ASSERTs and driver messages.
  target ? "RELEASE",
}:
let
  # nixpkgs and ms-tpm-20-ref as the TA pins them.
  pins = builtins.getFlake "github:codgician/optee-ftpm-sky1/3b1fa70fdce0ad26ab58a84e17449f5855fc22e4";
  pkgs = pins.inputs.nixpkgs.legacyPackages.aarch64-linux;
  inherit (pkgs) lib;
  fetch =
    url: rev:
    builtins.fetchGit {
      inherit url rev;
      allRefs = true;
      submodules = true;
    };
  edk2Src = fetch edk2Repo edk2;
  platformsSrc = fetch platformsRepo platforms;
  uuid = "bc50d971-d4c9-42c4-82cb-343fb7f37896";

  # Mainline OP-TEE 3.17.0 for qemu_armv8a (the board's CIX 3.17 core has SoC
  # code in generic files): reserved SHM at 0x42000000+2M, default test TA key.
  optee = (pkgs.opteeQemuAarch64.override {
    version = "3.17.0";
    src = pkgs.fetchFromGitHub {
      owner = "OP-TEE";
      repo = "optee_os";
      rev = "3.17.0";
      hash = "sha256-UqGB2OVmLhfzcc0CJLUHBIFxvdohhijY8doUp3/OZv4=";
    };
    extraMakeFlags = [
      "PLATFORM_FLAVOR=qemu_armv8a"
      # 3.17 needs GCC < 14; depsBuildBuild would otherwise put the default first.
      "CROSS_COMPILE64=${pkgs.gcc13Stdenv.cc}/bin/"
      "LDFLAGS=--no-warn-rwx-segments"
      "CFG_CORE_RESERVED_SHM=y"
      # get_aslr_seed() reads the DT unaligned with the MMU off.
      "CFG_CORE_ASLR=n"
      "CFG_TEE_CORE_LOG_LEVEL=2"
    ];
  }).overrideAttrs { preInstall = "touch out/core/tee-raw.bin"; }; # 3.17 has no raw image

  # SHA-1 inactive: the TA manufactures its PCR allocation without SHA-1, as
  # after a TPM2_PCR_Allocate that dropped it.
  noSha1 = pkgs.runCommand "ms-tpm-20-ref-no-sha1" { } ''
    cp -r ${pins.inputs.ms-tpm-20-ref} $out && chmod -R u+w $out
    substituteInPlace $out/TPMCmd/tpm/src/subsystem/PCR.c --replace-fail \
      'pcrSelect[i] = 0xFF;' \
      'pcrSelect[i] = CryptHashGetAlgByIndex(gp.pcrAllocated.count) == TPM_ALG_SHA1 ? 0 : 0xFF;'
  '';

  # The TA from `ta`, built by its flake against the board's CIX 3.17 devkit but
  # signed with the test key. REE FS storage, kept alive like the NOR build.
  taBin =
    ((builtins.getFlake ta).packages.aarch64-linux.ta-livetest.override (
      {
        oemPrivateKey = "${optee.src}/keys/default_ta.pem";
        oemPublicKey = pkgs.runCommand "default_ta.pub" { } ''
          ${lib.getExe pkgs.openssl} rsa -pubout -in ${optee.src}/keys/default_ta.pem -out $out
        '';
      }
      // lib.optionalAttrs (!sha1) { msTpm20Ref = noSha1; }
    )).overrideAttrs
      (old: {
        makeFlags = old.makeFlags ++ [ "CFG_FTPM_TA_KEEP_ALIVE=y" ];
        checkPhase = builtins.replaceStrings [ "--expect-flags 0x4" ] [ "--expect-flags 0x14" ] old.checkPhase;
      });

  baseTools = pkgs.gcc14Stdenv.mkDerivation {
    name = "edk2-basetools";
    src = edk2Src;
    nativeBuildInputs = [ pkgs.python3 ];
    buildInputs = [ pkgs.libuuid ];
    hardeningDisable = [ "all" ];
    buildPhase = "make -C BaseTools/Source/C -j$NIX_BUILD_CORES";
    installPhase = "cp -r BaseTools $out";
  };

  uefi = pkgs.gcc14Stdenv.mkDerivation {
    name = "ftpm-qemu-uefi";
    dontUnpack = true;
    nativeBuildInputs = [ pkgs.python3 pkgs.acpica-tools ];
    hardeningDisable = [ "all" ];
    buildPhase = ''
      cp -r ${edk2Src} edk2 && cp -r ${platformsSrc} edk2-platforms && mkdir tests
      cp ${./Ftpm.dsc.inc} tests/Ftpm.dsc.inc && cp ${./Ftpm.fdf.inc} tests/Ftpm.fdf.inc && cp ${taBin}/${uuid}.ta tests/fTPM.bin
      chmod -R u+w . && rm -r edk2/BaseTools && ln -s ${baseTools} edk2/BaseTools
      echo '!include tests/Ftpm.dsc.inc' >> edk2/ArmVirtPkg/ArmVirtQemuKernel.dsc
      echo '!include tests/Ftpm.fdf.inc' >> edk2/ArmVirtPkg/ArmVirtQemuFvMain.fdf.inc
      sed -i '\|^  MdeModulePkg/Universal/SecurityStubDxe/SecurityStubDxe.inf$|d' edk2/ArmVirtPkg/ArmVirtQemuKernel.dsc
      # stable202502 tests the uninitialised Blob->Data, which is 0 in RELEASE.
      sed -i '/Blob = AllocatePool (sizeof/{n;s/Blob->Data == NULL/Blob == NULL/}' \
        edk2/OvmfPkg/QemuKernelLoaderFsDxe/QemuKernelLoaderFsDxe.c
      export PYTHON_COMMAND=python3 GCC5_AARCH64_PREFIX= WORKSPACE=$PWD EDK_TOOLS_PATH=$PWD/edk2/BaseTools \
        PACKAGES_PATH=$PWD/edk2:$PWD/edk2-platforms:$PWD
      set -- && . edk2/edksetup.sh
      build -a AARCH64 -t GCC5 -b ${target} -n $NIX_BUILD_CORES -p ArmVirtPkg/ArmVirtQemuKernel.dsc \
        ${lib.optionalString sha512 "-D HASH_SHA512"} ${lib.optionalString (!withTa) "-D NO_TA"}
    '';
    installPhase = ''
      mkdir $out && cp Build/ArmVirtQemuKernel-AARCH64/${target}_GCC5/FV/{QEMU_EFI.fd,FVMAIN.Fv} $out/
    '';
  };

  tfa = pkgs.armTrustedFirmwareQemu.override {
    extraMakeFlags = [
      "SPD=opteed"
      "BL32=${optee}/tee-header_v2.bin"
      "BL32_EXTRA1=${optee}/tee-pager_v2.bin"
      "BL32_EXTRA2=${optee}/tee-pageable_v2.bin"
      "BL32_RAM_LOCATION=tdram"
      "BL33=${uefi}/QEMU_EFI.fd"
      "all"
      "fip"
    ];
    filesToInstall = [
      "build/qemu/release/bl1.bin"
      "build/qemu/release/fip.bin"
    ];
  };

  kernel = pkgs.linux;
  modules = pkgs.makeModulesClosure {
    kernel = kernel.modules;
    firmware = pkgs.emptyDirectory;
    rootModules = [ "optee" "tpm_ftpm_tee" ];
  };
  initrd = pkgs.makeInitrd {
    compressor = "zstd";
    contents = [
      {
        object = pkgs.writeScript "init" ''
          #!${pkgs.busybox}/bin/sh
          export PATH=${lib.makeBinPath [ pkgs.kmod pkgs.busybox pkgs.optee-client pkgs.tpm2-tools ]}
          export MODROOT=${modules}
          ${builtins.readFile ./init.sh}
        '';
        symlink = "/init";
      }
    ];
  };

  qemuArgs = lib.escapeShellArgs [
    "-machine" "virt,secure=on,virtualization=on,acpi=off"
    "-cpu" "cortex-a57"
    "-smp" "2"
    "-m" "1G"
    "-display" "none"
    "-monitor" "none"
    "-no-reboot"
  ];
in
{
  inherit optee taBin uefi tfa initrd;
  check = pkgs.runCommand "ftpm-qemu-check" { nativeBuildInputs = [ pkgs.qemu pkgs.dtc ]; } ''
    # TF-A's BL1 reads the FIP from flash offset 0x40000.
    cp ${tfa}/bl1.bin flash.bin && chmod u+w flash.bin
    dd if=${tfa}/fip.bin of=flash.bin bs=4096 seek=64 conv=notrunc && truncate -s 64M flash.bin
    # Linux binds tpm_ftpm_tee to a "microsoft,ftpm" node; QEMU's tree has none.
    qemu-system-aarch64 ${qemuArgs} -machine dumpdtb=virt.dtb
    fdtput -c virt.dtb /ftpm && fdtput -t s virt.dtb /ftpm compatible microsoft,ftpm
    fv=$(sha256sum < ${uefi}/FVMAIN.Fv | cut -d' ' -f1)
    timeout 1200 qemu-system-aarch64 ${qemuArgs} -bios flash.bin -dtb virt.dtb \
      -kernel ${kernel}/Image -initrd ${initrd}/initrd \
      -append "console=ttyAMA0 nokaslr ftpm.fv=$fv ftpm.ta=${lib.boolToString withTa}" \
      -serial stdio -serial file:secure.log < /dev/null | tee serial.log || true
    mkdir $out && cp serial.log secure.log $out/
    grep -q '^FTPM-QEMU: PASS' serial.log || { echo "== secure world"; tail -n 40 secure.log; exit 1; }
  '';
}
