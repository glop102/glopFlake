{
  config,
  lib,
  pkgs,
  modulesPath,
  ...
}:
# The smallest image worth uploading to DigitalOcean: it boots, gets on the
# network and accepts ssh and a nix closure. The real system is then deployed
# over it with nixos-rebuild --target-host.
{
  imports = [
    (modulesPath + "/profiles/minimal.nix")
    ./droplet.nix
  ];
  config = {
    networking.hostName = "do-base";
    system.stateVersion = "26.05";

    services.do-agent.enable = false;

    # Nothing is ever evaluated or built on it: leave out nixpkgs' source and
    # the tools for that. (Python stays: growpart's package needs it.)
    nixpkgs.flake = {
      setNixPath = false;
      setFlakeRegistry = false;
    };
    system.tools.nixos-rebuild.enable = false;
    system.tools.nixos-generate-config.enable = false;

    # nixpkgs' digital-ocean-image.nix always copies in a nixpkgs channel and
    # gzips the result. Compressing inside the qcow2 instead gives a plain
    # .qcow2 of about the same size.
    system.build.digitalOceanImage = import (modulesPath + "/../lib/make-disk-image.nix") {
      inherit config lib pkgs;
      name = "do-base-image";
      baseName = "do-base";
      format = "qcow2-compressed";
      copyChannel = false;
    };
  };
}
