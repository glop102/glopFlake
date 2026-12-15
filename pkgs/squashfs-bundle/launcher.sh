#!/usr/bin/env bash
# Self-mounting bundle. Layout of this file:
#   [ this script, padded to @fuseOffset@ bytes ]
#   [ static squashfuse_ll, @fuseBlocks@ x 4 KiB blocks ]
#   [ squashfs image of a Nix closure, at byte @imageOffset@ ]
# It runs the program on a host without /nix:
#   1. enter a private mount namespace (as root, or via a user namespace if not)
#   2. build a new root on a tmpfs: every top-level entry of / is rbind-mounted
#      (or copied, for symlinks), plus an empty /nix/store
#   3. copy the embedded squashfuse_ll onto that tmpfs and use it to mount the
#      appended image at <newroot>/nix/store
#   4. chroot into it, cd back to $PWD and run the program
# Mounts live only in the namespace and are removed when the program exits.
# Needs /dev/fuse and host tools: bash, util-linux (unshare, mount, umount), coreutils.
set -euo pipefail

FUSE_OFFSET=@fuseOffset@
FUSE_BLOCKS=@fuseBlocks@
IMAGE_OFFSET=@imageOffset@
BASH_IN_STORE=@bash@
ENTRY=@entry@

self=$(readlink -f "${BASH_SOURCE[0]}")

if [[ -z ${NIXSQ_INNER:-} ]]; then
  if [[ $EUID -eq 0 ]]; then
    userns=()
  else
    userns=(--map-root-user) # FUSE can be mounted from a user namespace
  fi
  NIXSQ_INNER=1 NIXSQ_CWD=$PWD exec unshare "${userns[@]}" --mount --propagation private -- \
    "$BASH" "$self" "$@"
fi
unset NIXSQ_INNER
cwd=$NIXSQ_CWD
unset NIXSQ_CWD

root=$(mktemp -d "${TMPDIR:-/tmp}/nixsq.XXXXXX")
# shellcheck disable=SC2329 # invoked by the EXIT trap
cleanup() {
  # Unmounting the store makes squashfuse_ll exit
  umount "$root/nix/store" 2>/dev/null || umount -l "$root/nix/store" 2>/dev/null || true
  umount -l "$root" 2>/dev/null || true
  rmdir "$root" 2>/dev/null || true
}
trap cleanup EXIT

mount -t tmpfs -o mode=0755 nixsq "$root"
for entry in /* /.[!.]*; do
  [[ -e $entry || -L $entry ]] || continue
  name=${entry#/}
  [[ $name == nix ]] && continue # replaced by our store below
  if [[ -L $entry ]]; then
    cp -P "$entry" "$root/$name"
  elif [[ -d $entry ]]; then
    mkdir "$root/$name"
    mount --rbind "$entry" "$root/$name"
  else
    : >"$root/$name"
    mount --bind "$entry" "$root/$name"
  fi
done

mkdir -p "$root/nix/store"
# Our own tmpfs, so a noexec host /tmp doesn't matter
fuse=$root/nix/squashfuse_ll
dd if="$self" of="$fuse" bs=4096 skip=$((FUSE_OFFSET / 4096)) count="$FUSE_BLOCKS" status=none
chmod +x "$fuse"
if ! "$fuse" -o ro,offset="$IMAGE_OFFSET" "$self" "$root/nix/store"; then
  echo "nixsq: mounting the bundled image with squashfuse failed (is /dev/fuse present?)" >&2
  exit 1
fi

# Not exec'd, so the trap can unmount everything after.
set +e
# shellcheck disable=SC2016 # expanded by the inner bash
chroot "$root" "$BASH_IN_STORE" -c 'cd "$1" || exit 1; shift; exec "$@"' nixsq "$cwd" "$ENTRY" "$@"
status=$?
exit "$status"
