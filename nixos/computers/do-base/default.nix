{
  modulesPath,
  ...
}:
# The smallest system worth putting on a droplet: it boots, gets on the network
# and accepts ssh and a nix closure. It replaces the droplet's stock OS with
# disk-overwrite-script, and the real system is then deployed over it with
# nixos-rebuild --target-host.
{
  imports = [
    (modulesPath + "/profiles/minimal.nix")
    ./droplet.nix
  ];
  config = {
    networking.hostName = "do-base";
    system.stateVersion = "26.05";

    glopFlake.diskOverwriteScript = true;
    services.do-agent.enable = false;

    # Nothing is ever evaluated or built on it: leave out nixpkgs' source and
    # the tools for that. (Python stays: growpart's package needs it.)
    nixpkgs.flake = {
      setNixPath = false;
      setFlakeRegistry = false;
    };
    system.tools.nixos-rebuild.enable = false;
    system.tools.nixos-generate-config.enable = false;
  };
}
