{
  inputs = {
    nixpkgs = {
      url = "github:NixOS/nixpkgs?ref=nixos-unstable";
    };
    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nixos-mailserver = {
      url = "gitlab:simple-nixos-mailserver/nixos-mailserver";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nixgl = {
      url = "github:nix-community/nixGL";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    simplifiedVideoLibraryRenamer = {
      url = "github:glop102/simplifiedVideoLibraryRenamer";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };
  outputs =
    { self, nixpkgs, ... }@flakeInputs:
    let
      forAllSystems = nixpkgs.lib.genAttrs nixpkgs.lib.systems.flakeExposed;
    in
    {
      overlays = {
        default = import ./overlay.nix;
        simplifiedVideoLibraryRenamer = flakeInputs.simplifiedVideoLibraryRenamer.overlays.default;
      };
      legacyPackages = forAllSystems (
        system: nixpkgs.legacyPackages.${system}.appendOverlays (builtins.attrValues self.overlays)
      );
      packages = forAllSystems (system: {
        inherit (self.legacyPackages.${system})
          hello-static
          nas-verify
          nas-verify-bundle
          ;
      });
      apps.x86_64-linux = import ./apps.nix {
        pkgs = self.legacyPackages.x86_64-linux;
        nixGL = flakeInputs.nixgl.packages.x86_64-linux.nixGLIntel;
      };
      formatter = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        pkgs.writeShellApplication {
          name = "treefmt";
          text = ''treefmt "$@"'';
          runtimeInputs = [
            pkgs.deadnix
            pkgs.nixfmt
            pkgs.shellcheck
            pkgs.treefmt
          ];
        }
      );
      modules = {
        default = ./nixos/modules;
        profiles = ./nixos/profiles;
      };
      nixosConfigurations =
        let
          mkNixos = nixpkgs.lib.nixosSystem;
        in
        {
          # Minimal system to replace a droplet's stock OS with; the real one is
          # then deployed over it.
          do-base = mkNixos {
            system = "x86_64-linux";
            specialArgs = { inherit flakeInputs; };
            modules = [
              { nixpkgs.overlays = (builtins.attrValues self.overlays); }
              ./nixos/modules
              ./nixos/computers/do-base
            ];
          };
          erowiki = mkNixos {
            system = "x86_64-linux";
            specialArgs = { inherit flakeInputs; };
            modules = [
              { nixpkgs.overlays = (builtins.attrValues self.overlays); }
              ./nixos/modules
              ./nixos/computers/erowiki
            ];
          };
          glopmail = mkNixos {
            system = "x86_64-linux";
            specialArgs = { inherit flakeInputs; };
            modules = [
              { nixpkgs.overlays = (builtins.attrValues self.overlays); }
              ./nixos/modules
              ./nixos/computers/glopmail
            ];
          };
          playground = mkNixos {
            system = "x86_64-linux";
            specialArgs = { inherit flakeInputs; };
            modules = [
              { nixpkgs.overlays = (builtins.attrValues self.overlays); }
              ./nixos/modules
              ./nixos/profiles
              ./nixos/computers/playground
            ];
          };
          genserver = mkNixos {
            system = "x86_64-linux";
            specialArgs = { inherit flakeInputs; };
            modules = [
              { nixpkgs.overlays = (builtins.attrValues self.overlays); }
              ./nixos/modules
              ./nixos/profiles
              ./nixos/computers/genserver
            ];
          };
        };
    };
}
