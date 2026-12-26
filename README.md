# Personal Nix Flake

### Layout

- `nixos/computers/`: Per-host configuration.
- `nixos/modules/`: Reusable NixOS modules.
- `nixos/profiles/`: Optional groups of related configuration.
- `pkgs/`: Local packages.
- `apps.nix`: Runnable flake applications.
- `overlay.nix`: Package overrides and additions.

### TODO

- Configure Sway idle and suspend locking.
- Add flake checks for NixOS and Disko outputs.

### Formatting

```sh
nix fmt
```

### erowiki droplet

`nixos/computers/erowiki` is the DigitalOcean droplet behind erowiki.net: the
landing page, the Foxtato Softworks wiki (MediaWiki + MariaDB), and the
magicalcamp redirect. Nothing in it is specific to one droplet. Addresses come
from the droplet metadata service at boot
(`nixos/modules/digitalocean_network.nix`), so the same system goes onto a
test droplet or production.

Create a droplet from a stock Ubuntu image with IPv6 on (DO does not allow IPv6
on custom images), then replace Ubuntu with `do-base`, which has little more
than ssh and nix on it. This **wipes the droplet** and reboots it. If it fails,
rebuild the droplet from the DO control panel and run it again:

```sh
nix run .#nixosConfigurations.do-base.config.system.build.disk-overwrite-script -- root@<droplet-ip>
ssh-keygen -R <droplet-ip>
```

From here on the ssh keys are the ones in `do-base/droplet.nix`.

Then deploy erowiki, the same way for the first time and every later one. It is
built here; the droplet downloads what it can from cache.nixos.org and only the
rest is uploaded (`-C` compresses that):

```sh
NIX_SSHOPTS=-C nixos-rebuild switch --flake .#erowiki --target-host root@<droplet-ip> --use-substitutes
```

After the first deploy, install the secrets (below).

#### Secrets (by hand, not in the repo or the nix store)

In `/var/lib/mediawiki-secrets/`:

- `admin-password`: only read by `install.php` on an empty database.
- `secrets.php`: `$wgSecretKey`, `$wgTurnstileSiteKey`,
  `$wgTurnstileSecretKey`, `$wgUpgradeKey` and `$wgAuthenticationTokenVersion`
  from the old `LocalSettings.php` (changing the first or last one logs
  everyone out).

They are not deployed, so `mediawiki-init` fails (and `nixos-rebuild` reports
it) until they exist. Copy both files in as root, then:

```sh
systemd-tmpfiles --create   # makes them root:nginx 0640, as every boot does
systemctl restart mediawiki-init
```

#### Moving the wiki over from the Docker setup

1. On the old host, set `$wgReadOnly = 'The wiki is moving to a new server.';`
   in `LocalSettings.php` before taking the final snapshot. Keep the old wiki
   read-only through the DNS cutover so edits and uploads don't get left behind.
2. On the old host, take the database dump and copy the uploads:
   `docker exec magicalcamp_database_1 mariadb-dump --single-transaction my_wiki > wiki.sql`
   plus `/root/docker/magicalcamp/images/`.
3. On the new host, load it into an empty database, so no tables from the
   fresh 1.46 install are left for `update.php` to trip over (the database is
   named `mediawiki` now; a single-database dump has no `USE`):

   ```sh
   systemctl stop phpfpm-mediawiki
   mariadb -e 'DROP DATABASE mediawiki; CREATE DATABASE mediawiki'
   mariadb mediawiki < wiki.sql
   ```
4. Copy the contents of `images/` into `/var/lib/mediawiki/uploads/` and
   `chown -R mediawiki:nginx` it.
5. `systemctl restart mediawiki-init` runs `update.php` for the 1.43 -> 1.46
   schema changes. Then `systemctl start phpfpm-mediawiki`.

Old URLs (`/index.php/Page`, `/images/...`) redirect to the module's
`/wiki/Page` and `/w/images/...` layout.

#### Network

`do-network.service` renders `/etc/systemd/network/10-do-public.network` from
metadata and reloads networkd only when the result differs from what is
there. To see what it would change without changing anything:

```sh
DO_NETWORK_DRY_RUN=1 do-network
```

Firewall ports are opened by the service that listens on them (openssh opens
22 itself, `web.nix` opens 80/443), not by the host or the network module.

### Setting up the playground image in a VM

It is nice to have a VM that I can just try out random configs in and having the ability to start from scratch to keep things clean is great to have. Without going through the nixos handbook to install nixos, I have found some random resources online showing how to use this nixos-anywhere repo to do the install. It seems to be about the easiest solution to just drop an install onto a disk that follows some disko config.

1. Make the ISO to boot in the VM
  * nix build .#nixosConfigurations.playground.config.system.build.images.iso-installer --out-link iso
1. Boot the VM with the iso above
  * nix run .#playground-vm -- --iso iso/iso/*.iso
  * The first run prompts for the maximum size of the persistent virtual disk
1. From the installer shell, provision the disk and install the system
  * sudo install-image
1. Reboot into the installed system
1. First boot, take care of a couple things
  * change the user password

Later boots do not need the installer image:

```sh
nix run .#playground-vm
```

Alternatively, `nixos-anywhere` can provision and install the system over SSH:

```sh
nix run github:nix-community/nixos-anywhere -- \
  --flake '.#playground' \
  --target-host nixos@localhost \
  --ssh-port 2222 \
  --post-kexec-ssh-port 2222
```
