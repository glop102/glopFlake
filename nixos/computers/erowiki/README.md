# erowiki droplet

This is the DigitalOcean host behind erowiki.net: the landing page, the Foxtato
Softworks wiki (MediaWiki + MariaDB), and the magicalcamp redirect. Addresses
come from the [droplet metadata service](../../modules/digitalocean_network.nix)
at boot, so the same configuration works on a test or production droplet.

## Install and deploy

Create a droplet from a stock Ubuntu image with IPv6 on (DO does not allow IPv6
on custom images), then replace Ubuntu with `do-base`, which has little more
than ssh and nix on it. This **wipes the droplet** and reboots it. If it fails,
rebuild the droplet from the DO control panel and run it again. Run the flake
commands from the repository root:

```sh
nix run .#nixosConfigurations.do-base.config.system.build.disk-overwrite-script -- root@<droplet-ip>
ssh-keygen -R <droplet-ip>
```

From here on the ssh keys are the ones in [`profiles/droplet.nix`](../../profiles/droplet.nix).

Then deploy erowiki, the same way for the first time and every later one. It is
built locally; the droplet downloads what it can from cache.nixos.org and only
the rest is uploaded (`-C` compresses that):

```sh
NIX_SSHOPTS=-C nixos-rebuild switch --flake .#erowiki --target-host root@<droplet-ip> --use-substitutes
```

After the first deploy, [install the secrets](#secrets).

## Landing page

It is in the [glop-www](https://github.com/glop102/glop-www) repo, and is deployed
along with everything else. To publish a change, push it there, run
`nix flake update glop-www` here, then deploy as above.

## Secrets

Keep these in `/var/lib/mediawiki-secrets/` on the droplet, outside the
repository and the Nix store:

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

## Moving the wiki over from the Docker setup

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

## Network

NixOS configures IPv4 link-local so the droplet can reach the metadata service.
`do-network.service` writes the public NIC's addresses, gateways, and DNS to
`/etc/systemd/network/10-do-public.network.d/50-metadata.conf` and reloads
networkd only when the drop-in changes. To preview the changes:

```sh
DO_NETWORK_DRY_RUN=1 do-network
```

Firewall ports are opened by the service that listens on them (openssh opens
22 itself, [`web.nix`](web.nix) opens 80/443), not by the host or the network
module.
