# Bundle a package's closure into one self-mounting executable that runs on
# hosts without Nix (e.g. TrueNAS SCALE). See ./launcher.sh for the runtime side.
#
#   squashfsBundle { drv = pkgs.nas-verify; }
{
  lib,
  runCommand,
  closureInfo,
  squashfsTools,
  bashNonInteractive,
  pkgsStatic,
}:

{
  drv,
  exe ? lib.getExe drv,
  name ? "${drv.pname or drv.name}-bundle",
  # Bytes reserved for the launcher script (a multiple of 4096)
  launcherSize ? 8192,
  comp ? "zstd -Xcompression-level 19",
  # squashfs block size; larger blocks compress noticeably better
  blockSize ? "1M",
  # mksquashfs -wildcards patterns ("..." = at any depth) for files that are
  # never needed at runtime: build-time artifacts, docs, translations, and the
  # optimized-bytecode copies Python only loads under -O/-OO
  exclude ? [
    "... *.a"
    "... include"
    "... pkgconfig"
    "... cmake"
    "... share/man"
    "... share/doc"
    "... share/info"
    "... share/gtk-doc"
    "... share/locale"
    "... share/i18n"
    "... *.opt-1.pyc"
    "... *.opt-2.pyc"
    "... config-3.*-*-linux-gnu"
  ],
  # Added to exclude, to keep the defaults
  extraExclude ? [ ],
}:

assert lib.assertMsg (
  lib.mod launcherSize 4096 == 0
) "squashfsBundle: launcherSize must be a multiple of 4096";

let
  closure = closureInfo {
    rootPaths = [
      drv
      # The launcher cds into $PWD with this after chroot. Non-interactive, so
      # it is usually the same bash the program's own wrappers already use.
      bashNonInteractive
    ];
  };
  # Static, so it runs on the host before anything from the image is available
  squashfuse = "${pkgsStatic.squashfuse}/bin/squashfuse_ll";
  excludes = exclude ++ extraExclude;
  excludeArgs = lib.optionalString (excludes != [ ]) "-wildcards -e ${lib.escapeShellArgs excludes}";
in
runCommand name
  {
    nativeBuildInputs = [ squashfsTools ];
    meta.mainProgram = name;
  }
  ''
    # Store paths at the image root, so it mounts directly at /nix/store
    mksquashfs $(cat ${closure}/store-paths) image.squashfs \
      -keep-as-directory -all-root -no-xattrs -comp ${comp} -b ${blockSize} \
      ${excludeArgs}

    cp ${squashfuse} fuse.bin
    chmod u+w fuse.bin
    fuseBlocks=$(( ($(stat -c %s fuse.bin) + 4095) / 4096 ))
    truncate -s $((fuseBlocks * 4096)) fuse.bin

    substitute ${./launcher.sh} launcher.sh \
      --subst-var-by fuseOffset ${toString launcherSize} \
      --subst-var-by fuseBlocks $fuseBlocks \
      --subst-var-by imageOffset $(( ${toString launcherSize} + fuseBlocks * 4096 )) \
      --subst-var-by bash ${bashNonInteractive}/bin/bash \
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
