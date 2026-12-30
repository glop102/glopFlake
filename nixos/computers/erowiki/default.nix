# The erowiki DigitalOcean droplet: static landing page and the wikis
{
  imports = [
    ./web.nix
    ./wiki.nix
    ./wikis/foxtato-softworks
  ];
  config = {
    glopFlake.profile.droplet.enable = true;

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

    nix = {
      settings.auto-optimise-store = true;
      gc = {
        automatic = true;
        dates = "weekly";
        options = "--delete-older-than 14d";
      };
    };
  };
}
