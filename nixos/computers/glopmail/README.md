# glopmail droplet

Mail for glop.tech, webmail at `mail.glop.tech`, and a small static site.
[nixos-mailserver](https://gitlab.com/simple-nixos-mailserver/nixos-mailserver)
(SNM) sets up Postfix, Dovecot and rspamd; webmail is Roundcube.

**Status:** running since 2026-12-26.

Never commit passwords, password hashes, the DKIM key or the alias list.

## TODO

- **Backups:** there are none yet. Planned: to TerminalDogma over Tailscale,
  which both ends have to [join](#tailscale) first. [What to back up](#state-on-the-server).
- **Alias management:** something easier than editing the file over ssh, such as
  a small web page. It should need a password to list aliases, not only to change
  them.
- **SPF and DMARC:** once sending has been stable for a while, change SPF from
  `?all` to `~all`, and later DMARC from `p=none` to `p=quarantine`. This makes
  it harder for others to send as glop.tech.

## Aliases

Edit `/var/lib/mail-aliases/aliases` on the server, one per line:

```
shop@glop.tech glop102@glop.tech
```

Changes apply within seconds, without a deploy. To send as an alias from
webmail, add it under Settings → Identities.

## Website

The pages are in the [glop-www](https://github.com/glop102/glop-www) repo, and are
deployed along with everything else. To publish a change, push it there, then:

```sh
nix flake update glop-www
NIX_SSHOPTS=-C nixos-rebuild switch --flake .#glopmail --target-host root@glop.tech --use-substitutes
```

To deploy a local checkout without pushing it first, skip the update and add
`--override-input glop-www path:../glop-www`.

## Tailscale

The droplet is a tailnet member, an exit node and a
[peer relay](https://tailscale.com/docs/features/peer-relay) on UDP 40000.
Join it once after the first deploy; the login is kept in `/var/lib/tailscale`:

```sh
ssh root@glop.tech tailscale up --accept-dns=false --advertise-exit-node
ssh root@glop.tech systemctl restart tailscaled-set  # joining resets the relay port
```

Then, in the admin console, approve it as an exit node and turn off key expiry,
or it drops off the tailnet when the key expires.

Devices only use the relay if the tailnet policy lets them. Add this to `grants`,
with the Tailscale IPs of the always-on machine and of glopmail:

```json
{
  "src": ["<TerminalDogma IP>"],
  "dst": ["<glopmail IP>"],
  "app": { "tailscale.com/cap/relay": [] }
}
```

`tailscale ping <device>` shows whether a connection is direct, through the peer
relay, or through DERP.

## Monitoring

[Gatus](https://github.com/TwiN/gatus) checks this host, erowiki and TerminalDogma
every 5 minutes. The status page is at `http://glopmail:8080`, on the tailnet only.
The checks are in [`gatus.nix`](gatus.nix), and changing them takes a deploy.

A timer also pushes failed units, disk space and stuck outgoing mail to it just as
often; `systemctl start gatus-push` does so right away.

It does not send alerts yet, and nothing notices if this droplet itself goes down.

## State on the server

These are not in the configuration, so they need backing up:

| Path | |
|---|---|
| `/var/vmail` | mail |
| `/var/lib/mail-aliases/aliases` | aliases |
| `/var/lib/mail-secrets/<address>` | password hash of each account, from `mkpasswd` |
| `/var/dkim/glop.tech.mail.key` | DKIM key. **If it is missing, SNM makes a new one that does not match DNS.** |
| `/var/lib/postgresql` | webmail identities and contacts |

Until backups are scheduled, copy it all to the current directory by hand:

```sh
(
  umask 077
  ssh root@glop.tech 'tar -C / --numeric-owner -czf - var/vmail var/lib/mail-aliases var/lib/mail-secrets var/dkim' > glopmail-$(date +%F).tar.gz
  ssh root@glop.tech 'runuser -u postgres -- pg_dump roundcube' > roundcube-$(date +%F).sql
)
```

The copy is not encrypted and contains the DKIM key and password hashes.
"File changed as we read it" only means that mail was in use during the copy.

## Moving over from Ubuntu

Done on 2026-12-26; kept as a reference for rebuilding the droplet.

Reuse the same droplet. It keeps its addresses and reverse DNS, and DigitalOcean
blocks outbound SMTP on droplets by default, so a new one may not be able to
send. No DNS changes are needed.

Before the move:

- Set up a scheduled off-server backup and restore from it once.
- Check that the phone uses ports 993 and 465; 143 and 587 are gone.

### 1. Stop mail and copy everything off

Other servers queue mail and retry while this one is down.

```sh
old=root@glop.tech
ssh $old systemctl stop postfix dovecot
ssh $old 'tar -C / --numeric-owner -cf - var/mail' > mail.tar
ssh $old 'tar -C / --numeric-owner -czf - etc root' > etc-and-root.tar.gz
ssh $old 'mysql -BN servermail -e "SELECT source, destination FROM virtual_aliases WHERE source NOT LIKE \"@%\""' > aliases
ssh $old 'mysql -BN servermail -e "SELECT email, password FROM virtual_users"' > password-hashes.tsv
```

Check that the files open, then take a DigitalOcean snapshot. Restoring it is the
way back.

### 2. Install do-base

As in the [erowiki README](../erowiki/README.md#install-and-deploy). **This wipes
the droplet.**

### 3. Restore, then deploy

Restore first, so that the services start with the right files. The old `.imap`
folders are index clutter that the new Dovecot reports as broken mailboxes:

```sh
new=root@glop.tech
ssh $new 'mkdir -p /var/vmail && tar -C /var/vmail --strip-components=3 --exclude=.imap -xf - var/mail/vmail/glop.tech && chown -R 5000:5000 /var/vmail' < mail.tar
ssh $new 'mkdir -p /var/lib/mail-aliases && cat > /var/lib/mail-aliases/aliases' < aliases
ssh $new 'umask 077; mkdir -p /var/lib/mail-secrets && cd /var/lib/mail-secrets && while read -r a h; do echo "$h" > "$a"; done' < password-hashes.tsv
tar -xzOf etc-and-root.tar.gz etc/opendkim/mail.private | ssh $new 'umask 077; mkdir -p /var/dkim && cat > /var/dkim/glop.tech.mail.key'

NIX_SSHOPTS=-C nixos-rebuild switch --flake .#glopmail --target-host $new --use-substitutes
```

### 4. Check

- `systemctl --failed` is empty and both sites have a valid certificate.
- Old mail shows up on the phone and in webmail, and both can send.
- Mail to an alias arrives, and mail to a made-up address is rejected.
- A message to an outside account passes SPF, DKIM and DMARC there.
