{
  imports = [
    ./bootloader.nix
    ./core_nixos_config.nix
    ./digitalocean_network.nix
    ./disk_overwrite.nix
    ./fonts.nix
    ./installer.nix
    ./random_extras.nix
    ./users.nix
    ./desktop/audio.nix
    ./desktop/common_utils.nix
    ./desktop/core.nix
    ./desktop/regreet.nix
    ./desktop/sway.nix
  ];
}
