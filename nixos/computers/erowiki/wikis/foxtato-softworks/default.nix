{ config, ... }:
let
  inherit (config.erowiki) domain;
  inherit (config.erowiki.wikis.foxtato-softworks) hostName;
in
{
  erowiki.wikis.foxtato-softworks = {
    siteName = "Historica of Lovely Fate";
    logo = "/w/images/logo.png";
    defaultSkin = "cosmos";
    footerLinks = [
      {
        name = "Discord";
        url = "https://discord.com/invite/t6WyVJz";
      }
      {
        name = "SubscribeStar(MC)";
        url = "https://subscribestar.adult/magical-camp-games";
      }
      {
        name = "Patreon(MC)";
        url = "https://www.patreon.com/HLFMagicalCamp";
      }
      {
        name = "Kofi(LBA)";
        url = "https://ko-fi.com/W7W1JPDL";
      }
    ];
    # Carried over from the Docker setup, so that nobody is logged out.
    requiredSecrets = [
      "wgSecretKey"
      "wgUpgradeKey"
      "wgAuthenticationTokenVersion"
    ];
  };

  services.nginx.virtualHosts = {
    # Old name for the wiki. Redirect everything, path included.
    "magicalcamp.${domain}" = {
      forceSSL = true;
      enableACME = true;
      globalRedirect = hostName;
      redirectCode = 308;
    };

    # Under Docker the wiki lived at the web root ($wgScriptPath = ""), so links
    # out in the world look like /index.php/Page and /images/a/ab/File.png.
    # Scripts are served from /w/ and articles from /wiki/ now, so send the old
    # shapes there. Matched against $request_uri because it is still
    # percent-encoded (and includes the query string). A location capture is
    # decoded, which breaks titles containing ?, # or %.
    ${hostName}.locations = {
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
}
