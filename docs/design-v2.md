# ISP Commencement Panel – System Design (v2)

Dec 1, 2026 · @Ali Asad · v2 (audit fixes applied)

## Changes from v1

| Area | v1 | v2 |
| --- | --- | --- |
| Billing period | 1 calendar month, `expires_on` date | **30 days**, `expires_at` timestamp; no month-end drift |
| Renewal on payment | `expires_on` + 1 month (activation invoice paid = 2 months free) | `expires_at = invoice.period_to` (idempotent) |
| Payment vs Suspended | Payment resumed suspended services | Payment restores **Expired** only; Suspended needs manual Resume |
| Rounding | "nearest rupee" (mode unstated; Family package 2748.50 is 2748 with Python `round()`) | `Decimal` + `ROUND_HALF_UP` everywhere |
| Router ↔ server | Source address of RADIUS/syslog/IPFIX not pinned | Same LAN, no tunnel; `src-address` pinned to the router IP; service ports accept router IPs only |
| Simultaneous-Use | Users locked out ~15–20 min after router reboot | Session hygiene rules (reboot close, recent-only count) |
| Annex-A join | Framed IP + time only | **NAS** + Framed IP + half-open time; static public IP handled |
| Customer snapshots | Written on edit only | Written on create and every edit |
| Integrity | Hash before logrotate gzip (hash breaks); plain append file | Compress → hash → hash-chained, root-owned `chattr +a` manifest |
| Backups | Unencrypted, same server; no off-server copy of flows | `age`-encrypted; optional nightly off-server rsync of everything |
| CNIC | Unique (blocks a 2nd connection for same person) | Duplicate shows a warning and needs confirmation |
| Tax authorities | PRA, SRB, KPRA, BRA | + ICT (FBR) |
| Alerts | — | + Job failed, Backup stale, Server clock unsynced, Off-site sync stale |

## Overview and scope

One server, one bash install, one company: a white-label MikroTik ISP panel that covers what PTA checks at commencement. It handles PPPoE login through RADIUS, the customer register (Annex-B), per-connection logs (Annex-A), billing with tax, a helpdesk and basic monitoring.

**Constraints**

| Item | Value |
| --- | --- |
| Tenancy | One install = one company. No multi-tenancy, no resellers. |
| Branding | Company name, short code, logo, NTN, STRN, provincial tax registration no., address, phone. Set at install, editable in Settings. Changing the short code does not rename existing PPPoE usernames. |
| Service life | About 6 months in use. Compliance logs must still be kept 1 year (PECA 2016 s.32), so an archive export is required. |
| Scale | 10 to 20 subscribers and 1 to 2 MikroTik routers per install. Nothing should break up to 200 subscribers. |
| Server | 16 vCPU, 16 GB RAM, 200 GB disk, Ubuntu 26.04 LTS. System timezone set to Asia/Karachi (no DST, so file names and dates match what staff see). |
| Network | MikroTik RouterOS v6 (6.49 or later) and v7, chosen per router when it is added; the generated script and the Annex-A source follow that choice (see "RouterOS v6 and v7"). PPPoE and CGNAT on the same router (assumed, see Open decisions). IPv4 only; subscribers must not receive IPv6 (unlogged traffic = compliance gap). Server and routers are on the same site and LAN, with static IPs; router ↔ server traffic never crosses the Internet, so no tunnel is used. |
| Tax | One provincial tax authority per install. Customers in more than one province are out of scope. |
| UI | Simple sidebar panel in the style of common Pakistani ISP panels (e.g. Zalpro). English. Works in desktop and phone browsers. |

**In scope:** Dashboard, Customers (CRM and KYC), Packages, Online Users, Billing and Invoices, Helpdesk, Compliance Logs, NMS and Alerts, Settings, Users and Roles, Audit Log, installer and ops scripts.

**Out of scope:** customer self-portal, online payment gateways, SMS or WhatsApp gateways, multi-tenant or reseller features, non-MikroTik devices, FBR or PRA e-invoicing integration, credit/debit notes, customer credit balance, IPv6, mobile apps, URL or DPI logging. Anything not listed here is out.

## Architecture and server layout

Everything runs on one Ubuntu 26.04 server. The server and the MikroTik sit on the same LAN. The MikroTik sends the server four streams (RADIUS, IPFIX flows, syslog, NTP), and the server reaches back over two (RouterOS API for monitoring, CoA for disconnect and speed change). No Docker, Redis or Celery: background jobs are systemd services and timers.

```
 MikroTik (RouterOS v6/v7)                      Ubuntu 26.04 server
 ┌──────────────────────┐        same LAN        ┌───────────────────────────────────────────┐
 │ PPPoE + CGNAT        │────────────────────────│ LAN  10.0.0.5                              │
 │ LAN 10.0.0.1         │                        │                                           │
 │  RADIUS auth/acct ───┼── 1812/1813 ──────────▶│ FreeRADIUS 3.2 (rlm_sql) ─┐                │
 │  IPFIX ──────────────┼── 2055 ───────────────▶│ nfcapd → flows/<router-ip>/│               │
 │  syslog sys/ppp ─────┼── 5140 ───────────────▶│ rsyslog → syslog/<router-ip>/              │
 │  syslog firewall ────┼── 514 ────────────────▶│ Alog receiver → Redis → ClickHouse (NAT)   │
 │  NTP client ─────────┼── 123 ────────────────▶│ chrony                     │               │
 │  API 8728/8729 ◀─────┼────────────────────────│ NMS poller ────────────────┤               │
 │  CoA/Disconnect 3799◀┼────────────────────────│ radclient (from panel)     ▼               │
 └──────────────────────┘                        │                     PostgreSQL ◀── Django  │
                                                 │ nginx 443 ──▶ Gunicorn (Django panel)      │
                                                 │ systemd timers: billing, expiry, integrity,│
                                                 │   retention, backup, off-site sync         │
                                                 └───────────────────────────────────────────┘
```

Workers, the NMS poller and the web panel all use PostgreSQL. The panel also reads the flow and syslog files for Annex-A and the router log viewer.

**Components**

