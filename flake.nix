{
  description = "Reproducible cross-platform dev shell for MIT 6.S081 / 6.1810 (xv6-riscv)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-24.11";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
        "x86_64-darwin"
      ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;
    in
    {
      devShells = forAllSystems (system:
        let
          pkgs = import nixpkgs { inherit system; };
          riscvPkgs = pkgs.pkgsCross.riscv64-embedded.buildPackages;
        in
        {
          default = pkgs.mkShell {
            packages = [
              riscvPkgs.gcc
              riscvPkgs.binutils
              pkgs.qemu
              pkgs.gnumake
              pkgs.perl
              pkgs.python3
              pkgs.git
              pkgs.curl
            ] ++ pkgs.lib.optionals pkgs.stdenv.isLinux [
              pkgs.gdb
            ];

            shellHook = ''
              export TOOLPREFIX=riscv64-none-elf-
              echo "xv6-riscv dev shell ready (TOOLPREFIX=$TOOLPREFIX)"
              echo "  make qemu   -> build & boot xv6"
              echo "  make grade  -> run lab test suite"
            '';
          };
        });
    };
}
