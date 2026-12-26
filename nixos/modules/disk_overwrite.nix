{
  config,
  lib,
  pkgs,
  modulesPath,
  ...
}:
# Turn a running Linux host into this system by streaming its disk image over
# the disk the host is running from, then rebooting into it:
#
#   nix run .#nixosConfigurations.<name>.config.system.build.disk-overwrite-script -- root@<host>
let
  disk = builtins.head config.boot.loader.grub.devices;
  image = import (modulesPath + "/../lib/make-disk-image.nix") {
    inherit config lib pkgs;
    format = "raw";
    copyChannel = false;
    postVM = ''
      stat -c %s $diskImage > $out/size
      sha256sum < $diskImage | cut -d' ' -f1 > $out/sha256
      gzip $diskImage
    '';
  };
in
{
  options.glopFlake.diskOverwriteScript = lib.mkEnableOption "system.build.disk-overwrite-script, which replaces a running host's disk with this system";
  config = lib.mkIf config.glopFlake.diskOverwriteScript {
    # Everything on the host runs from busybox in /run (noexec on Ubuntu), since
    # its own programs are being overwritten. The old partitions are made
    # read-only first, or their filesystems keep writing into the new image.
    system.build.disk-overwrite-script = pkgs.writeShellScriptBin "disk-overwrite" ''
      set -e
      scp ${pkgs.pkgsStatic.busybox}/bin/busybox "$1:/run/busybox"
      ${lib.getExe pkgs.pv} ${image}/nixos.img.gz | ssh "$1" "mount -o remount,exec /run; exec /run/busybox sh -c '
        b=/run/busybox
        echo u > /proc/sysrq-trigger; \$b sleep 2
        for p in ${disk}?*; do \$b blockdev --setro \$p; done
        \$b gunzip -c | \$b dd of=${disk} bs=1M iflag=fullblock conv=fsync
        echo verifying checksum
        echo 3 > /proc/sys/vm/drop_caches
        sum=\$(\$b head -c $(cat ${image}/size) ${disk} | \$b sha256sum | \$b cut -d\" \" -f1)
        [ \$sum = $(cat ${image}/sha256) ] || { echo checksum mismatch, not rebooting; exit 1; }
        echo verified, rebooting
        (\$b sleep 2; echo b > /proc/sysrq-trigger) >/dev/null 2>&1 &
      '"
    '';
  };
}
