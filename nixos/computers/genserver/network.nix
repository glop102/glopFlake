{
  config,
  lib,
  ...
}:
{
  config = {
    services.openssh.enable = true;
    # Join the tailnet once with `sudo tailscale up`, then restart tailscaled-set
    # because joining resets the flags.
    services.tailscale = {
      enable = true;
      # Keep the LAN, and so the NFS mounts, reachable when using an exit node.
      extraSetFlags = [ "--exit-node-allow-lan-access" ];
    };
    # Use systemd for networking
    services.resolved.enable = true;
    networking.useDHCP = false;
    systemd.network.enable = true;

    systemd.network.networks."40-enp7s0" = {
      matchConfig.Name = "enp7s0";
      networkConfig = {
        IPv6AcceptRA = true;
        DHCP = "yes";
      };
    };
  };
}
