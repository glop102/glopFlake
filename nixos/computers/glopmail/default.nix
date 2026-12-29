{
  config,
  flakeInputs,
  lib,
  pkgs,
  ...
}:
# The glop.tech DigitalOcean droplet: mail, webmail and a small static site.
# See the README for the files that have to be on the server before a deploy.
let
  aliases = "/var/lib/mail-aliases/aliases";
in
{
  imports = [
    flakeInputs.nixos-mailserver.nixosModules.default
    ./gatus.nix
  ];

  glopFlake.profile.droplet.enable = true;

  networking.hostName = "glopmail";
  system.stateVersion = "26.05";

  mailserver = {
    enable = true;
    stateVersion = 5;
    fqdn = "www.glop.tech"; # the MX and PTR name
    domains = [ "glop.tech" ];
    x509.useACMEHost = "www.glop.tech";
    accounts = lib.genAttrs [ "glop102@glop.tech" "webmaster@glop.tech" "other@glop.tech" ] (name: {
      hashedPasswordFile = "/var/lib/mail-secrets/${name}";
    });
    messageSizeLimit = 100 * 1024 * 1024;
    # Deliver user+tag to the inbox instead of a folder named "tag".
    lmtpSaveToDetailMailbox = false;
  };

  # rspamd rejects anything over 50 MB as spam unless its own limit is raised too.
  services.rspamd.locals."options.inc".text = "max_message = 110M;";

  # Aliases live in a file on the server, one "address destination" per line, so
  # they can change without a deploy. Accounts may send as their own aliases.
  services.postfix = {
    settings.main = {
      virtual_alias_maps = lib.mkAfter [ "hash:${aliases}" ];
      # DigitalOcean drops outbound SMTP over IPv6; trying it only adds delay.
      smtp_address_preference = "ipv4";
    };
    submissionsOptions.smtpd_sender_login_maps = lib.mkForce "hash:/etc/postfix/vaccounts,hash:${aliases}";
  };
  systemd.paths.mail-aliases = {
    wantedBy = [ "multi-user.target" ];
    pathConfig.PathChanged = aliases;
  };
  systemd.services.mail-aliases = {
    description = "Compile the mail aliases";
    wantedBy = [ "multi-user.target" ];
    # postmap needs the main.cf that postfix-setup writes.
    after = [ "postfix-setup.service" ];
    before = [ "postfix.service" ];
    serviceConfig = {
      Type = "oneshot";
      StateDirectory = "mail-aliases";
    };
    script = ''
      touch ${aliases}
      ${pkgs.postfix}/bin/postmap hash:${aliases}
    '';
  };

  # SNM needs a validating resolver, and DNS blocklists refuse queries from
  # DigitalOcean's shared ones.
  services.resolved.enable = lib.mkForce false;
  services.unbound = {
    enable = true;
    # Tailnet names come from Tailscale's own resolver, which answers even though
    # MagicDNS is off here.
    settings.forward-zone = [
      {
        name = "ts.net.";
        forward-addr = "100.100.100.100";
      }
    ];
  };

  # An exit node, and a peer relay for tailnet devices that cannot reach each
  # other directly. Which devices may use the relay is set in the tailnet policy;
  # see the README.
  services.tailscale = {
    enable = true;
    openFirewall = true;
    relayServerPort = 40000;
    # Keep using unbound; MagicDNS would replace it in resolv.conf.
    extraSetFlags = [
      "--accept-dns=false"
      "--advertise-exit-node"
    ];
    useRoutingFeatures = "server"; # IP forwarding, for the exit node
  };

  services.roundcube = {
    enable = true;
    hostName = "mail.glop.tech";
    extraConfig = ''
      $config['imap_host'] = 'ssl://${config.mailserver.fqdn}';
      $config['smtp_host'] = 'ssl://${config.mailserver.fqdn}';
      // log in as "name" instead of "name@glop.tech"
      $config['username_domain'] = 'glop.tech';
    '';
  };

  security.acme = {
    acceptTerms = true;
    defaults.email = "webmaster@glop.tech";
  };
  networking.firewall.allowedTCPPorts = [
    80
    443
  ];
  services.nginx = {
    enable = true;
    recommendedTlsSettings = true;
    virtualHosts = {
      "www.glop.tech" = {
        default = true;
        serverAliases = [ "glop.tech" ];
        enableACME = true;
        forceSSL = true;
        root = flakeInputs.glop-www.legacyPackages.${pkgs.stdenv.hostPlatform.system}.glop-tech.webroot;
        locations."/webmail".return = "301 https://mail.glop.tech/";
      };
    };
  };

  nix.gc = {
    automatic = true;
    options = "--delete-older-than 14d";
  };
}
