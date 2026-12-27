# erowiki droplet

This is the DigitalOcean host behind erowiki.net: the landing page, the Foxtato
Softworks wiki (MediaWiki + MariaDB), and the magicalcamp redirect. Addresses
come from the [droplet metadata service](../../modules/digitalocean_network.nix)
at boot, so the same configuration works on a test or production droplet.

## TODO

- **Receive mail for erowiki.net on [glopmail](../glopmail/README.md):** nothing
  does today, although the wiki gives `webmaster@erowiki.net` as its contact. It
  does not depend on the wiki move.
  - Add `erowiki.net` to `mailserver.domains`, and `webmaster@erowiki.net` to the
    alias file on the server.
  - DNS for `erowiki.net`: MX `10 www.glop.tech.`, SPF `v=spf1 mx ~all`, DMARC
    `v=DMARC1; p=none; rua=mailto:webmaster@glop.tech`, and DKIM at
    `mail._domainkey` from `/var/dkim/erowiki.net.mail.txt`, which the first deploy
    creates. Back up the key next to it, and add it to glopmail's README.
  - No `mail.erowiki.net` is needed. Keep the current records until the old droplet
    is gone, because its certificate includes that name.
- **Join Tailscale**, with access locked down first: this is a public web server,
  and the default policy lets every device reach every other one. Replace the
  allow-all rule with these, and keep the relay grant from
  [glopmail's README](../glopmail/README.md#tailscale):

  ```json
  "tagOwners": { "tag:erowiki": ["autogroup:admin"] },
  "grants": [
    { "src": ["autogroup:member"], "dst": ["*"], "ip": ["*"] },
    { "src": ["tag:erowiki"], "dst": ["<glopmail Tailscale IP>"], "ip": ["tcp:465"] }
  ]
  ```

  Join with `--advertise-tags=tag:erowiki`, then check that erowiki cannot reach
  anything else on the tailnet.
- **Send mail from the wiki**, through glopmail over Tailscale. It is off
  (`$wgEnableEmail`), so there are no password resets. The current droplet cannot
  reach glopmail on 25, 465 or 587 over the internet, most likely because
  DigitalOcean blocks SMTP.
  - Point `www.glop.tech` at glopmail's Tailscale IP with `networking.hosts`, so
    that the name matches its certificate.
  - Add a `noreply@erowiki.net` account on glopmail, and put `$wgSMTP` with its
    password in `secrets.php`.
  - Leave `$wgEnableUserEmail` off, or spam accounts can send mail through it.
- **Off-server backups:** have TerminalDogma pull them over Tailscale, so that
  erowiki needs no access to it. [What to back up](#backups).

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

## Backups

The database is dumped every night to `/var/backup/mysql/mediawiki.gz`, but that
is on the droplet itself, only keeps the last night, and leaves out the uploads
in `/var/lib/mediawiki/uploads` and the [secrets](#secrets). There is no
off-server backup yet.

## Moving the wiki over from the Docker setup

Use a new droplet and leave the old one running, so that going back only takes a
DNS change. Steps 2 to 4 can be rehearsed beforehand without step 1.

```sh
old=root@<old-ip>
new=root@<new-ip>
```

1. A day ahead, lower the TTL of the A and AAAA records of `erowiki.net` and
   `www.erowiki.net` (the wiki names are CNAMEs to `www`). [Deploy](#install-and-deploy)
   the new droplet and [install the secrets](#secrets). Its certificates fail
   until DNS points at it; that is expected.

   On the day, make the old wiki read-only, and keep it that way so edits and
   uploads don't get left behind. Append to the file rather than using an editor:
   it is bind-mounted, and an editor may replace it with a new file that the
   container does not see.

   ```sh
   ssh $old "echo \"\\\$wgReadOnly = 'The wiki is moving to a new server.';\" >> /root/docker/magicalcamp/LocalSettings.php"
   ```

   Check that a logged-in edit is refused, then take a DigitalOcean snapshot.
2. Dump the database. Check that the last line says `Dump completed`: a failed
   dump leaves an empty or partial file, and the next step drops the database.

   ```sh
   ssh $old "docker exec magicalcamp_database_1 sh -c 'MYSQL_PWD=\$MYSQL_PASSWORD exec mariadb-dump -u\$MYSQL_USER --single-transaction my_wiki'" > wiki.sql
   tail -n 1 wiki.sql
   ```

   It contains password hashes and email addresses, so delete it afterwards.
3. Load it into an empty database, so no tables from the fresh 1.46 install are
   left for `update.php` to trip over (the database is named `mediawiki` now; a
   single-database dump has no `USE`):

   ```sh
   ssh $new "systemctl stop phpfpm-mediawiki && mariadb -e 'DROP DATABASE mediawiki; CREATE DATABASE mediawiki'"
   ssh $new mariadb mediawiki < wiki.sql
   ```
4. Copy the uploads, then let `mediawiki-init` run `update.php` for the
   1.43 -> 1.46 schema changes:

   ```sh
   ssh $old 'tar -C /root/docker/magicalcamp/images -cf - .' | ssh $new 'tar -C /var/lib/mediawiki/uploads -xf - && chown -R mediawiki:nginx /var/lib/mediawiki/uploads'
   ssh $new 'systemctl restart mediawiki-init && systemctl start phpfpm-mediawiki'
   ```
5. Before touching DNS, point the names at the new droplet in your own
   `/etc/hosts` and accept the self-signed certificate. Check the logo, an
   infobox, images, search, logging in, an edit, an upload, and an old
   `/index.php/Page` link.
6. Change the A **and** AAAA records of `erowiki.net` and `www.erowiki.net`, and
   remove the `/etc/hosts` lines. Once the new addresses resolve, get the real
   certificates instead of waiting for the daily timer:

   ```sh
   ssh $new 'systemctl start acme-order-renew-{erowiki.net,foxtato-softworks.erowiki.net,magicalcamp.erowiki.net}.service; systemctl --failed'
   ```

   Then sign up a test account, to check that Turnstile works.
7. Keep the old droplet, still read-only, until the new one has run for a while.
   Then delete it, and the unused `mail.erowiki.net` records.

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
