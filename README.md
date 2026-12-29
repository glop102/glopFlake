# Personal Nix Flake

### Layout

- `nixos/computers/`: Per-host configuration.
  - [erowiki deployment and migration](nixos/computers/erowiki/README.md)
  - [glopmail deployment and migration](nixos/computers/glopmail/README.md)
  - [playground VM image](nixos/computers/playground/README.md)
- `nixos/modules/`: Reusable NixOS modules.
- `nixos/profiles/`: Optional groups of related configuration.
- `pkgs/`: Local packages.
- `overlay.nix`: Package overrides and additions.

### TODO

- Add Beszel for live metrics (CPU, RAM, disk) on glopmail, erowiki and
  TerminalDogma, with the hub on TerminalDogma.
- Add Gatus to ~~glopmail~~ and erowiki for up/down checks and alerts. Each checks the
  other's public services and its Gatus, and TerminalDogma.
- Configure Sway idle and suspend locking.
- Add flake checks for NixOS and Disko outputs.
- `pkgs/squashfs-bundle`: make the launcher need only `/bin/sh` from the host.
  It currently uses the host's bash, util-linux (`unshare`, `mount`, `umount`)
  and coreutils (`dd`, `chroot`, `env`, ...). Embed a static busybox next to
  `squashfuse_ll` and rewrite the launcher header in POSIX sh, extracting
  busybox with `dd`/`tail -c` before using it for the rest.

### Formatting

```sh
nix fmt
```
