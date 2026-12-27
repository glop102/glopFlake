{ pkgs, ... }:
{
  imports = [
    ./disk-config.nix
    ./network.nix
  ];
  config = {
    networking.hostName = "genserver";
    networking.hostId = "7c1826b0";

    system.stateVersion = "26.05";

    glopFlake = {
      fonts = true;
      randomExtras = true;
      users.enable = true;
      profile = {
        desktop.enable = true;
        programmingTools.enable = true;
        games.enable = true;
      };
      desktop.sway.idle.enable = true;
    };

    time.timeZone = "America/New_York";

    environment.systemPackages = with pkgs; [
      zfs # For zpool and zfs
      simplifiedVideoLibraryRenamer
    ];

    # Turn on graphics acceleration
    hardware.graphics = {
      enable = true;
      enable32Bit = true;
    };
    # Allow the gpu module to be added to the initrd for earlier init
    boot.initrd.kernelModules = [ "amdgpu" ];
    # Build GPU compute packages against ROCm rather than CPU/CUDA
    nixpkgs.config.rocmSupport = true;

    environment.etc."sway/config.d/outputs.conf".text = ''
      output DP-1 position 0,0
      output DP-3 position 2560,0
    '';
  };
}
