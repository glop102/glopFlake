{
  config,
  lib,
  modulesPath,
  ...
}:
# What every DigitalOcean droplet needs to boot and be reachable. Shared by the
# do-base system and the ones deployed on top of it, so that switching from
# one to the other does not touch the disk layout, network or ssh access.
#
# The boot, disk and virtio settings match nixpkgs' digital-ocean-config.nix.
# That module takes effect as soon as it is imported, so it cannot sit behind an
# enable option, and the rest of it (ssh keys, RNG seed and system config from
# metadata) is not wanted here anyway.
{
  options.glopFlake.profile.droplet.enable =
    lib.mkEnableOption "the glopFlake DigitalOcean droplet profile";
  config = lib.mkIf config.glopFlake.profile.droplet.enable (
    lib.mkMerge [
      # The virtio drivers. Called rather than listed in `imports`, which cannot
      # depend on the enable option.
      (import (modulesPath + "/profiles/qemu-guest.nix") { })
      {
        # Addresses come from droplet metadata at boot; see
        # nixos/modules/digitalocean_network.nix.
        glopFlake.digitalOceanNetwork.enable = true;

        # Droplets boot through legacy BIOS.
        glopFlake.uefiSystem = false;

        # The root filesystem is found by label and grown to fill the disk at boot.
        fileSystems."/" = {
          device = "/dev/disk/by-label/nixos";
          autoResize = true;
          fsType = "ext4";
        };

        boot = {
          growPartition = true;
          loader.grub.devices = [ "/dev/vda" ];
          kernelParams = lib.mkMerge [
            [
              "console=ttyS0"
              "panic=1"
              "boot.panic_on_fail"
            ]
            # DO's web Recovery Console is the VGA screen. The last console= is
            # /dev/console, where systemd and the emergency shell go, so tty0 comes
            # last; kernel messages still go to both.
            (lib.mkAfter [ "console=tty0" ])
          ];
          kernelModules = [
            "virtio_pci"
            "virtio_net"
          ];
          initrd.kernelModules = [ "virtio_scsi" ];
        };

        # DigitalOcean's monitoring agent
        services.do-agent.enable = lib.mkDefault true;

        users.users.root.openssh.authorizedKeys.keys = [
          "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA/rXzI73PlLHyWwQtEPIvqWxXhP0Nllvu2nWJl1chB0 glop102@genserver"
          "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINNtltlw0D92InyQtt6kU2Oo4HALAMusN7zAUbzvdhaU glop102@EVA-UNIT-2"
        ];
        services.openssh = {
          enable = true;
          settings = {
            PermitRootLogin = "prohibit-password";
            PasswordAuthentication = false;
            KbdInteractiveAuthentication = false;
          };
        };

        # Droplets here have 1GB of RAM.
        zramSwap = {
          enable = true;
          memoryPercent = 50;
        };

        # Man pages and friends are dead weight on a box nobody logs into much.
        documentation.enable = false;
      }
    ]
  );
}
