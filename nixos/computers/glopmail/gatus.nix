{
  config,
  lib,
  pkgs,
  ...
}:
# Up/down checks with a status page, at http://glopmail:8080 on the tailnet only.
let
  port = 8080;
  # The full name, because this host has no search domain for the tailnet.
  terminaldogma = "terminaldogma.tail1371c0.ts.net";

  certificateValid = "[CERTIFICATE_EXPIRATION] > 168h";

  # A page that has to load, contain some text, and have a valid certificate.
  page = group: name: url: text: {
    inherit group name url;
    conditions = [
      "[STATUS] == 200"
      "[BODY] == pat(*${text}*)"
      certificateValid
    ];
  };
  connects = group: name: url: {
    inherit group name url;
    conditions = [ "[CONNECTED] == true" ];
  };
  connectsTls = group: name: url: {
    inherit group name url;
    conditions = [
      "[CONNECTED] == true"
      certificateValid
    ];
  };

  # Gatus cannot run commands, so a timer runs these and pushes the results to it.
  tokenFile = "/run/gatus-push/token.env";
  pushed = name: {
    inherit name;
    group = "glopmail";
    token = "\${GATUS_PUSH_TOKEN}";
    # Fails when the timer stops reporting.
    heartbeat.interval = "15m";
  };
  pushChecks = pkgs.writeShellApplication {
    name = "gatus-push";
    runtimeInputs = [
      config.services.postfix.package
      config.systemd.package
      pkgs.coreutils
      pkgs.curl
      pkgs.jq
    ];
    text = ''
      # push <name> <problem>, where an empty problem means healthy
      push() {
        local success=true
        [ -z "$2" ] || success=false
        curl -sS --fail --max-time 10 --retry 3 --retry-connrefused -o /dev/null -X POST \
          -H @<(printf 'Authorization: Bearer %s' "$GATUS_PUSH_TOKEN") \
          --url-query "success=$success" --url-query "error=$2" \
          "http://127.0.0.1:${toString port}/api/v1/endpoints/glopmail_$1/external"
      }

      failed_units() {
        local units
        units=$(systemctl list-units --failed --output=json | jq -r 'map(.unit) | join(", ")') \
          || { echo "could not list units"; return; }
        [ -z "$units" ] || echo "failed: $units"
      }

      disk_space() {
        local space inodes
        { read -r _; read -r space inodes; } < <(df --output=pcent,ipcent /) \
          || { echo "could not read disk usage"; return; }
        if [ "''${space%\%}" -ge 85 ] || [ "''${inodes%\%}" -ge 85 ]; then
          echo "/ is $space full, inodes $inodes"
        fi
      }

      # Retrying for a while is normal, so only count mail that has waited 4 hours.
      mail_queue() {
        local stuck
        stuck=$(postqueue -j | jq -s 'map(select(.arrival_time < now - 4 * 3600)) | length') \
          || { echo "could not read the mail queue"; return; }
        [ "$stuck" -eq 0 ] || echo "$stuck messages waiting for over 4 hours"
      }

      status=0
      push failed-units "$(failed_units)" || status=1
      push disk-space "$(disk_space)" || status=1
      push mail-queue "$(mail_queue)" || status=1
      exit "$status"
    '';
  };
in
{
  services.gatus = {
    enable = true;
    environmentFile = tokenFile;
    settings = {
      web.port = port;
      # Keep the history across restarts.
      storage = {
        type = "sqlite";
        path = "/var/lib/gatus/data.db";
        maximum-number-of-results = 1500; # 5 days of checks every 5 minutes
      };
      ui = {
        title = "glop status";
        header = "glop status";
        default-sort-by = "group";
      };
      endpoints = map (endpoint: { interval = "5m"; } // endpoint) [
        (page "glopmail" "website" "https://www.glop.tech/" "GlopTech")
        (page "glopmail" "webmail" "https://mail.glop.tech/" "Roundcube Webmail Login")
        (connectsTls "glopmail" "smtp" "starttls://www.glop.tech:25")
        (connectsTls "glopmail" "submissions" "tls://www.glop.tech:465")
        (connectsTls "glopmail" "imaps" "tls://www.glop.tech:993")

        (page "erowiki" "landing page" "https://erowiki.net/" "EroWiki")
        # The front page goes through PHP and the database, not only nginx.
        (page "erowiki" "wiki" "https://foxtato-softworks.erowiki.net/" "Historica of Lovely Fate")

        {
          # Answered by the TrueNAS middleware, not only its web server.
          group = "terminaldogma";
          name = "truenas";
          url = "https://${terminaldogma}/api/versions";
          client.insecure = true; # self-signed certificate
          conditions = [
            "[STATUS] == 200"
            "len([BODY]) > 0"
          ];
        }
        (connects "terminaldogma" "nfs" "tcp://${terminaldogma}:2049")
        (connects "terminaldogma" "smb" "tcp://${terminaldogma}:445")
      ];
      external-endpoints = map pushed [
        "failed-units"
        "disk-space"
        "mail-queue"
      ];
    };
  };

  # Everything it checks here, and DNS, or the first checks fail and stay red until
  # the next ones.
  systemd.services.gatus.after = [
    "unbound.service"
    "postfix.service"
    "dovecot.service"
    "nginx.service"
    "phpfpm-roundcube.service"
  ];

  # A push has to carry a token. Nothing else needs it, so make one up each boot.
  systemd.services.gatus-push-token = {
    description = "Generate the token for pushing to Gatus";
    requiredBy = [ "gatus.service" ];
    before = [ "gatus.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      RuntimeDirectory = "gatus-push";
      RuntimeDirectoryMode = "0700";
      RuntimeDirectoryPreserve = true;
      UMask = "0077";
    };
    # Keep an existing token, which the running Gatus is using.
    script = ''
      if [ ! -s ${tokenFile} ]; then
        echo "GATUS_PUSH_TOKEN=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')" > ${tokenFile}
      fi
    '';
  };

  systemd.services.gatus-push = {
    description = "Push local health checks to Gatus";
    after = [ "gatus.service" ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = lib.getExe pushChecks;
      EnvironmentFile = tokenFile;
    };
  };
  systemd.timers.gatus-push = {
    wantedBy = [ "timers.target" ];
    timerConfig.OnCalendar = "*:0/5";
  };

  # Not services.gatus.openFirewall, which would open it to the internet.
  networking.firewall.interfaces.tailscale0.allowedTCPPorts = [ port ];
}
