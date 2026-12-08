{
  config,
  lib,
  pkgs,
  ...
}:
{
  options.glopFlake.desktop = {
    commonPrograms = lib.mkEnableOption "Enable the glopFlake common desktop programs";
  };
  config = lib.mkIf config.glopFlake.desktop.commonPrograms {
    environment.systemPackages = with pkgs; [
      htop
      btop
      vim-glop
      coreutils
      git
      curl
      wget
      hardinfo2 # System information and benchmarks for Linux systems
      wayland-utils # Wayland utilities
      grim
      slurp
      wl-clipboard # Command-line copy/paste utilities for Wayland
      waypipe

      # GUI programs
      ghostty
      mpv
      gimp
      chromium
      eog
      evince
      libreoffice
    ];

    programs = {
      chromium.enable = true; # Does not actually add chromium to the system, just changes policies?
      firefox.enable = true;
    };
  };
}
