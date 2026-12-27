{
  config,
  lib,
  ...
}:
# A physical machine with a screen: ReGreet logging into Sway, plus the usual
# programs and audio. Each piece can still be turned off by the host.
{
  options.glopFlake.profile.desktop.enable = lib.mkEnableOption "the glopFlake desktop profile";
  config = lib.mkIf config.glopFlake.profile.desktop.enable {
    glopFlake.desktop = {
      core.enable = lib.mkDefault true;
      commonPrograms = lib.mkDefault true;
      audio.enable = lib.mkDefault true;
      sway.enable = lib.mkDefault true;
      regreet.enable = lib.mkDefault true;
    };
    # This is essentially required for any major hardware like GPUs
    hardware.enableRedistributableFirmware = lib.mkDefault true;
  };
}
