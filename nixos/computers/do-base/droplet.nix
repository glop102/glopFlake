{
  lib,
  modulesPath,
  ...
}:
# What every DigitalOcean droplet needs to boot and be reachable. Shared by the
# do-base image and the systems deployed on top of it, so that switching from
# one to the other does not touch the disk layout, network or ssh access.
#
# nixpkgs' digital-ocean-config.nix provides the root filesystem (by label,
# grown to fill the disk at boot), grub and the virtio drivers.
{
  imports = [
    (modulesPath + "/virtualisation/digital-ocean-config.nix")
  ];
  config = {
    # Addresses come from droplet metadata at boot; see
    # nixos/modules/digitalocean_network.nix.
    glopFlake.digitalOceanNetwork.enable = true;
    # The nixpkgs DO module can also take ssh keys, an RNG seed and a whole new
    # system config from metadata. Everything is baked in here instead.
    virtualisation.digitalOcean = {
      setSshKeys = false;
      seedEntropy = false;
      rebuildFromUserData = false;
    };
    # A virtio VM has no device that needs firmware blobs.
    hardware.enableRedistributableFirmware = false;

    # Droplets boot through legacy BIOS; custom images cannot use UEFI.
    glopFlake.uefiSystem = false;

    # DO's web Recovery Console is the VGA screen. The last console= is
    # /dev/console, where systemd and the emergency shell go, so tty0 comes
    # last (the DO module adds ttyS0); kernel messages still go to both.
    boot.kernelParams = lib.mkAfter [ "console=tty0" ];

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
  };
}
