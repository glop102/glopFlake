{
  lib,
  modulesPath,
  ...
}:
# The erowiki DigitalOcean droplet: static landing page, the Foxtato Softworks
# wiki, and the magicalcamp redirect. Nothing in here is specific to one
# droplet, so the same image boots a test droplet or production.
#
# nixpkgs' digital-ocean-image.nix provides the root filesystem (grown to fill
# the disk at boot), grub, the virtio drivers, DO's metrics agent, and
# system.build.digitalOceanImage, the image to upload.
{
  imports = [
    (modulesPath + "/virtualisation/digital-ocean-image.nix")
    ./web.nix
    ./wiki.nix
  ];
  config = {
    networking.hostName = "erowiki";
    system.stateVersion = "26.05";
    time.timeZone = "America/New_York";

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

    # 1GB of RAM. zram absorbs most pressure; the swapfile is the backstop so
    # the OOM killer does not take out mariadb during a spike.
    zramSwap = {
      enable = true;
      memoryPercent = 50;
    };
    swapDevices = [
      {
        device = "/var/swapfile";
        size = 1024;
      }
    ];

    # Systems are built on genserver and pushed here, so the droplet's store
    # only has to hold what is deployed.
    nix = {
      settings.auto-optimise-store = true;
      gc = {
        automatic = true;
        dates = "weekly";
        options = "--delete-older-than 14d";
      };
    };
    boot.loader.grub.configurationLimit = lib.mkForce 5;

    # Man pages and friends are dead weight on a box nobody logs into much.
    documentation.enable = false;
  };
}
