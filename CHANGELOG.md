# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [SemVer](https://semver.org/).

## [Unreleased]

## [1.0.8] - 2026-12-28

### Fixed
- Self-update: a rolled-back update left every timer (billing, expiry, jobs, backup, ...) stopped, and each later
  update then failed its health check and rolled back again. An update now starts the timers also when none was
  running, before its final health check, and a clean rollback starts them too.
- Install and update wait for apt's locks (apt-daily, unattended-upgrades) instead of failing: the dpkg lock is
  waited for, a lists or archives lock is retried for up to 5 minutes.

## [1.0.7] - 2026-12-28

### Removed
- About page (credits, disclaimer, Urdu text) and its sidebar and user-menu links.

## [1.0.6] - 2026-12-04

### Changed
- PTA Inspection Report: Download PDF replaces browser printing. The PDF is made on the server: no browser URL or
  date on the pages, the Documents Checklist is A4 portrait and Pages 1-5 landscape, with "Page X of Y" numbers.
  Pending changes are saved before the download.
- Fill from logs takes two connections of the same customer when only one customer was online in the last 24 hours.

## [1.0.5] - 2026-12-04

### Added
- Daily integrity verify timer (icpanel-verify): the chain head is anchored in the audit log, so a cut or
  rewritten chain is reported.
- Resolve button (Admin) for open alerts.
- Login Attempts gives clearer reasons: already connected, username typed differently, customer not synced to
  RADIUS, unknown username, MAC binding without a Calling-Station-Id.

### Fixed
- Billing: closing a customer voids future unpaid invoices; a package change re-prices the pending renewal
  invoice; invoices show the tax rates in force when they were issued; late fines can no longer be added twice
  by parallel runs; a duplicate static IP gives a form error instead of a server error; editing a customer no
  longer writes back an old status or expiry.
- RADIUS: an interim update reopens a session that was marked Stale-Session (Simultaneous-Use is enforced again);
  the router shown in Login Attempts is correct; freeradius restarts only when the router list changes; firewall
  rules for a new router are added before old ones are removed.
- Compliance: IPDR cleanup always runs with compliance cleanup; archive downloads are served by nginx (large files
  no longer cut off); stuck jobs are failed and alerted; archive file names carry the job number; IPDR purge stops
  the receiver and empties the queue first; CSV exports say their times are UTC; archives are not world-readable.
- Monitoring: alerts use the site time zone; "down since" no longer moves forward; interface and CPU alerts close
  only after the link or CPU stays good (no flapping notifications); a lower severity does not notify again;
  router page does not try the live API of a router that is down.
- UI: an expired session sends you to the login page instead of an empty panel; navigation highlights the right
  item; "update already running" is shown as information; helpdesk keeps a deactivated assignee; ticket report
  shows an empty state.
- Installer and updates: timers are paused during an update; an update no longer changes the time zone or
  upgrades unrelated packages; self-update verifies the release SHA256; release fails if VERSION does not match
  the tag; backup checks free disk space first; router count and allow-list checks read the database.

## [1.0.4] - 2026-12-04

### Added
- Reopen account (Admin) for a closed customer. The service comes back as active only while an already billed
  period is still running; otherwise it is expired (Reactivate bills a new period) or waits for Activate.

### Fixed
- Security: an Admin who is not a superuser can no longer reset a superuser's password, edit or deactivate a
  superuser, or restore a backup (a restore replaces users and the audit log).
- Failed self-update rollback: the rollback no longer stops itself; the database is put back from a snapshot
  taken just before the update (no backup key needed) and the previous release is reinstalled, system files
  included. An incomplete rollback is reported as such. A version that failed is not auto-retried every hour.
- Updates and restores can no longer run at the same time; self-update refuses older versions.
- Server clock: alert (and health-check warning) when the clock is more than 5 s off NTP or runs on its own
  local clock, not only when unsynchronised. chrony gets plain-NTP fallback servers and steps large offsets.
- No false "RADIUS down" alert from one slow self-test reply; a failed self-test now logs radclient's output.
- Annex-A searches also find NAT logs of routers that were deleted or changed IP, and a result cut off at the
  row limit is flagged even with "Only unattributed".
- Resuming a service whose period ran out during the suspension makes it expired instead of active.
- Login Attempts no longer stores the password of accepted logins (existing ones are erased).
- The 400-day retention job can delete old integrity CSVs (it failed with a permission error).

