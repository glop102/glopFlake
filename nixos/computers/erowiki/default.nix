{
  lib,
  ...
}:
# The erowiki DigitalOcean droplet: static landing page, the Foxtato Softworks
# wiki, and the magicalcamp redirect. Nothing in here is specific to one
# droplet, so the same system runs on a test droplet or production. It is
# deployed over the do-base image; see the README.
{
  imports = [
    ../do-base/droplet.nix
    ./web.nix
    ./wiki.nix
  ];
  config = {
    networking.hostName = "erowiki";
    system.stateVersion = "26.05";
    time.timeZone = "America/New_York";

    # Backstop behind zram, so the OOM killer does not take out mariadb during a
    # spike.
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
  };
}
