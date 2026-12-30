{
  config,
  flakeInputs,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.erowiki;
in
{
  options.erowiki = {
    domain = lib.mkOption {
      type = lib.types.str;
      default = "erowiki.net";
    };
  };

  config = {
    networking.firewall.allowedTCPPorts = [
      80
      443
    ];

    security.acme = {
      acceptTerms = true;
      defaults.email = "webmaster@glop.tech";
    };

    services.nginx = {
      enable = true;
      recommendedTlsSettings = true;
      recommendedOptimisation = true;
      recommendedGzipSettings = true;
      # Leave ssl_early_data off (the nginx default). CVE-2026-132779 is a
      # CPU loop in the early-data path, fixed only in 1.30.8 / 1.31.10.

      virtualHosts = {
        # Landing page. Also the default server, so unknown Host headers and
        # bare-IP requests land here
        ${cfg.domain} = {
          default = true;
          serverAliases = [ "www.${cfg.domain}" ];
          forceSSL = true;
          enableACME = true;
          root = flakeInputs.glop-www.legacyPackages.${pkgs.stdenv.hostPlatform.system}.erowiki-net.webroot;
        };
      };
    };
  };
}