| Component | Software | Role | Port |
| --- | --- | --- | --- |
| Web panel | Django (current stable for the distro Python) + Gunicorn, Bootstrap 5 + HTMX, all assets served locally | Every screen, PDF invoices, reports, exports | 443/TCP via nginx |
| Reverse proxy | nginx | HTTPS (self-signed or Let's Encrypt) | 80, 443/TCP |
| Database | PostgreSQL (distro version) | App data and FreeRADIUS tables | 5432, localhost only |
| AAA | FreeRADIUS 3.2 with rlm\_sql (PostgreSQL) | PPPoE authentication and accounting | 1812, 1813/UDP from router IPs |
| CoA client | radclient (freeradius-utils) | Disconnect and speed change | to router 3799/UDP |
| Flow collector | nfdump (nfcapd) | Receives IPFIX, writes compressed 5-minute files, one directory per router | 2055/UDP from router IPs |
| Syslog | rsyslog | Router logs (topics system, ppp) into per-router daily files (Router Logs) | 5140/UDP from router IPs |
| NAT logs | Alog (vendor/alog): receiver, worker, maintenance + Redis + ClickHouse | Firewall NAT lines (`parser.require_nat`) into ClickHouse `network_logs.nat_logs`, 14 months, monthly archive; the panel reads them as `icpanel_ro` | 514/UDP and 514/TCP from router IPs |
| Time | chrony | NTP server for routers, NTP client upstream | 123/UDP from router IPs |
| NMS poller | Python + RouterOS API (librouteros) | Device health checks every 60 s | to router 8728 or 8729/TCP |
| Workers | systemd services and timers | Billing, expiry, session hygiene, integrity, retention, backup, off-site sync | none |

**Paths on disk**

| Path | Contents |
| --- | --- |
| `/opt/icpanel` | Application code and Python venv |
| `/etc/icpanel/icpanel.env` | Secrets and settings (mode 600) |
| `/var/lib/postgresql` | Database, including RADIUS accounting |
| `/var/lib/icpanel/flows/<router-ip>/` | IPFIX flow files, one directory per router |
| `/var/lib/icpanel/archive` | Compliance archive exports |
| `/var/lib/icpanel/integrity/manifest.log` | Hash-chained integrity manifest (root-owned, `chattr +a`) |
| `/var/log/icpanel/syslog/<router-ip>/<YYYY-MM-DD>.log[.gz]` | Router syslog, one file per day |
| `/var/backups/icpanel` | Nightly encrypted backups, 14 days |

Directories are named by the router's IP, not its display name, so renaming a router never touches rsyslog or nfcapd. At 10 to 20 users, 200 GB is far more than needed. Flow volume per user is measured in Phase 0 and the real number goes into the installer's disk check.

Tuning defaults for 16 GB RAM: PostgreSQL `shared_buffers` 2 GB and `effective_cache_size` 8 GB; Gunicorn 4 workers, timeout 120 s (exports).

## Data model

The app is the single source of truth: FreeRADIUS reads `radcheck` and `radreply`, which only the app writes. All timestamps are stored as `timestamptz` in UTC and shown in Asia/Karachi. Money is `numeric(12,2)` and all money math uses Python `Decimal` with `ROUND_HALF_UP`; `float` and built-in `round()` are never used for money.

| Table | Key fields | Notes |
| --- | --- | --- |
| settings | company\_name, short\_code, logo, ntn, strn, prov\_tax\_authority (PRA, SRB, KPRA, BRA, ICT), prov\_tax\_reg\_no, address, phone, email, invoice\_prefix, prices\_include\_tax, grace\_days, invoice\_days\_before\_expiry, late\_fine\_amount, payment\_instructions, telegram\_bot\_token, telegram\_chat\_id, smtp settings, offsite\_target, admin\_allow\_list | One row. Edited only by Admin. Telegram token and SMTP password encrypted like router API passwords. |
| counter | name, value | Gapless numbers: invoice per year, customer per city, ticket. Incremented with `SELECT … FOR UPDATE` in the same transaction that uses the number. |
| city | code (e.g. FSD), name | Code is used in Customer ID and username. |
| area | city, name | e.g. Kohinoor City, Madina Town. |
| customer | customer\_id (FSD-0001), name, mobile, alt\_contact, email, cnic, ntn, address, area, city, latitude, longitude, type (Residential, Corporate), status (active, closed), created\_at, created\_by | Exactly the Annex-B fields. cnic indexed, **not unique** (see Customer form). ntn = "Not Applicable" for Residential. |
| customer\_version | customer, snapshot (Annex-B fields as JSON), valid\_from, valid\_to (NULL = current) | Written on **create** and every edit, in the same transaction. Annex-A uses the snapshot valid at the connection time. |
| package | name, download\_mbps, upload\_mbps, rate\_limit, price, is\_active | rate\_limit generated as `<upload>M/<download>M` (MikroTik rx/tx order), e.g. `10M/10M`. |
| service | customer, pppoe\_username (xyz.fsd.0001), pppoe\_password, package, mac\_binding, static\_ip, nas, activated\_at, expires\_at, status (active, suspended, expired, disabled) | One service per customer for now. Password stored reversibly because RADIUS needs Cleartext-Password. static\_ip unique and must be outside the router's PPPoE pool. |
| nas | name, ip, routeros\_version (6, 7), annex\_a\_source (ipfix, syslog), radius\_secret, api\_user, api\_password (encrypted), api\_port, api\_tls, monitored\_interfaces, location | ip = the router's static LAN address facing the server. Feeds FreeRADIUS clients (custom `client_query`), nfcapd sources, chrony and the firewall. |
| radcheck, radreply, radacct, radpostauth | Standard FreeRADIUS PostgreSQL schema | radacct is the session log kept 400 days. |
| invoice\_item\_type | code, name, prov\_tax\_rate, fbr\_gst\_rate, adv\_tax\_rate, adv\_tax\_on\_prov, recurring | Seeded from the tax table in Billing. |
| invoice | number, customer, service, issue\_date, due\_date, period\_from, period\_to, subtotal, prov\_tax, gst, adv\_tax, rounding, total, status (unpaid, partial, paid, void), pdf\_path | Never deleted; void instead. Unique (service, period\_from) for package invoices, so a timer re-run cannot create a duplicate. |
| invoice\_line | invoice, item\_type, description, qty, unit\_price, base, prov\_tax, gst, adv\_tax, line\_total | Tax copied onto the line at creation, so later rate changes do not alter old invoices. |
| payment | invoice, amount, method (cash, bank, JazzCash, Easypaisa, other), reference, received\_on, received\_by | Manual entry only. Amount cannot exceed the invoice balance. |
| ticket | number (TKT-000001), customer, category, priority, status, assigned\_to, subject, description, created\_at, first\_response\_at, resolved\_at, closed\_at | Helpdesk. first\_response\_at = first update by a staff member other than the creator. |
| ticket\_update | ticket, author, note, status\_change, created\_at | Ticket timeline. |
| port\_app\_map | protocol, port, label | Seeded: TCP 80 HTTP, TCP 443 HTTPS, UDP 443 QUIC, UDP/TCP 53 DNS, TCP 25 SMTP, TCP 22 SSH, TCP 21 FTP, UDP 123 NTP, TCP 993 IMAPS. Editable. |
| device\_metric | nas, reachable, cpu, memory, uptime, ppp\_active, ntp\_synced, checked\_at | 7 days kept, for small graphs. |
| alert | nas (nullable for server alerts), kind, severity, message, started\_at, resolved\_at, notified\_at, acknowledged\_by | NMS alerts. |
| audit\_log | user, action, object\_type, object\_id, before, after, ip, at | Every change, login, export and compliance search. Secrets (passwords, keys, tokens) are masked in before/after. A database trigger rejects UPDATE and DELETE. |
| user, role | Django auth with three roles | See Users and roles. |

## Modules and screens

Eleven sidebar items, nothing more. Layout: left sidebar, top bar with the company logo and name, light theme, searchable tables, one-column forms on a phone.

| Menu | What it does | Roles |
| --- | --- | --- |
| Dashboard | Tiles: total customers, online now, expiring in 3 days, unpaid amount, open tickets, routers down. Recent alerts list. Banner warnings: off-site sync not configured or stale, backup key still on server. | All |
| Customers | List and search by Customer ID, name, CNIC, mobile, username. Add, edit, profile. | Admin, Operator; Compliance read-only |
| Packages | List and edit packages. Five seeded. | Admin |
| Online Users | Live sessions: username, customer, IP, MAC, router, uptime, data used. Disconnect button. | Admin, Operator |
| Billing | Invoices, create manual invoice, record payment, print or PDF, payments list, daily cash summary. | Admin, Operator |
| Helpdesk | Tickets: create, assign, update, resolve, close. Report by category. | Admin, Operator |
| Compliance | Connection Logs (Annex-A), Customer Register (Annex-B), Session History, Router Logs, Archive Export. | Admin, Compliance |
| NMS | Router status cards, open alerts, alert history, router detail with 7-day graphs. | Admin, Operator |
| Settings | Company and branding, tax and billing, cities and areas, routers (with "Download MikroTik script"), notifications, port-to-app map, off-site sync, admin allow-list. | Admin |
| Users | Staff accounts and roles. | Admin |
| Audit Log | Who did what and when, including every compliance search. | Admin |

Auto-refreshing screens (Online Users, Dashboard) poll with HTMX; polling requests do not reset the 30-minute idle timeout.

**Customer form and IDs**

- Fields are exactly Annex-B, plus a Service block: package, PPPoE password, MAC binding (optional), static IP (optional), router.
- Customer ID is generated per city from the `counter` table: `FSD-0001`, `FSD-0002`. PPPoE username is generated from it: `<short_code>.<city code in lowercase>.<number>`, e.g. `xyz.fsd.0001`. Neither can be edited after creation, even if the customer later moves city.
- PPPoE password is generated (8 characters, no look-alike characters) and can be changed.
- Type Residential sets NTN to "Not Applicable" and hides the field. Corporate makes NTN required.
- Pasting a Google Maps link fills Latitude and Longitude. Manual entry also allowed.
- Validation: CNIC `^\d{5}-\d{7}-\d$`, NTN `^\d{7}-\d$`, mobile `03XX-XXXXXXX`, latitude 23 to 37, longitude 60 to 78. MAC normalised to `AA:BB:CC:DD:EE:FF`.
- Duplicate CNIC: the form lists the existing customers with that CNIC and requires a "Same person, second connection" confirmation. The confirmation is audit-logged.
- Profile tabs: Details, Service, Invoices, Payments, Sessions, Tickets, History (customer versions).
- Actions: Activate, Suspend, Resume, Reactivate, Change package, Reset MAC, Disconnect session, Close account. Each is audit-logged.

**Helpdesk**

- Categories: No internet, Slow speed, Billing, Shifting, New connection, Other. Priority: Normal, High.
- Status flow: Open, In progress, Resolved, Closed. Resolved tickets close automatically after 3 days.
- The ticket number is shown on screen so staff can tell the customer.
- Times recorded: created, first response, resolved, closed. The report shows open and resolved counts and average resolution time per category, with Excel export.

**Users and roles**

- **Admin:** everything.
- **Operator:** customers, online users, billing, helpdesk, NMS view.
- **Compliance:** Compliance menu and read-only customers. Meant for the staff member who answers PTA or LEA requests.

One Admin is created by the installer. Staff log in with username and password.

## RADIUS and MikroTik integration

Every change to a service is written to `radcheck` and `radreply` in the same database transaction, then pushed to a live session with CoA or Disconnect. The panel never edits the router's PPP secrets.

**FreeRADIUS**

- `rlm_sql` on PostgreSQL for authorize, accounting, session and post-auth. Clients are loaded from the app's `nas` table through a custom `client_query` (`read_clients = yes`), using the router's IP. FreeRADIUS 3 reads clients only at start, so adding or editing a router **restarts** FreeRADIUS through the `icpanel-nas-sync` helper (see Installer).
- `radcheck` per user: `Cleartext-Password :=`, `Simultaneous-Use := 1`, and `Calling-Station-Id ==` (normalised MAC) when MAC binding is set.
- `radreply` per user: `Mikrotik-Rate-Limit` from the package (`10M/10M`), `Framed-IP-Address` when a static IP is set, `Acct-Interim-Interval = 300`.
- Suspended or expired users get `Auth-Type := Reject`. Their live session is disconnected at the same moment.
- RADIUS health self-test user `icpanel-selftest` has a `NAS-IP-Address == 127.0.0.1` check, so it can only authenticate from the server itself, never over PPPoE. It is hidden from customer lists.

**Session hygiene** (keeps Simultaneous-Use and Annex-A correct)

1. `simul_count_query` counts only open radacct rows with `acctupdatetime` newer than 11 minutes (two interims + margin). A session lost without a Stop can block a login for at most ~11 minutes.
2. On Accounting-Start, any other open row on the same NAS with the same Framed-IP or the same username is closed with stop time = the new start time, cause `Stale-Session`.
3. When NMS sees a router's uptime go down (reboot), all open rows on that NAS are closed with stop time = boot time (now − uptime), cause `NAS-Reboot`.
4. Every 5 minutes, open rows with no interim update for 15 minutes are closed with stop time = **last `acctupdatetime`** (never "now"), cause `Stale-Session`.

**Live changes**

| Action | What the panel sends |
| --- | --- |
| Suspend, expire, close, disconnect | Disconnect-Request to the session's NAS (from radacct) UDP 3799: User-Name + Acct-Session-Id; User-Name only if no open radacct row |
| Package change | CoA-Request with the new `Mikrotik-Rate-Limit`. If CoA fails, Disconnect so the user reconnects on the new speed. |
| Reset MAC | Update radcheck, then Disconnect |

**Generated MikroTik script**

Settings > Routers > "Download MikroTik script" produces an `.rsc` file for that router's RouterOS version (v6 or v7) with its values filled in. The script contains the RADIUS secret and API password, so the download is Admin-only and audit-logged. The installer saves the first one to `/root/icpanel-mikrotik.rsc` (mode 600). It sets:

1. RADIUS server = server IP for service `ppp`, `src-address` = router IP (`nas.ip`); `radius incoming` accepted on 3799 (CoA and Disconnect).
2. PPP AAA: use RADIUS, accounting on, interim update 5 minutes.
3. NTP client pointing to the server IP.
4. Remote syslog actions, `src-address` = router IP: topic firewall → server UDP 514 (Alog receiver, NAT logs), topics system and ppp → server UDP 5140 (rsyslog, Router Logs).
5. Traffic Flow on (all interfaces), IPFIX target = server IP UDP 2055, `src-address` = router IP, with NAT source address and port fields enabled.
6. A read-only `icpanel` user group and user for the API, with API service limited to the server IP.

Pinning `src-address` matters even on one LAN: a router with several addresses could otherwise send from a different IP, and FreeRADIUS, ufw and the Annex-A router match would all treat it as unknown.

The script does not touch PPPoE servers, IP pools, profiles or NAT rules. The ISP configures those, and the go-live checklist confirms that subscribers get no IPv6. Exact command syntax is confirmed on a test router in Phase 0. Apply it from a session with Safe Mode on and an export taken first.

## Billing, invoices and tax

Billing is prepaid in **30-day periods** from each customer's activation time. Every invoice line carries its own tax rule, and the rates are data in Settings, not code. They change in the July budget and differ by province.

**Tax per line** (b = base amount, p = provincial rate, g = FBR GST rate, a = advance tax rate, k = 1 when advance tax is charged on base plus provincial tax, else 0):

```
prov  = round_half_up(b × p, 2)
gst   = round_half_up(b × g, 2)
adv   = round_half_up((b + k × b × p) × a, 2)      # uses the unrounded b × p
total = b + prov + gst + adv
```

When "prices include tax" is switched on, the base is worked back from the listed price P and rounded half-up to 2 decimals; the Rounding line absorbs any difference so the invoice total equals P:

```
b = P / (1 + p + g + a × (1 + k × p))
```

The invoice grand total is the sum of lines, rounded half-up to the nearest rupee, with the difference shown as a separate Rounding line. Half-up matters: the Family package total 2,748.50 must become 2,749 (banker's rounding and Python `round()` give 2,748).

**Invoice item types (seed data, from the agreed tax table)**

| Item | Code | Provincial tax | FBR GST | Advance tax s.236 | Recurring |
| --- | --- | --- | --- | --- | --- |
| Internet package (30 days) | PKG | 19.5% | 0% | 15% on base + provincial | Every 30 days |
| Fiber / internet line rent | LINE | 19.5% | 0% | 15% on base + provincial | Every 30 days |
| Installation / activation fee | INST | 19.5% | 0% | 15% on base + provincial | One-time |
| Connection shifting fee | SHIFT | 19.5% | 0% | 15% on base + provincial | One-time |
| Static IP charges | SIP | 19.5% | 0% | 15% on base + provincial | Every 30 days |
| Equipment rent (router / ONT) | RENT | 16% | 0% | 0% | Every 30 days |
| Router / ONT sale | HWSALE | 0% | 18% | 0% | One-time |
| Fiber cable / wire sale | CABLE | 0% | 18% | 0% | One-time |
| Refundable security deposit | DEP | 0% | 0% | 0% | One-time |
| Late payment fine / surcharge | FINE | 0% | 0% | 0% | One-time |

The provincial authority label (PRA, SRB, KPRA, BRA, ICT) and its rates are set per install. Rates, the s.236 base and any customer exemptions must be confirmed by the company's tax consultant before go-live. HWSALE and CABLE lines (18% GST) are blocked while STRN is empty in Settings.

**Default packages (30 days, tax added on top)**

| Package | Speed | Rate-Limit | Price (PKR) | PRA 19.5% | Advance tax 15% | Invoice total (PKR) |
| --- | --- | --- | --- | --- | --- | --- |
| Lite | 10 Mbps | 10M/10M | 999 | 194.81 | 179.07 | 1,373 |
| Home | 20 Mbps | 20M/20M | 1,500 | 292.50 | 268.88 | 2,061 |
| Family | 30 Mbps | 30M/30M | 2,000 | 390.00 | 358.50 | 2,749 |
| Turbo | 50 Mbps | 50M/50M | 3,000 | 585.00 | 537.75 | 4,123 |
| Ultra | 75 Mbps | 75M/75M | 5,000 | 975.00 | 896.25 | 6,871 |

These totals are the acceptance test for the tax code. With "prices include tax" on, the customer pays the listed price and the base is lower.

**Billing cycle (30 days)**

1. **Activation** creates the first invoice: package for period `activated_at` → `activated_at + 30 days`, plus installation fee and security deposit if entered. `expires_at` = `activated_at + 30 days`. The service is active immediately.
2. **Renewal invoice** is generated automatically `invoice_days_before_expiry` (default 5) days before `expires_at`, for period `expires_at` → `expires_at + 30 days`. Only one package invoice per (service, period\_from) can exist.
3. **Due date** of a renewal invoice = its `period_from` + `grace_days`. Activation invoice due date = issue date.
4. **Full payment** of a package invoice sets `expires_at = max(expires_at, invoice.period_to)`. It never adds "30 days" blindly, so paying the activation invoice does not give a free period. If the service was **Expired**, it becomes Active at once. A **Suspended** service stays suspended until an Admin or Operator presses Resume. Partial payments are recorded but do not extend service.
5. **Late payment (anniversary rule):** periods stay on the original cycle. A customer who pays 4 days late is restored until the same `period_to`; the expired days are not added back.
6. **Coming back after a whole period has passed** (unpaid invoice whose `period_to` is already in the past): Reactivate voids that unpaid invoice and issues a new one for `now` → `now + 30 days`.
7. **Expiry:** at `expires_at` + `grace_days` (default 0) with the renewal invoice unpaid, the service becomes Expired: RADIUS rejects login and the live session is disconnected.
8. **Late fine** (setting, 0 = off): added once as a FINE line on the next invoice for each invoice paid after its due date.
9. **Invoice numbers** are sequential with no gaps from the `counter` table: `<invoice_prefix>-<year>-00001` (calendar year of the issue date, PKT). Invoices are voided, never deleted. An invoice with any payment on it cannot be voided.

**Invoice PDF (A4)**

- Header: logo, company name, NTN, STRN, provincial tax registration number, address, phone. Title "Tax Invoice".
- Customer block: Customer ID, name, CNIC, NTN, address, mobile, PPPoE username.
- Invoice number, issue date, due date, billing period (with times for package lines).
- Lines: description, base, provincial tax, GST, advance tax, line total. Then subtotal, each tax total, rounding, grand total.
- Footer: payment instructions from Settings and "This is a computer-generated invoice."
- Generated with WeasyPrint. Print and Download PDF buttons on the invoice page.

## Compliance logs: Annex-A and Annex-B

Annex-A is built at query time by joining three sources on router, IP and time: IPFIX flows, RADIUS accounting and the customer snapshot. Nothing is pre-joined, so storage stays small and the report always uses the right customer for that moment.

**What is kept**

| Data | Store | Kept |
| --- | --- | --- |
| Connection flows (IPFIX) | nfcapd files per router, 5-minute rotation, compressed | 400 days |
| PPPoE sessions | radacct in PostgreSQL | 400 days after session stop |
| Router syslog | One file per router per day, gzip after the day ends | 400 days |
| Integrity manifest | Hash-chained file | Forever |
| Customer snapshots | customer\_version | Forever |
| Audit log | PostgreSQL | Forever |

400 days = the 1-year minimum under PECA 2016 s.32 plus a margin. rsyslog names files by the server's receive time (`$timegenerated`), because MikroTik BSD-syslog lines carry no year or timezone and the server clock is the NTP reference.

**Annex-A column sources**

| Annex-A column | Source |
| --- | --- |
| Private IP, Private Port | Flow source address and port (before NAT) |
| Public IP, Public Port | Flow NAT source address and port. If the flow has no NAT fields (static public IP customer), the source address and port |
| Dest IP, Dest Port | Flow destination address and port |
| Protocol / App | Protocol name + `port_app_map`, e.g. "TCP / HTTPS"; unknown ports show "TCP / 8443" |
| Session Start Time, Session End Time | Flow first and last packet time |
| Subscriber / User ID | radacct row on the **same NAS** (flow directory = router) whose Framed-IP matches the private IP with `acctstarttime <= flow start < coalesce(acctstoptime, now)` |
| CNIC/ID, Address, Phone No. | customer\_version valid at flow start (Phone = Mobile) |

**Connection Logs search (Annex-A)**

1. Inputs: one of public IP (with optional port), private IP, username, Customer ID, CNIC or destination IP. A time window in Pakistan time is required, at most 24 hours per search.
2. Read the flow files for the window with nfdump, across all router directories, filtered on the given field. A public IP or port matches the NAT source fields **or** the plain source fields (static public IPs). Username, Customer ID or CNIC first resolve to that user's (NAS, Framed-IP, time) ranges from radacct.
3. Keep outbound subscriber flows only.
4. Merge records of one connection that the router split at its active timeout (same router, addresses and ports, gap under the timeout + 60 s).
5. Map each flow to its user through radacct (rule above), then to the customer snapshot.
6. Show results in exact Annex-A column order, times as `DD-MM-YYYY HH:MM:SS` in Pakistan time. On screen up to 1,000 rows; export up to 100,000 rows to Excel or CSV, and up to 5,000 rows to PDF.

A flow with no matching session is still listed, with subscriber columns showing "Not found". That shows a gap instead of hiding it.

**Customer Register (Annex-B)**

Export of all customers in exact Annex-B column order: Customer ID, Name, Mobile, Alternate Contact, Email, CNIC, NTN, Address, Area, City, Latitude, Longitude, Type. Filters: city, status, created between. Excel, CSV and PDF.

**Other compliance screens**

- **Session History:** per user, every radacct row: start, stop, duration, IP, MAC, router, bytes in and out, terminate cause.
- **Router Logs:** syslog viewer by router and date with text search.
- **Archive Export:** pick a date range and get one `.tar.zst` with the flow files, a radacct CSV, the customer register, customer versions, the integrity manifest and a README with the nfdump version and commands to query it offline. This is how the 1-year retention continues after the panel is retired.

**Integrity, time and access**

- `icpanel-integrity` runs daily at 00:30 as root, in this order: (1) gzip the previous day's syslog files, (2) export radacct rows **closed** on the previous day to CSV, (3) SHA-256 each of the previous day's flow files, the gzipped syslog files and the radacct CSV, (4) append one entry per file plus `prev_hash` (the SHA-256 of the previous manifest entry) to the manifest. The manifest is root-owned with `chattr +a`; the hash chain makes any later edit detectable, and the off-site copy keeps an independent copy.
- The server runs chrony and serves NTP to the routers. NMS raises an alert if a router's NTP client is not synchronised or is more than 2 s off, and if the server itself is not synchronised upstream.
- Only Admin and Compliance can search. Every search is audit-logged with its inputs and row count.

**Annex-A source per router.** Each router has `annex_a_source`:

- `ipfix` (default for v7): NAT source address and port come from IPFIX, as described above.
- `syslog` (default for v6, and the fallback for v7 if Phase 0 finds no NAT fields): two forward-chain log rules (`action=log connection-state=new connection-nat-state=srcnat in-interface=all-ppp protocol=tcp|udp log-prefix=icnat`) log each new NAT-ed connection of PPP subscribers only, one line per connection, sent to the panel over syslog. The line already carries the translation, e.g. `NAT (10.31.16.65:55963->103.73.100.109:55963)` (confirmed on a production v7 router). NAT rules are not touched. The parser reads the PPPoE interface (`in:<pppoe-username>`), private ip:port, public ip:port and destination ip:port from the line. Session End Time shows "Not available".

**Phase 0 check:** confirm, on both a v6 and a v7 test router, whether IPFIX exports NAT source address and port and whether the installed nfdump decodes them; record one srcnat log line from each version for the syslog parser.

## RouterOS v6 and v7

The router form asks for the RouterOS version (6 or 7). It sets `nas.routeros_version` and the default `annex_a_source`, and selects the script template. Differences the panel handles:

| Item | v6 (6.49+) | v7 |
| --- | --- | --- |
| NTP client | `/system ntp client set enabled=yes primary-ntp=<server>` | `/system ntp client set enabled=yes servers=<server>` |
| Annex-A source (default) | `syslog` (srcnat logging rule) | `ipfix` |
| Connection logging (syslog source) | Script adds the two forward-chain PPP log rules | Only when `annex_a_source = syslog` |
| NTP sync state for the "Router clock" alert | `/system ntp client` status fields as found in Phase 0 | `/system ntp client` status fields as found in Phase 0 |
| RADIUS, CoA, PPP AAA, API, user group | Same commands | Same commands |

Both versions use the same RADIUS attributes, CoA/Disconnect and read-only API (librouteros, plain login, which needs 6.43 or later).

## NMS and alerts

The NMS poller checks each MikroTik every 60 seconds over ICMP and the read-only RouterOS API, and the server checks its own services. Alerts appear on the dashboard and go to Telegram, with a recovery message when they clear.

**Collected per router:** reachable (ping + API), CPU %, memory %, uptime, running state of each monitored interface, active PPPoE count, NTP client sync state and offset. Kept 7 days for small graphs on the router page.

**Alert rules (defaults, editable in Settings)**

| Alert | Fires when | Severity |
| --- | --- | --- |
| Router down | 3 polls in a row fail | Critical |
| Router rebooted | Uptime goes down between polls (also closes that router's open sessions) | Warning |
| Interface down | A monitored interface not running for 2 polls | Critical |
| High CPU | Above 85% for 5 polls | Warning |
| PPPoE users drop | Active count falls 30% or more within 5 minutes, and by at least 3 users | Critical |
| Router clock | Router NTP not synchronised, or more than 2 s from the server | Warning |
| Server clock | chrony not synchronised upstream | Critical |
| RADIUS down | freeradius service inactive, or the self-test login fails | Critical |
| Flow logging stopped | nfcapd not running, or no new flow file for 15 minutes | Critical |
| Disk filling | Disk above 80% (Warning) or 90% (Critical) | Warning / Critical |
| Job failed | Any icpanel systemd service or timer job fails (`OnFailure=` hook) | Critical |
| Backup stale | No successful backup in 26 hours | Warning |
| Off-site sync stale | Off-site target set and no successful sync in 26 hours | Warning |

"Flow logging stopped" and "Server clock" are compliance alerts: a gap in flows is a gap in Annex-A, and wrong time makes every row wrong.

**Notifications**

- Telegram bot token and chat ID in Settings, with a "Send test message" button. Email over SMTP is optional.
- One message when an alert opens and one when it resolves, e.g. `[CRITICAL] NAS-1 Router down since 14:05 PKT`. A reminder every 60 minutes while it stays open (setting).
- Alerts can be acknowledged on the NMS screen. Acknowledging stops reminders but keeps the alert open until it clears.

## Installer and operations scripts

`sudo ./install.sh` on a fresh Ubuntu 26.04 LTS server gives a working panel in one run and prints the MikroTik script path. Re-running it repairs or updates without losing data and **never regenerates existing secrets** (database password, encryption key, RADIUS secrets). `./install.sh --config install.conf` runs it without prompts; the installer warns that `install.conf` holds the admin password and should be deleted afterwards.

**Prompts**

| Prompt | Example |
| --- | --- |
| Company name | XYZ Networks |
| Short code (2 to 6 lowercase letters, used in usernames) | xyz |
| Default city code and name | FSD, Faisalabad |
| Admin username, email, password | admin |
| Server LAN IP (static; routers send to it) and panel address (IP or domain) | 10.0.0.5 |
| HTTPS mode | Self-signed, or Let's Encrypt (needs a domain and port 80 open) |
| First router name and IP | NAS-1, 10.0.0.1 |
| Admin allow-list for 22/443 (optional) | office public IPs; empty = open |

Logo, NTN, STRN, tax registration and the off-site target are set later in Settings.

**Steps**

1. Preflight: Ubuntu 26.04, run as root, at least 4 GB RAM and 40 GB free, apt reachable, ports 1812, 1813, 514 (UDP and TCP), 5140, 2055 free (or held by our own services on a re-run).
2. Set timezone Asia/Karachi. Install packages: postgresql, freeradius, freeradius-postgresql, freeradius-utils, nfdump, rsyslog, chrony, nginx, age, python3-venv, WeasyPrint dependencies, ufw.
3. Create the `icpanel` system user and the directories listed under Architecture.
4. PostgreSQL: create database and user, random password into `/etc/icpanel/icpanel.env`, load the FreeRADIUS schema.
   4b. Alog (`installer/lib/alog.sh`): ClickHouse (packages.clickhouse.com, loopback only, users `netlog` and read-only `icpanel_ro`) and Redis (AOF, noeviction, loopback); Alog code and venv in `/opt/network-log-server`, config in `/etc/network-log-server`, `nls-admin init-db`; only the receiver, worker and maintenance timer run (no Alog API, UI or nginx site).
5. App: venv, pip install from pinned `requirements.txt`, migrate (including the audit\_log no-update/no-delete trigger), seed (settings, city, packages, item types, port map, admin user, self-test user), collect static files.
6. Network check: the server LAN IP is static (netplan, not DHCP) and the first router IP answers ping.
7. FreeRADIUS: enable sql module, custom `client_query`, `read_clients`, sql in authorize, accounting, session and post-auth, custom `simul_count_query` and session-hygiene accounting queries; restart; self-test with `radtest`.
8. nfcapd systemd unit on UDP 2055 with one source per router (`-n <name>,<router-ip>,/var/lib/icpanel/flows/<router-ip>`), 5-minute rotation, compression. Deletion is done only by the retention job.
9. rsyslog: UDP 5140 into `/var/log/icpanel/syslog/<fromhost-ip>/<date>.log` (dynamic file template). No logrotate for these files; the integrity job compresses them.
10. chrony: serve NTP to router IPs only.
11. nginx with TLS, Gunicorn unit, worker units and timers, `OnFailure=` alert hook on every unit.
12. ufw: 1812, 1813, 514, 5140, 2055, 123/UDP and 514/TCP only from router IPs; 80 open (redirect and Let's Encrypt); 22 and 443 open, or limited to the admin allow-list when set. SSH settings are left to the admin (the installer never turns off password login).
13. `icpanel-nas-sync`: a small root helper allowed through sudoers that takes **no arguments**; it reads the `nas` table itself and regenerates the nfcapd source list, chrony allow and ufw rules, then restarts FreeRADIUS and nfcapd, and syncs the router list into Alog's SQLite (clearing its Redis cache). The panel calls it after a router is added or edited. A second helper, `icpanel-service-control`, restarts allow-listed services and schedules reboots for the System page.
14. Backup key: generate an `age` key pair, keep only the public key in `/etc/icpanel`; save the private key to `/root/icpanel-backup-key.txt` and print a warning to copy it off the server and delete it (the dashboard warns while it is still there).
15. Health check, then print the panel URL, the admin login and the path of the MikroTik script.

**systemd units**

| Unit | Runs |
| --- | --- |
| icpanel-web | Gunicorn, always |
| icpanel-nms | NMS poller, always (also closes sessions on router reboot) |
| icpanel-expiry.timer | Every 5 minutes: expiry, stale sessions, ticket auto-close |
| icpanel-billing.timer | Hourly: renewal invoices, late fines |
| icpanel-integrity.timer | Daily 00:30 (root): compress syslog, radacct export, hash-chained manifest |
| icpanel-retention.timer | Daily 01:00: delete data older than 400 days |
| icpanel-backup.timer | Daily 02:00: encrypted backup |
| icpanel-offsite.timer | Daily 03:00: rsync to the off-site target, if set |

**Other scripts**

- `update.sh`: install a new release, migrate, restart.
- `backup.sh` and `restore.sh`: database, `/etc/icpanel` and the uploaded logo, encrypted with `age`; restore needs the backup private key.
- `healthcheck.sh`: services, ports, router reachability, disk, NTP offset, age of the newest flow file per router, last radacct update, last backup and off-site sync.
- `uninstall.sh`: removes the app but keeps data and logs. `--purge` deletes everything, and refuses unless an Archive Export covering the last 400 days exists (or `--i-understand-compliance-loss` is given) plus a typed confirmation.

Release format: one `icpanel-<version>.tar.gz` with `install.sh` at its root.

## Security, backup and retention

The panel holds CNICs, addresses and connection history, so access is narrow and every sensitive action leaves a trail.

**Access**

- HTTPS only; HTTP redirects. HSTS when Let's Encrypt is used.
- Optional admin allow-list for 22 and 443. Recommended when staff work from fixed IPs.
- Passwords at least 10 characters. Five failed logins from one IP for one username lock that pair for 15 minutes (so an attacker cannot lock out the admin from elsewhere). Sessions end after 30 minutes idle.
- Secrets live in `/etc/icpanel/icpanel.env` (mode 600). Router API passwords, the Telegram token and the SMTP password are encrypted in the database with a key from that file.
- PPPoE passwords are visible to Admin only.
- Router ↔ server traffic (RADIUS, syslog, IPFIX, NTP, API, CoA) stays on the local LAN and is not encrypted; RADIUS relies on its shared secret, and the API can use 8729 (TLS). These ports must never be routed over the Internet: if a router is ever moved to another site, add a tunnel first. The RouterOS API user is read-only and the router accepts API connections only from the server IP.
- PostgreSQL listens on localhost only. RADIUS, syslog, flow and NTP ports accept router IPs only.
- `icpanel-nas-sync` takes no input from the caller, so the sudoers rule cannot be abused for injection.

**Audit**

Every create, update and delete, every login, every export and every compliance search is written to `audit_log` with user, IP and time. Secrets are masked. No screen can edit or delete it, and a database trigger rejects UPDATE and DELETE on the table.

**Backup**

- Nightly: `pg_dump` (custom format), `/etc/icpanel` and the uploaded logo, encrypted with the `age` public key, into `/var/backups/icpanel`, kept 14 days.
- Off-site (Settings > Off-site sync, recommended): nightly `rsync` over SSH (key generated by the installer) of encrypted backups, flow files, syslog files and the integrity manifest to `user@host:path`. Without it, a disk failure loses all compliance logs, so the dashboard warns until it is configured.
- Settings shows the date of the last good backup and the last off-site sync.

**Retention**

- The retention job is the only thing that deletes flows, radacct and router syslog: 400 days after the file date or the session stop time.
- It never deletes anything younger than 400 days, even when the disk fills. It raises the Disk alert instead.
- Before the panel is retired, the company runs Archive Export for its full history and keeps that file for at least 1 year after the retirement date.

## Build plan and acceptance criteria

Eight phases (Phase 0 to Phase 7), each ending with a clean install on a fresh Ubuntu 26.04 VM through `install.sh`, never by manual steps. A phase is done only when its gate passes.

**Rules for Claude Code**

- Read this whole document before writing code. If something is missing or conflicts, ask; do not invent features.
- Repo layout: `installer/` (install and ops scripts), `app/` (Django project `icpanel`), `deploy/` (systemd, nginx, FreeRADIUS, rsyslog, nfcapd templates), `docs/` (this design plus phase notes).
- Pin every Python dependency. No CDN: CSS, JS and fonts are vendored. No Docker, Redis or Celery.
- Money: `Decimal` and `ROUND_HALF_UP` only.
- Tests required for: tax math (the default package table must match to the paisa, including Family = 2,749), Customer ID and username generation, gapless counters under concurrency, CNIC, NTN and mobile validators, the 30-day billing cycle (activation invoice paid does not extend; late payment keeps the anniversary; Suspended is not resumed by payment; reactivation after a full lapsed period), session hygiene rules, the Annex-A join (two routers using the same private pool; static public IP; IP reused by another user after a stale close).
- Annex-A and Annex-B exports keep the exact column names and order from the PTA format.

**Phases**

- **Phase 0: Spike on test MikroTiks (one v6, one v7).** Confirm IPFIX NAT fields on each version and their decoding by nfdump; record a srcnat log line from each version; confirm nfcapd per-router sources; confirm CoA speed change; confirm the `src-address` script commands; confirm how the API exposes NTP client sync state; measure flows per user per day.
  - Gate: `docs/phase0.md` records the results and picks the fallback if NAT fields are missing.
- **Phase 1: Foundation.** Installer skeleton, PostgreSQL, FreeRADIUS with SQL, nginx with TLS, Django login, Settings for company and branding.
  - Gate: clean-VM install succeeds; `radtest` passes; admin logs in over HTTPS and sees the company name and logo.
- **Phase 2: Customers and RADIUS.** Cities and areas, customers, packages, services, RADIUS sync, session hygiene, Online Users, Disconnect, suspend and resume.
  - Gate: a customer created in the panel logs in over PPPoE on the test MikroTik at the package speed; Suspend drops the session within 10 seconds; after a router reboot the user logs in again within 2 minutes.
- **Phase 3: Billing.** Item types, invoices, payments, 30-day billing cycle timers, invoice PDF.
  - Gate: the five default packages produce exactly the totals in the Billing table; expiry blocks login and payment restores it end to end; paying the activation invoice leaves `expires_at` unchanged.
- **Phase 4: Compliance logs.** nfcapd, rsyslog, Connection Logs (Annex-A), Customer Register (Annex-B), Session History, Router Logs, integrity manifest, Archive Export, off-site sync.
  - Gate: browse from a test PPPoE client, then find that connection by public IP, port and minute; the Annex-A row is complete and in column order; the manifest chain verifies; an archive restores on another machine and answers the same query offline.
- **Phase 5: NMS and alerts.** Poller, alert rules, Telegram, router page graphs, job-failure hook.
  - Gate: unplugging the router uplink sends a Telegram alert within 4 minutes and a recovery message after reconnecting; a deliberately failed job raises "Job failed".
- **Phase 6: Helpdesk.** Tickets, timeline, category report.
  - Gate: create, assign, resolve and auto-close a ticket; the report shows the right counts and average resolution time.
- **Phase 7: Hardening and handover.** Audit log trigger, login lockout, encrypted backup and restore, update, uninstall and healthcheck scripts.
  - Gate: a second fresh install with a different company name and logo is ready in under 20 minutes; an encrypted backup restores on a new VM with all database data, settings and logo (flows and syslog come from Archive Export or the off-site copy).

## Open decisions

The design works with these defaults; changing any of them is a setting or a small edit, not a redesign.

| Decision | Default in this design |
| --- | --- |
| Do package prices include tax? | No. Tax is added on top. A setting flips it. |
| Are PPPoE and CGNAT on the same MikroTik? | Yes. If NAT runs on another device, IPFIX must come from that device. |
| Billing cycle | Prepaid 30-day periods from activation time, 0 grace days. |
| Late payment | Anniversary: the period does not shift; expired days are not given back. A fully lapsed period is reactivated from today. |
| Duplicate CNIC | Allowed after a warning and an audit-logged confirmation. |
| What an expired user sees | Login rejected. No captive redirect page. |
| Router ↔ server link | Same site, same LAN, direct static IPs, no tunnel. |
| Off-site copy | Optional rsync over SSH; dashboard warns until set. |
| Alert channel | Telegram + dashboard. Email optional. |
| Address shown in Annex-A | The address on record at the time of the connection. |
| Tax rates | From the agreed table (PRA 19.5%, 16%; FBR 18%; s.236 15%). To be confirmed by a tax consultant; other provinces and ICT set their own. |
| Invoice number year | Calendar year. Switch to fiscal year (July–June) if the tax consultant asks. |
| Speeds | Symmetric: upload = download. |
| Product name | ISP Commencement Panel, codename `icpanel`. |
