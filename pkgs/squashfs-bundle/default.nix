# Bundle a package's closure into one self-mounting executable that runs on
# hosts without Nix (e.g. TrueNAS SCALE). See ./launcher.sh for the runtime side.
#
#   squashfsBundle { drv = pkgs.nas-verify; }
{
  lib,
  runCommand,
  closureInfo,
  squashfsTools,
  bash,
  pkgsStatic,
}:

{
  drv,
  exe ? lib.getExe drv,
  name ? "${drv.pname or drv.name}-bundle",
  # Bytes reserved for the launcher script (a multiple of 4096)
  launcherSize ? 8192,
  comp ? "zstd -Xcompression-level 19",
}:

let
  closure = closureInfo {
    rootPaths = [
      drv
      bash # the launcher cds into $PWD with this after chroot
    ];
  };
  # Static, so it runs on the host before anything from the image is available
  squashfuse = "${pkgsStatic.squashfuse}/bin/squashfuse_ll";
in
runCommand name
  {
    nativeBuildInputs = [ squashfsTools ];
    meta.mainProgram = name;
  }
  ''
    # Store paths at the image root, so it mounts directly at /nix/store
    mksquashfs $(cat ${closure}/store-paths) image.squashfs \
      -keep-as-directory -all-root -no-xattrs -comp ${comp}

    cp ${squashfuse} fuse.bin
    chmod u+w fuse.bin
    fuseBlocks=$(( ($(stat -c %s fuse.bin) + 4095) / 4096 ))
    truncate -s $((fuseBlocks * 4096)) fuse.bin

    substitute ${./launcher.sh} launcher.sh \
      --subst-var-by fuseOffset ${toString launcherSize} \
      --subst-var-by fuseBlocks $fuseBlocks \
      --subst-var-by imageOffset $(( ${toString launcherSize} + fuseBlocks * 4096 )) \
      --subst-var-by bash ${bash}/bin/bash \
      --subst-var-by entry ${exe}

    size=$(stat -c %s launcher.sh)
    if [ "$size" -gt ${toString launcherSize} ]; then
      echo "launcher is $size bytes, larger than launcherSize ${toString launcherSize}" >&2
      exit 1
    fi
    truncate -s ${toString launcherSize} launcher.sh

    mkdir -p $out/bin
    cat launcher.sh fuse.bin image.squashfs > $out/bin/${name}
    chmod +x $out/bin/${name}
  ''
