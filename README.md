# Personal Nix Flake

### Layout

- `nixos/computers/`: Per-host configuration.
  - [erowiki deployment and migration](nixos/computers/erowiki/README.md)
  - [glopmail deployment and migration](nixos/computers/glopmail/README.md)
- `nixos/modules/`: Reusable NixOS modules.
- `nixos/profiles/`: Optional groups of related configuration.
- `pkgs/`: Local packages.
- `overlay.nix`: Package overrides and additions.

### TODO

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

### Playground VM

`playground` is a throwaway system for trying out configs. Build its disk image
and boot it with any UEFI VM:

```sh
nix build .#nixosConfigurations.playground.config.system.build.images.raw-efi
```

The image in `result/` is read-only, so copy it somewhere writable first. Grow
the copy with `truncate -s 40G <image>` for more space; the root filesystem fills
the disk at boot. The login is `glop102` / `password`.
