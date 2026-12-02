# Developer contract

Shared names that every part of the project relies on. `docs/design-v2.md` says *what*; this file says *where*.

## Runtime layout

| Item | Value |
| --- | --- |
| Code | `/opt/icpanel/app` (Django project, `manage.py` here); venv `/opt/icpanel/venv` |
| Run a command | `sudo -u icpanel /opt/icpanel/bin/icpanel-manage <command>` (wrapper that loads the env file and runs `venv/bin/python app/manage.py`) |
| Env file | `/etc/icpanel/icpanel.env`, mode 640 root:icpanel |
| Static | `ICPANEL_STATIC_ROOT=/opt/icpanel/static`, served by nginx at `/static/` |
| Media (logo) | `ICPANEL_MEDIA_ROOT=/var/lib/icpanel/media`, served by nginx at `/media/` |
| Gunicorn | unix socket `/run/icpanel/gunicorn.sock`; nginx sets `X-Real-IP $remote_addr` and `X-Forwarded-Proto $scheme` |

### Environment variables (`/etc/icpanel/icpanel.env`)

`ICPANEL_SECRET_KEY`, `ICPANEL_FERNET_KEY`, `ICPANEL_ALLOWED_HOSTS` (comma list), `ICPANEL_DB_NAME`, `ICPANEL_DB_USER`, `ICPANEL_DB_PASSWORD`, `ICPANEL_DB_HOST`, `ICPANEL_DB_PORT`, `ICPANEL_SERVER_IP`, `ICPANEL_HSTS` (1 with Let's Encrypt), `ICPANEL_STATIC_ROOT`, `ICPANEL_MEDIA_ROOT`, `ICPANEL_FLOW_DIR`, `ICPANEL_SYSLOG_DIR`, `ICPANEL_ARCHIVE_DIR`, `ICPANEL_INTEGRITY_DIR`, `ICPANEL_BACKUP_DIR`, `ICPANEL_LOCAL_RADIUS_SECRET` (localhost RADIUS client for the self-test), `ICPANEL_SELFTEST_PASSWORD`, and the Alog NAT log store (read-only): `ICPANEL_CH_HOST` (127.0.0.1; empty = not configured), `ICPANEL_CH_PORT` (8123, HTTP), `ICPANEL_CH_USER` (`icpanel_ro`: readonly=1, SELECT on the table only, max_execution_time 60 s; per-query settings are refused), `ICPANEL_CH_PASSWORD`, `ICPANEL_CH_DATABASE` (`network_logs`), `ICPANEL_CH_TABLE` (`nat_logs`). Tests use `icpanel.settings_test` (SQLite unless `ICPANEL_DB_ENGINE=postgresql`).

## Django apps and owners

| App | Owns |
| --- | --- |
| `core` | SiteSettings, Counter, AuditLog; login; Settings pages (company, tax, billing, notifications, cities/areas, port map, off-site, allow-list); Users; Audit Log; `seed_initial` |
| `customers` | City, Area, Package, Customer, CustomerVersion, Service; customer screens; Packages screen |
| `radius` | Nas (routers), radcheck/radreply/radacct/radpostauth; RADIUS sync, CoA/Disconnect, session hygiene; Online Users; router screens and MikroTik script |
| `billing` | Tax engine, invoices, payments, billing cycle, invoice PDF |
| `compliance` | PortAppMap, ArchiveJob; Annex-A/B, session history, router logs, archive, integrity, retention |
| `nms` | DeviceMetric, Alert; dashboard (`/`), NMS screens, poller, notifications |
| `helpdesk` | Ticket, TicketUpdate |

## URL names (used by `core/templates/base.html`)

`nms:dashboard` (/), `nms:status`, `customers:list`, `customers:packages`, `radius:online`, `radius:routers`, `billing:invoices`, `helpdesk:tickets`, `compliance:home`, `core:settings`, `core:users`, `core:audit`, `core:login`, `core:logout`.

Templates extend `base.html` and fill `{% block title %}` and `{% block content %}`. Auto-refreshing elements send `hx-headers='{"X-Icpanel-Poll": "1"}'` so polling does not keep a session alive.

## Shared Python API

| Function | Purpose |
| --- | --- |
| `core.roles.role_required(*roles)`, `has_role(user, *roles)`; `ADMIN`, `OPERATOR`, `COMPLIANCE` | Access control (Admin passes everything) |
| `core.audit.audit(request, action, obj=None, before=None, after=None, user=None)` | Audit row; secrets masked |
| `core.counters.next_number(name)` | Gapless counter; call inside `transaction.atomic()` |
| `core.models.SiteSettings.load()` | Settings row |
| `customers.models.CustomerVersion.record(customer, user)`, `.at(customer_id, moment)` | Annex-B snapshot history |
| `customers.models.ANNEX_B_COLUMNS` | Annex-B column order |
| `radius.services.sync_service(service)` | Rewrite radcheck/radreply for one service (call in the same transaction as the change) |
| `radius.services.disconnect(service)` | Disconnect-Request for the user's open sessions; returns True if the router acknowledged |
| `radius.services.change_rate(service)` | CoA with the package rate; falls back to disconnect |
| `radius.services.close_sessions_for_reboot(nas, boot_time)` → int | Close open radacct rows of a rebooted router (stop = boot time, cause `NAS-Reboot`) |
| `radius.services.ensure_selftest_user()`, `radius.services.selftest()` → bool | RADIUS self-test user (`NAS-IP-Address == 127.0.0.1`) and a test login from localhost |
| `billing.services.activate_service(service, user, extra_lines=())` → Invoice | First activation: status active, 30-day period, activation invoice; `extra_lines` = `(item_code, description, amount)` |
| `billing.services.reactivate_service(service, user)` → Invoice | Voids a lapsed unpaid package invoice and starts a new period from now |
| `billing.seed.seed_item_types()`, `compliance.seed.seed_port_map()` | Idempotent seed data, called by `seed_initial` |
| `nms.alerts.open_alert(kind, severity, message, nas=None)`, `resolve_alert(kind, nas=None)` | Alerts; notifications are sent by the NMS poller |

## Management commands (run by systemd)

| Command | Schedule (unit) | App |
| --- | --- | --- |
| `seed_initial --company … --short-code … --city-code … --city-name … --admin-user … --admin-email … --router-name … --router-ip … --router-version …` (admin password from env `ICPANEL_ADMIN_PASSWORD`) | install.sh | core |
| `billing_renewals` | hourly (`icpanel-billing.timer`) | billing |
| `expire_services` | every 5 min (`icpanel-expiry.timer`) | billing |
| `radius_hygiene` | every 5 min (`icpanel-expiry.timer`) | radius |
| `helpdesk_autoclose` | every 5 min (`icpanel-expiry.timer`) | helpdesk |
| `nms_poller` | always (`icpanel-nms.service`) | nms |
| `icpanel_alert <kind> <warning\|critical> <message…>` and `icpanel_alert --resolve <kind>` | from shell scripts and `OnFailure=` | nms |
| `run_jobs` | every minute (`icpanel-jobs.timer`) | compliance |
| `integrity_run` | daily 00:30, **as root** (`icpanel-integrity.timer`) | compliance |
| `retention_run` | daily 01:00 (`icpanel-retention.timer`) | compliance |
| `purge_drafts [--days 30]` | daily 01:00, after retention (`icpanel-retention.timer`) | customers |
| `render_mikrotik_script <router-name>` | install.sh (prints the `.rsc`) | radius |

## Files written by the panel, read by root helpers

`icpanel-nas-sync` (root, via sudoers, no arguments) reads routers with `SELECT name, ip FROM radius_nas WHERE is_active` and regenerates ufw rules, chrony `allow`, the nfcapd source list and restarts FreeRADIUS and nfcapd. With no active router it disables and stops `icpanel-nfcapd` (it would exit at once and restart-loop); with one or more it enables it. Per-router flow directories are created as user `icpanel`; per-router syslog directories are created by rsyslog itself (a router's directory appears with its first line). The panel calls `sudo -n /usr/local/sbin/icpanel-nas-sync` after a router is added, edited or removed. It also writes the active routers into Alog's SQLite routers table (added/enabled by IP, others disabled) and deletes the Redis set `nls:authorized_routers`, so the Alog receiver accepts the new list within 15 s.

Alog secrets live in `/etc/network-log-server/.env` (640 root:netlog, per server, never in the backup, never regenerated): `NLS_CLICKHOUSE_PASSWORD`, `NLS_CLICKHOUSE_RO_PASSWORD` (= the panel's `ICPANEL_CH_PASSWORD`), `NLS_SECRET_KEY` and `NLS_REDIS_PASSWORD` (Redis `requirepass`, rendered into `/etc/redis/icpanel.conf`; Alog reads it from the .env file, root scripts pass it to `redis-cli` as `REDISCLI_AUTH`, never in argv). `installer/restore.sh` keeps this server's `ICPANEL_CH_PASSWORD`.

Alerts from systemd: every icpanel unit, the Alog receiver, worker and maintenance units (drop-in `/etc/systemd/system/<unit>.d/icpanel.conf`) have `OnFailure=icpanel-alert@%n.service` (`icpanel_alert job_failed critical`). `icpanel-health.timer` runs `installer/healthcheck.sh` daily at 06:00 as root; any FAIL line fails the unit and raises the same alert. UDP 2055 and 123 are checked only while a router is active.

`icpanel-service-control` (root, via sudoers, any arguments; the helper validates them and logs every call to syslog with tag `icpanel-service-control`). Call it as `sudo -n /usr/local/sbin/icpanel-service-control <args>`:

| Args | Effect | Output |
| --- | --- | --- |
| `status` | none | one `<key>=<state>` line per key (`systemctl is-active` state: active, inactive, failed, activating, unknown...), then `reboot_scheduled=yes\|no` |
| `restart <key>` | `systemctl restart` (waits up to 25 s; `icpanel-web` uses `--no-block` so the calling request survives) | `restarted: <key>` or `restart queued: icpanel-web` |
| `reboot` | `shutdown -r +1 "icpanel: reboot requested from the web panel"` | `reboot scheduled in 1 minute` |
| `cancel-reboot` | `shutdown -c` | `reboot cancelled` |

Keys: `freeradius`, `rsyslog`, `chrony`, `nginx`, `icpanel-web`, `icpanel-nms`, `icpanel-nfcapd`, `network-log-server-receiver`, `network-log-server-worker`, `redis-server`, `clickhouse-server`, `postgresql`. Exit 0 on success, 64 for an unknown key or bad usage, 1 when not root, otherwise systemctl's code.

MikroTik script contract (`.rsc` templates): remote syslog topic `firewall` → server UDP 514 (Alog), topics `system,ppp` → server UDP 5140 (rsyslog), `src-address` = router IP.

## Data files

| Path | Writer | Format |
| --- | --- | --- |
| `${ICPANEL_FLOW_DIR}/<router-ip>/YYYY/MM/DD/nfcapd.YYYYMMDDhhmm` | `icpanel-nfcapd.service` (`-S 1` sub-dirs, `-z=lz4`) | nfdump |
| `/var/lib/icpanel/offsite.stamp` | `installer/offsite.sh` after a successful sync | empty; mtime = last good sync |
| `${ICPANEL_SYSLOG_DIR}/<router-ip>/YYYY-MM-DD.log` → `.log.gz` after the day | rsyslog (UDP 5140), gzip by `integrity_run` | RFC3164 lines prefixed by receive time `YYYY-MM-DDThh:mm:ss+05:00` |
| `${ICPANEL_INTEGRITY_DIR}/manifest.log` | `integrity_run` | one JSON object per line, hash-chained |
