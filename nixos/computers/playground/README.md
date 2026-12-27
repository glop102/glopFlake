# playground VM

`playground` is a throwaway system for trying out configs. Build its disk image
and boot it with any UEFI VM:

```sh
nix build .#nixosConfigurations.playground.config.system.build.images.raw-efi
```

The image in `result/` is read-only, so copy it somewhere writable first. Grow
the copy with `truncate -s 40G <image>` for more space; the root filesystem fills
the disk at boot. The login is `glop102` / `password`.
