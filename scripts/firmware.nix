# Build codgician/nur-packages#edk2-cix-codgician from committed revisions of
# this repository and its submodules, keeping what fvdiff.py compares.
#
#   nix build --impure -f scripts/firmware.nix \
#     --argstr edk2 <rev> --argstr platforms <rev> [--argstr nonOsi <rev>] \
#     [--argstr wrapper <rev>] [--argstr nur github:codgician/nur-packages/<rev>] \
#     firmware        # or: tests (the host tests of the same pins)
#
# Revisions are fetched from the repositories checked out under ./src (and this
# repository for `wrapper`), so they must be committed there; branches of local
# worktrees count. Arguments left unset keep the NUR package's pins. The build is
# reproducible: stack cookies derive from the edk2 and edk2-platforms pins and
# PYTHONHASHSEED is fixed, so two builds of the same revisions are identical and
# builds of different revisions differ only where the code does (plus the
# per-module 8-byte stack cookie when a pin changes).
#
# `firmware` additionally installs every module image (modules/), link map
# (maps/), the FV reports, inf files and Guid.xref, and the source directory of
# every built module and library (fv/build-dirs.txt, read by upstream_watch.py).
{
  nur ? "github:codgician/nur-packages/51f1aeb4f682f77bb270ef057fc8c2a10814115c",
  root ? toString ./..,
  wrapper ? null,
  edk2 ? null,
  platforms ? null,
  nonOsi ? null,
}:
let
  flake = builtins.getFlake nur;
  system = "aarch64-linux";
  pkgs = flake.inputs.nixpkgs.legacyPackages.${system};
  inherit (pkgs) lib;
  local =
    path: rev: extra:
    builtins.fetchGit (
      {
        url = "${root}/${path}";
        inherit rev;
        allRefs = true;
      }
      // extra
    );
  base = flake.packages.${system}.edk2-cix-codgician;
  wrapperSrc = local "." wrapper { };
  trees =
    lib.optionalAttrs (edk2 != null) { edk2 = local "src/edk2" edk2 { submodules = true; }; }
    // lib.optionalAttrs (platforms != null) {
      edk2Platforms = local "src/edk2-platforms" platforms { };
    }
    // lib.optionalAttrs (nonOsi != null) { edk2NonOsi = local "src/edk2-non-osi" nonOsi { }; };
  firmware = base.overrideAttrs (
    old:
    lib.optionalAttrs (wrapper != null) {
      # The package locates its build glue under "${src.name}/src".
      src = wrapperSrc // {
        name = "source";
      };
      # "edk2-cix (1.3.3) main; ...": the part before "-" is the firmware version.
      version = "${lib.head (builtins.match "[^(]*\\(([^)]*)\\).*" (lib.readFile "${wrapperSrc}/debian/changelog"))}-${lib.substring 0 7 wrapper}";
    }
    // trees
    // {
      # As the NUR updater dates the build. SMBIOS carries the date, so with any
      # other rule the same pins would give a different PCR0 there.
      env = old.env // {
        SOURCE_DATE_EPOCH = toString (
          lib.foldl' lib.max (lib.toInt old.env.SOURCE_DATE_EPOCH) (
            map (tree: tree.lastModified) (lib.attrValues trees)
          )
        );
      };
      postInstall = (old.postInstall or "") + ''
        mkdir -p $out/modules $out/maps $out/fv
        cp Build/O6/RELEASE_GCC5/AARCH64/*.efi $out/modules/
        find Build/O6/RELEASE_GCC5/AARCH64 -path '*/OUTPUT/*.map' -exec cp {} $out/maps/ \;
        cp Build/O6/RELEASE_GCC5/FV/*.Fv.txt Build/O6/RELEASE_GCC5/FV/Guid.xref Build/O6/RELEASE_GCC5/FV/*.inf $out/fv/
        (cd Build/O6/RELEASE_GCC5/AARCH64 && find . -type d -name OUTPUT | sed 's|^\./||; s|/OUTPUT$||' | LC_ALL=C sort) \
          > $out/fv/build-dirs.txt
      '';
    }
  );
in
{
  inherit firmware;
  tests = pkgs.callPackage "${flake.outPath}/tests/edk2-cix-codgician.nix" {
    edk2-cix-codgician = firmware;
  };
}
