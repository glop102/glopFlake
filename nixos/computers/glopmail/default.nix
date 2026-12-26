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
    ../do-base/droplet.nix
    flakeInputs.nixos-mailserver.nixosModules.default
  ];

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
    # Deliver user+tag to the inbox instead of a folder named "tag".
    lmtpSaveToDetailMailbox = false;
  };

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
  services.unbound.enable = true;

  services.roundcube = {
    enable = true;
    hostName = "mail.glop.tech";
    extraConfig = ''
      $config['imap_host'] = 'ssl://${config.mailserver.fqdn}';
      $config['smtp_host'] = 'ssl://${config.mailserver.fqdn}';
    '';
  };

  security.acme = {
    acceptTerms = true;
    defaults.email = "webmaster@glop.tech";
  };
  networking.firewall.allowedTCPPorts = [
    80
    443
    444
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
        root = "/var/www/html";
        locations."/webmail".return = "301 https://mail.glop.tech/";
      };
      # Replies with the caller's IPv6 address.
      ip-echo = {
        listen = [
          {
            addr = "[::]";
            port = 444;
          }
        ];
        locations."/".return = ''200 "$remote_addr\n"'';
      };
    };
  };

  nix.gc = {
    automatic = true;
    options = "--delete-older-than 14d";
  };
}
