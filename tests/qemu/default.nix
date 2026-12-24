# Boots our FTPMDxe, Tcg2Dxe and FirmwareMeasureDxe (in ArmVirtQemuKernel) on
# QEMU virt with TF-A, OP-TEE 3.17 and our fTPM TA; Linux then checks that the
# TPM's banks are the hashes the board's DSC links, that PCRs 0-7 of every bank
# equal the replayed TCG2 event log and that PCR0 holds the firmware volume.
# Pass/fail comes from the serial output.
#
#   nix build --impure -L -f tests/qemu check
#
# Options: --argstr edk2/platforms <full rev> (reachable in src/edk2,
# src/edk2-platforms, or --argstr edk2Repo/platformsRepo <path>), --argstr ta
# github:codgician/optee-ftpm-sky1/<rev>, --arg withTa false (TA missing: Linux
# must find no TPM). Add --option access-tokens '' if GitHub answers 401.
{
  root ? toString ../..,
  edk2Repo ? "${root}/src/edk2",
  platformsRepo ? "${root}/src/edk2-platforms",
  edk2 ? "9f0c850dedd9df64d6f1258d644a02c96bf5041d",
  platforms ? "0a26e8d3b99db979a52e867ff25d4205be2716ea",
  ta ? "github:codgician/optee-ftpm-sky1/0da93ed34288820f3750a9d9bddbc4ecef1ed1ac",
  withTa ? true,
  # The board runs RELEASE; DEBUG adds ASSERTs and driver messages.
  target ? "RELEASE",
}:
let
  # nixpkgs and ms-tpm-20-ref as the TA pins them.
  pins = builtins.getFlake "github:codgician/optee-ftpm-sky1/0da93ed34288820f3750a9d9bddbc4ecef1ed1ac";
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

  # The TA from `ta`, built by its flake against the board's CIX 3.17 devkit but
  # signed with the test key. REE FS storage, kept alive like the NOR build.
  taBin =
    ((builtins.getFlake ta).packages.aarch64-linux.ta-livetest.override {
      oemPrivateKey = "${optee.src}/keys/default_ta.pem";
      oemPublicKey = pkgs.runCommand "default_ta.pub" { } ''
        ${lib.getExe pkgs.openssl} rsa -pubout -in ${optee.src}/keys/default_ta.pem -out $out
      '';
    }).overrideAttrs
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
      grep HashInstanceLib edk2-platforms/Platform/CIX/Sky1/Sky1Common.dsc.inc | grep NULL > hashes
      sed -i '/HashLibBaseCryptoRouterDxe/r hashes' tests/Ftpm.dsc.inc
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
        ${lib.optionalString (!withTa) "-D NO_TA"}
    '';
    installPhase = ''
      mkdir $out && cp Build/ArmVirtQemuKernel-AARCH64/${target}_GCC5/FV/{QEMU_EFI.fd,FVMAIN.Fv} $out/
      sed 's/.*HashInstanceLib\(.*\)\.inf/\L\1/' hashes | paste -sd, > $out/hashes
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
      -append "console=ttyAMA0 nokaslr ftpm.fv=$fv ftpm.hashes=$(cat ${uefi}/hashes) ftpm.ta=${lib.boolToString withTa}" \
      -serial stdio -serial file:secure.log < /dev/null | tee serial.log || true
    mkdir $out && cp serial.log secure.log $out/
    grep -q '^FTPM-QEMU: PASS' serial.log || { echo "== secure world"; tail -n 40 secure.log; exit 1; }
  '';
}
