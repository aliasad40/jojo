# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [SemVer](https://semver.org/).

## [Unreleased]

### Added
- M0: repository skeleton, design v2, installer preflight, Phase 0 lab kit, CI (shellcheck, line endings).
- RouterOS v6 and v7 per router (script syntax and Annex-A source follow the version).
- Django apps: customers, RADIUS sync/CoA/session hygiene, 30-day billing with tax engine and PDF invoices,
  Annex-A (IPFIX and syslog srcnat) and Annex-B, integrity manifest, archive, retention, NMS with Telegram
  alerts, helpdesk, settings, users, audit log.
- Full installer (`install.sh`, `--config`), deploy templates, ops scripts (update, backup, restore,
  healthcheck, uninstall, offsite), CI (shellcheck, ruff, pytest on PostgreSQL, install test, release).
