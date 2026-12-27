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

        # Old name for the wiki. Redirect everything, path included.
        "magicalcamp.${cfg.domain}" = {
          forceSSL = true;
          enableACME = true;
          globalRedirect = "foxtato-softworks.${cfg.domain}";
          redirectCode = 308;
        };

        # The wiki vhost itself is created by services.mediawiki (wiki.nix);
        # TLS and the legacy-URL redirects are layered on here.
        "foxtato-softworks.${cfg.domain}" = {
          forceSSL = true;
          enableACME = true;
          redirectCode = 308;
          extraConfig = ''
            client_max_body_size 21M;
          '';
          locations = {
            # Under Docker the wiki lived at the web root ($wgScriptPath = ""),
            # so links out in the world look like /index.php/Page and
            # /images/a/ab/File.png. The NixOS module serves scripts from /w/
            # and articles from /wiki/, so send the old shapes there.
            # Matched against $request_uri because it is still percent-encoded
            # (and includes the query string). A location capture is decoded,
            # which breaks titles containing ?, # or %.
            "^~ /index.php/".extraConfig = ''
              if ($request_uri ~ "^/index\.php/(.*)$") {
                return 308 /wiki/$1;
              }
              return 404;
            '';
            "~ ^/(index|api|load|rest|thumb|opensearch_desc|img_auth)\\.php$".return = "308 /w$request_uri";
            "^~ /rest.php/".return = "308 /w$request_uri";
            "^~ /images/".return = "301 /w$request_uri";
          };
        };
      };
    };
  };
}
