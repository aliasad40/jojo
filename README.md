# ISP Commencement Panel (`icpanel`)

A self-hosted, white-label panel for small MikroTik PPPoE ISPs in Pakistan. It covers what PTA checks at commencement:

- PPPoE login through FreeRADIUS (speed, suspend, expiry, CoA/Disconnect)
- Customer register (**Annex-B**) and per-connection logs (**Annex-A**) from router NAT logs in the Alog log server, kept 400 days
- Billing in 30-day periods with provincial sales tax, GST and s.236 advance tax, PDF tax invoices
- Helpdesk, router monitoring with Discord alerts, audit log

One Ubuntu 26.04 server, one company, one command: `sudo ./install.sh`.

> **Status: beta.** Running on one ISP's Ubuntu 26.04 server with MikroTik RouterOS v7. Test on your own lab first and keep the backup key safe.

## Requirements

- Ubuntu 26.04 LTS server (4 GB RAM and 40 GB free disk minimum), static LAN IP
- MikroTik RouterOS v6 (6.49+) or v7 on the same LAN, doing PPPoE and CGNAT; the version is chosen per router

## Install

On a fresh Ubuntu 26.04 LTS server with a static LAN IP, logged in as a user with sudo (or as root):

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/aliasad40/jojo.git icpanel-src
cd icpanel-src
sudo ./install.sh                  # asks nothing; takes 10-20 minutes
```

Keep `icpanel-src` outside `/opt/icpanel` (the installer copies the code there). The installer needs Internet access for Ubuntu packages, Python packages and ClickHouse.

**Update later** (takes an encrypted backup first, keeps all data and settings):

```bash
cd icpanel-src
git pull
sudo ./installer/update.sh
```

**Check the install:** `sudo /opt/icpanel/installer/healthcheck.sh` prints PASS/WARN/FAIL per check.

The installer asks no questions: it detects the server IP, uses self-signed HTTPS, creates the user `admin` with a random password (printed at the end and kept in `/root/icpanel-admin-password.txt`) and adds no router. Log in, then set company, short code, city, logo, tax details and routers in Settings, and change the admin password under Users.

`sudo ./install.sh --interactive` asks those questions instead. Unattended with your own values: copy `installer/install.conf.example` to `install.conf`, fill it in, `chmod 600 install.conf`, run `sudo ./install.sh --config install.conf`, then delete the file (it holds the admin password).

At the end the installer prints the panel URL, the admin user and:

- `/root/icpanel-mikrotik.rsc`: import it on the router from a Safe Mode session, after taking an `/export`. PPPoE server, IP pools and NAT stay under the ISP's own control.
- `/root/icpanel-backup-key.txt`: the only key that can decrypt backups. Copy it off the server and delete it there.
- The off-site SSH public key, for the server named in Settings > Off-site sync.

The install also sets up the Alog NAT log server (vendor/alog): ClickHouse and Redis on loopback, and Alog's receiver (UDP/TCP 514, keeps only firewall lines with a NAT translation), worker and maintenance timer, which store Annex-A NAT logs in ClickHouse for 14 months and export a monthly archive to `/var/backups/network-log-server/archive`. Routers send only topic `firewall` (the NAT lines) to UDP 514; nothing else is collected. `sudo nls-admin status` shows its rows and disk use. ClickHouse data is not in the nightly backup (too large); the off-site sync copies Alog's monthly archive, or copy it off the server yourself. Redis requires a password (`NLS_REDIS_PASSWORD` in `/etc/network-log-server/.env`; use `sudo env REDISCLI_AUTH=... redis-cli`).

Re-running `install.sh` repairs the install and never replaces existing secrets or keys.

| Task | Command |
| --- | --- |
| Update to a new release | `sudo icpanel-<new>/installer/update.sh` (takes an encrypted backup first) |
| Health check | `sudo /opt/icpanel/installer/healthcheck.sh` (also daily 06:00 by `icpanel-health.timer`; a failure raises a panel alert) |
| Backup now | `sudo /opt/icpanel/installer/backup.sh` (runs nightly at 02:00) |
| Restore | Settings > Backup > Restore in the panel (upload the backup and its key), or `sudo /opt/icpanel/installer/restore.sh <backup.tar.age> <private key>`; both back up the current state first |
| Uninstall (keeps data) | `sudo /opt/icpanel/installer/uninstall.sh` (`--purge` needs an Archive Export) |

## Repository layout

| Path | Contents |
| --- | --- |
| `install.sh` | Installer entry point |
| `installer/` | Installer libraries and ops scripts (update, backup, restore, healthcheck, uninstall) |
| `app/` | Django project (from milestone M2) |
| `deploy/` | systemd, nginx, FreeRADIUS, chrony, Alog and MikroTik templates (from M2) |
| `tools/phase0/` | Phase 0 lab kit for a test MikroTik and a test VM |
| `docs/` | System design (`design-v2.md`) and phase notes |

## Disclaimer

Tax rates, tax rules and PTA report formats in this project are defaults for convenience. They are **not** legal or tax advice. Every company must have its tax consultant and compliance staff confirm them before go-live. The software is provided without warranty (see `LICENSE`).

## License

GNU Affero General Public License v3.0 (AGPL-3.0). If you run a modified version for others over a network, you must offer them your source code.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
