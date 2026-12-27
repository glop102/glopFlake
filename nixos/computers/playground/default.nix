{
  modulesPath,
  pkgs,
  ...
}:
# A throwaway VM for trying out configs. See the README for building its disk.
{
  imports = [
    (modulesPath + "/profiles/qemu-guest.nix")
  ];
  config = {
    networking.hostName = "playground";
    system.stateVersion = "26.05";

    # The layout of the raw-efi and qemu-efi images, so that nixos-rebuild also
    # works from inside the VM.
    fileSystems = {
      "/" = {
        device = "/dev/disk/by-label/nixos";
        autoResize = true;
        fsType = "ext4";
      };
      "/boot" = {
        device = "/dev/disk/by-label/ESP";
        fsType = "vfat";
      };
    };
    boot.growPartition = true;

    glopFlake = {
      users.enable = true;
      desktop.audio.enable = true;
    };

    services = {
      qemuGuest.enable = true;
      openssh.enable = true;
      resolved.enable = true;
      desktopManager.plasma6.enable = true;
      displayManager.sddm.enable = true;
      displayManager.sddm.wayland.enable = true;
    };

    # Use systemd for networking
    networking.useDHCP = false;
    systemd.network = {
      enable = true;
      networks."40-ethernet" = {
        matchConfig.Type = "ether";
        networkConfig.DHCP = "yes";
      };
    };

    environment.systemPackages = [ pkgs.vim-glop ];
  };
}
