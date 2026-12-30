# erowiki droplet

This is the DigitalOcean host behind erowiki.net: the landing page, the wikis
(MediaWiki + MariaDB; only Foxtato Softworks so far), and the magicalcamp redirect. Addresses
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
- **Join Tailscale**, with the same full access as the other machines. Turn off key
  expiry in the admin console, or it drops off the tailnet when the key expires.
- **Send mail from the wiki**, through glopmail over Tailscale. It is off
  (`$wgEnableEmail`), so there are no password resets. The current droplet cannot
  reach glopmail on 25, 465 or 587 over the internet, most likely because
  DigitalOcean blocks SMTP.
  - Point `www.glop.tech` at glopmail's Tailscale IP with `networking.hosts`, so
    that the name matches its certificate.
  - Add a `noreply@erowiki.net` account on glopmail, and put `$wgSMTP` with its
    password in each wiki's [secrets](#secrets) file.
  - Leave `$wgEnableUserEmail` off, or spam accounts can send mail through it.
- **Off-server backups:** have TerminalDogma pull them over Tailscale.
  [What to back up](#backups).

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

## Wikis

Each wiki is a directory in [`wikis/`](wikis) and a subdomain of the same name.
They share one MediaWiki, so the version, extensions and installed skins are the
same for all of them ([`wiki.nix`](wiki.nix)), as are the settings in
[`wiki-common.php`](wiki-common.php). The database, uploads, accounts, secrets and
the options in `wikis/<name>/default.nix` are separate.

They also share one PHP service, which only starts once every wiki is set up
correctly. If one has a [secret](#secrets) missing or fails its database update,
**all of them stay down** (502) until it is fixed, while the landing page keeps
working. `journalctl -u mediawiki-init` says what is wrong.

To add one called `example`:

1. Create `wikis/example/default.nix`:

   ```nix
   {
     erowiki.wikis.example = {
       siteName = "Example Wiki";
     };
   }
   ```

   `logo`, `defaultSkin` and `footerLinks` are optional. For anything else, point
   `settings` at a PHP file, starting with `<?php`. All the options are in
   [`wiki.nix`](wiki.nix).

2. Add `./wikis/example` to the imports in [`default.nix`](default.nix), and
   `git add` the new files, or the flake does not see them.
3. Allow the hostname in Cloudflare Turnstile, and copy its [secrets](#secrets)
   file to the droplet. Do this before deploying, or the other wikis go down too.
4. Point `example.erowiki.net` at the droplet in DNS, then
   [deploy](#install-and-deploy). This creates the database and an `admin` account,
   with its password in `/var/lib/mediawiki/example/admin-password`.
5. Add it to the checks in glopmail's [`gatus.nix`](../glopmail/gatus.nix).

Maintenance scripts need to be told which wiki to use:
`mediawiki-run showSiteStats --wiki example`.

## Secrets

Keep these in `/var/lib/mediawiki-secrets/<wiki>.php` on the droplet, outside the
repository and the Nix store. It is a PHP file, starting with `<?php`:

- `$wgTurnstileSiteKey` and `$wgTurnstileSecretKey`: the captcha does not work
  without them, so nobody could sign up.
- For `foxtato-softworks`, also `$wgSecretKey`, `$wgUpgradeKey` and
  `$wgAuthenticationTokenVersion` from the old `LocalSettings.php` (changing the
  first or last one logs everyone out). A new wiki gets its own `$wgSecretKey`.

Every one of these has to be set (`requiredSecrets` in the wiki's options), or no
wiki starts. They are not deployed, so the first deploy to a new droplet reports
that `mediawiki-init` failed; that is expected. Copy the file in as root, then:

```sh
systemd-tmpfiles --create         # makes it root:mediawiki 0640, as every boot does
systemctl start phpfpm-mediawiki  # runs mediawiki-init first if it has not succeeded
```

For a wiki that is not deployed yet, only copy the file in: the deploy does the
rest.

## Backups

Each database is dumped every night to `/var/backup/mysql/wiki_<name>.gz`, but that
is on the droplet itself, only keeps the last night, and leaves out the uploads
in `/var/lib/mediawiki/<wiki>/uploads`, the generated `/var/lib/mediawiki/secret.key`
and the [secrets](#secrets). There is no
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
   the new droplet and [install the secrets](#secrets); the wiki does not start
   before that. Its certificates fail until DNS points at it; that is expected.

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
   left for `update.php` to trip over (the database is named `wiki_foxtato_softworks`
   now; a single-database dump has no `USE`):

   ```sh
   ssh $new "systemctl stop phpfpm-mediawiki && mariadb -e 'DROP DATABASE wiki_foxtato_softworks; CREATE DATABASE wiki_foxtato_softworks'"
   ssh $new mariadb wiki_foxtato_softworks < wiki.sql
   ```
4. Copy the uploads, then let `mediawiki-init` run `update.php` for the
   1.43 -> 1.46 schema changes:

   ```sh
   ssh $old 'tar -C /root/docker/magicalcamp/images -cf - .' | ssh $new 'tar -C /var/lib/mediawiki/foxtato-softworks/uploads -xf - && chown -R mediawiki:mediawiki /var/lib/mediawiki/foxtato-softworks/uploads'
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
