{
  config,
  lib,
  pkgs,
  ...
}:
# DigitalOcean does not do DHCP or router advertisements for the public
# interface; cloud-init normally reads the addresses from the metadata service
# and writes them out as static config. This does the same for networkd, so
# one system closure works on any droplet with no per-droplet values.
#
# NixOS configures IPv4 link-local so networkd can reach 169.254.169.254
# on first boot. do-network.service writes a drop-in for the public NIC
# with the addresses, routes and DNS from metadata. The drop-in persists so
# later boots can use the last-known settings while metadata is refreshed.
#
# Only addressing lives here. Firewall ports belong to whatever service
# listens on them.
let
  publicNetwork = "10-do-public";
  target = "/etc/systemd/network/${publicNetwork}.network.d/50-metadata.conf";
  linkLocalNetwork = {
    matchConfig.Type = "ether";
    networkConfig = {
      LinkLocalAddressing = "ipv4";
      IPv6AcceptRA = false;
    };
    linkConfig.RequiredForOnline = "no";
  };

  script = pkgs.writeShellApplication {
    name = "do-network";
    runtimeInputs = with pkgs; [
      coreutils
      curl
      diffutils
      jq
      systemd
    ];
    text = ''
      # For testing:
      #   DO_NETWORK_DRY_RUN=1 do-network   show what would change, change nothing
      #   DO_METADATA_JSON=file             read a saved v1.json instead of curl
      if [[ -n "''${DO_METADATA_JSON:-}" ]]; then
        json=$(<"$DO_METADATA_JSON")
      else
        # The link-local address takes a few seconds to pass duplicate
        # address detection on first boot, so retry for a while.
        json=""
        for _ in $(seq 60); do
          json=$(curl -fsS --max-time 3 http://169.254.169.254/metadata/v1.json) && break
          json=""
          sleep 1
        done
        if [[ -z "$json" ]]; then
          echo "metadata service unreachable; keeping existing network config" >&2
          exit 1
        fi
      fi

      rendered=$(jq -er '
        def present: . != null and . != "";
        def prefix:
          split(".")
          | map({"255": 8, "254": 7, "252": 6, "248": 5, "240": 4,
                 "224": 3, "192": 2, "128": 1, "0": 0}[.]
                // error("invalid IPv4 netmask octet: \(.)"))
          | add;

        .interfaces.public[0] as $nic
        | $nic.ipv4 as $ipv4
        | if ([$nic.mac, $ipv4.ip_address, $ipv4.netmask, $ipv4.gateway] | all(present)) then
            "# Written by do-network.service from DigitalOcean metadata.",
            "# Edits are overwritten whenever the metadata disagrees.",
            "[Match]",
            "MACAddress=\($nic.mac)",
            "",
            "[Link]",
            "RequiredForOnline=routable",
            "",
            "[Network]",
            "Address=\($ipv4.ip_address)/\($ipv4.netmask | prefix)",
            "Gateway=\($ipv4.gateway)",
            ($nic.ipv6
             | select([.ip_address, .cidr, .gateway] | all(present))
             | "Address=\(.ip_address)/\(.cidr)", "Gateway=\(.gateway)"),
            # The anchor address is what reserved IPs are routed to.
            ($nic.anchor_ipv4
             | select([.ip_address, .netmask] | all(present))
             | "Address=\(.ip_address)/\(.netmask | prefix)"),
            (.dns.nameservers[]? | "DNS=" + .)
          else
            error("metadata is missing the public IPv4 settings; keeping existing config")
          end
      ' <<<"$json")

      if [[ "$(cat ${target} 2>/dev/null)" == "$rendered" ]]; then
        echo "network config unchanged"
        exit 0
      fi

      echo "network config for ${target}:"
      diff -uN --label old --label new ${target} - <<<"$rendered" || true

      if [[ "''${DO_NETWORK_DRY_RUN:-0}" == 1 ]]; then
        echo "dry run: not installing or reloading"
        exit 0
      fi

      # reload reconfigures every link whose .network file is new or changed.
      # Waiting for the address is systemd-networkd-wait-online's job.
      install -D -m 0644 /dev/stdin ${target} <<<"$rendered"
      networkctl reload
    '';
  };
in
{
  options.glopFlake.digitalOceanNetwork.enable = lib.mkEnableOption "configuring the public NIC of a DigitalOcean droplet from its metadata service";

  config = lib.mkIf config.glopFlake.digitalOceanNetwork.enable {
    networking = {
      useDHCP = false;
      useNetworkd = true;
    };
    services.resolved.enable = true;

    systemd.network.networks = {
      ${publicNetwork} = linkLocalNetwork;
      # Once the drop-in narrows the public profile to one MAC, other NICs
      # keep link-local only. This also lets us recover if the cached MAC is stale.
      "90-do-bootstrap" = linkLocalNetwork;
    };

    systemd.services.do-network = {
      description = "Configure the public interface from DigitalOcean metadata";
      wantedBy = [
        "multi-user.target"
        "network-online.target"
      ];
      # wait-online then holds network-online.target until the public NIC is
      # routable (RequiredForOnline in the drop-in).
      before = [
        "systemd-networkd-wait-online.service"
        "network-online.target"
      ];
      after = [ "systemd-networkd.service" ];
      requires = [ "systemd-networkd.service" ];
      # Not restarted by switch; addresses only change if the droplet's
      # metadata does, and the next boot picks that up.
      restartIfChanged = false;
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = lib.getExe script;
      };
    };
    environment.systemPackages = [ script ];
  };
}