## [1.0.3] - 2026-12-04

### Added
- Login Attempts page (Operator): every PPPoE login with username, typed password (PAP logins only; CHAP and
  MS-CHAP never send it), accepted/rejected, the reason (wrong password, user not found, account not active,
  already connected, MAC binding), MAC and router. Kept 90 days.

## [1.0.2] - 2026-12-03

### Fixed
- After an update the "new version available" banner and Update now button disappear at once instead of
  lingering until the next hourly check; Update now no longer re-applies the installed version.

## [1.0.1] - 2026-12-03

### Fixed
- Go-live cleanup no longer fails with a server error (500) when the audit log is selected; before, nothing at
  all was deleted.
- Clearing customers keeps the RADIUS self-test user, so updates and the health check keep passing.
- "Take a backup first" now waits for the backup to finish before deleting anything.

### Added
- Go-live cleanup: "User accounts" (every user except superusers) and "IPDR" (NAT logs, log archives and
  integrity files; needs IPDR typed to confirm, cannot be restored).
- Users page: superusers can make another user a superuser.
- Settings > System: "Check for updates" button.

### Added (recent)
- Auto-update: a VERSION file is the single source of truth; each install checks GitHub hourly, shows a
  login banner when a newer release is out, and (Settings > System) can apply it on demand or automatically
  with auto-rollback on failure.
- Go-live cleanup tool (Settings, superuser only): clear logs, sessions, customers, billing and more before
  going live, with a backup-first option.
- NMS status page shows each router's clock and the server time, plus company helpline and support email.
- Settings > Date & time: panel timezone and upstream NTP server, applied to the server OS and pushed to
  routers via the generated MikroTik script.
- Invoices show the tax percentage applied.

### Changed (recent)
- A NAS can be deleted even while customers reference it; those customers keep working and fall back to a
  broadcast disconnect.

### Removed
- IPFIX flows (nfcapd, UDP 2055), the "syslog srcnat" Annex-A source and Router Logs (rsyslog, UDP 5140):
  every router sends its NAT log lines to Alog only. The router script removes the old entries on import;
  update.sh stops nfcapd, removes the rsyslog input and deletes the stored flow and router-syslog files.

### Added
- M0: repository skeleton, design v2, installer preflight, Phase 0 lab kit, CI (shellcheck, line endings).
- RouterOS v6 and v7 per router (script syntax and Annex-A source follow the version).
- Django apps: customers, RADIUS sync/CoA/session hygiene, 30-day billing with tax engine and PDF invoices,
  Annex-A (IPFIX and syslog srcnat) and Annex-B, integrity manifest, archive, retention, NMS with Discord
  alerts, helpdesk, settings, users, audit log.
- UI: dark sidebar with icons, one page layout across all screens, phone card view, login page with company
  logo and optional background picture; Bootstrap Icons vendored; hashed static file names after updates.
- Customers: 4-step new-customer wizard with saved drafts (Incomplete tab, discard, purged after 30 days),
  private CNIC front/back pictures (JPEG/PNG/PDF, audited views), mobile and CNIC typed without dashes,
  coordinates up to 8 decimals with an automatic Google Maps link. Migration `customers 0002` rewrites stored
  mobile numbers to `03001234567` (no audit row per number; this note is the record).
- Billing: one-time charges listed before monthly charges, A4 invoice layout that never overlaps, Finance page
  (collections, receivables aging, expiring services).
- Annex-A: latest connections shown by default, filters for time, router, protocol, app, every IP/port and
  subscriber; one time budget per search.
- Dashboard: customer tickets card and finance tiles. Backup alerts are off by default (Settings switch).
- Full installer (`install.sh`, `--config`), deploy templates, ops scripts (update, backup, restore,
  healthcheck, uninstall, offsite), CI (shellcheck, ruff, pytest on PostgreSQL, install test, release).
- Alerts go to a Discord webhook instead of Telegram (upgrading drops the old Telegram settings; paste a webhook in Settings > Notifications).
- NMS: Cacti-style interface traffic graphs (5-minute, 30-minute, 2-hour and 1-day averages and maxima, kept up to 400 days).
- Staff (HR) directory; log pages state the 1-year retention required by PTA; company logo and name only on the login page.
