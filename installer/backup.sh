#!/usr/bin/env bash
# Encrypted backup: database (pg_dump -Fc), /etc/icpanel and the uploaded logo, encrypted to the age
# public key, into /var/backups/icpanel/icpanel-YYYYmmdd-HHMM.tar.age. Keeps 14 days.
# Run by icpanel-backup.timer (02:00) as root. Flows and syslog are covered by the off-site sync and Archive Export.
# Not included: the ClickHouse NAT logs (Alog, too large for a nightly copy). Their long-term (Annex-A) copy is
# Alog's own monthly archive in /var/backups/network-log-server/archive (network-log-server-maintenance.timer).
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

readonly KEEP_DAYS=14
WORK=""

cleanup() { [[ -z ${WORK} ]] || rm -rf "${WORK}"; }

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  [[ -s ${BACKUP_PUB} ]] || die "${BACKUP_PUB} missing; re-run install.sh"
  umask 077
  local out
  out="${BACKUP_DIR}/icpanel-$(date +%Y%m%d-%H%M).tar.age"
  WORK=$(mktemp -d "${BACKUP_DIR}/.work.XXXXXX")
  trap cleanup EXIT

  (cd / && runuser -u postgres -- pg_dump -Fc "${DB_NAME}") > "${WORK}/icpanel.dump"
  tar -cf - -C "${WORK}" icpanel.dump -C / etc/icpanel "${MEDIA_DIR#/}" \
    | age -R "${BACKUP_PUB}" > "${WORK}/backup.tar.age"
  mv -f "${WORK}/backup.tar.age" "${out}"
  # Downloads (Settings > Backup) are sent by nginx (www-data) through X-Accel-Redirect; the files are encrypted.
  find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'icpanel-*.tar.age' -exec chown root:www-data {} + -exec chmod 0640 {} +

  find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'icpanel-*.tar.age' -mtime +$((KEEP_DAYS - 1)) -delete
  log "Backup written: ${out} ($(du -h "${out}" | cut -f1))"
}

main "$@"
