#!/usr/bin/env bash
# Restore an encrypted backup: database, /etc/icpanel and the uploaded logo. Destroys the current database.
# Usage: sudo restore.sh <icpanel-YYYYmmdd-HHMM.tar.age> <age private key file>
# On a new server run install.sh first (any answers), then this. If the new server's IP or panel address
# differ from the old one, re-run install.sh afterwards. Flows and syslog come from the off-site copy
# or an Archive Export. A backup of the current state is taken first (the way back from a wrong restore).
# /etc/network-log-server (Alog) is per server and never restored: the ClickHouse NAT logs stay this server's,
# and the panel keeps this server's ClickHouse password.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

WORK=""
cleanup() { [[ -z ${WORK} ]] || rm -rf "${WORK}"; }

stop_panel() {
  local units
  units=$(systemctl list-units --all --plain --no-legend 'icpanel-*' | awk '{print $1}')
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl stop ${units}
  systemctl stop freeradius
}

start_panel() {
  systemctl start freeradius icpanel-web.service icpanel-nms.service
  systemctl start 'icpanel-*.timer'
}

# /etc/network-log-server (Alog, ClickHouse passwords) is per server and not in the backup. The restored
# icpanel.env carries the OLD server's ClickHouse read-only password: put this server's back, or NAT search fails.
keep_local_clickhouse_password() {
  local ro_pw
  ro_pw=$(env_get NLS_CLICKHOUSE_RO_PASSWORD "${ALOG_ENV}")
  if [[ -n ${ro_pw} ]]; then
    env_set ICPANEL_CH_PASSWORD "${ro_pw}"
  else
    warn "${ALOG_ENV} has no NLS_CLICKHOUSE_RO_PASSWORD: NAT log search will fail until install.sh is re-run"
  fi
}

restore_database() {
  local password
  password=$(env_get ICPANEL_DB_PASSWORD)
  [[ ${password} =~ ^[0-9a-f]{32,}$ ]] || die "restored ICPANEL_DB_PASSWORD is not hex"
  (cd / && runuser -u postgres -- dropdb --if-exists --force "${DB_NAME}")
  # Password via stdin, never argv. The role takes the password from the restored env file.
  psql_admin <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${DB_USER}') THEN CREATE ROLE ${DB_USER} LOGIN; END IF;
END \$\$;
ALTER ROLE ${DB_USER} WITH LOGIN PASSWORD '${password}';
SQL
  (cd / && runuser -u postgres -- createdb -O "${DB_USER}" -E UTF8 -T template0 "${DB_NAME}")
  (cd / && runuser -u postgres -- pg_restore --exit-on-error --no-owner --role="${DB_USER}" -d "${DB_NAME}") \
    < "${WORK}/icpanel.dump"
}

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  [[ $# -eq 2 ]] || die "Usage: restore.sh <backup.tar.age> <age private key file>"
  local backup=$1 key=$2 answer
  [[ -r ${backup} ]] || die "Cannot read ${backup}"
  [[ -r ${key} ]] || die "Cannot read ${key}"
  [[ -x ${MANAGE} ]] || die "icpanel is not installed here; run install.sh first"

  WORK=$(mktemp -d /var/tmp/icpanel-restore.XXXXXX)
  trap cleanup EXIT
  log "Decrypting ${backup}"
  age -d -i "${key}" "${backup}" | tar -xf - -C "${WORK}"
  [[ -s ${WORK}/icpanel.dump && -s ${WORK}/etc/icpanel/icpanel.env ]] || die "Not an icpanel backup"

  read -r -p "This REPLACES the database, /etc/icpanel and the logo on $(hostname). Type RESTORE: " answer
  [[ ${answer} == RESTORE ]] || die "Aborted"

  # Safety copy of what is about to be dropped (with this server's backup key).
  log "Backup of the current state before the restore"
  if ! "${ICPANEL_HOME}/installer/backup.sh"; then
    read -r -p "The safety backup FAILED. Type CONTINUE to restore anyway without one: " answer
    [[ ${answer} == CONTINUE ]] || die "Aborted"
  fi

  stop_panel
  rsync -a "${WORK}/etc/icpanel/" "${ICPANEL_ETC}/"
  keep_local_clickhouse_password
  rsync -a --delete "${WORK}/${MEDIA_DIR#/}/" "${MEDIA_DIR}/"
  restore_database
  as_icpanel migrate --noinput
  "${NAS_SYNC}"
  start_panel
  log "Restore done. Check with: sudo ${ICPANEL_HOME}/installer/healthcheck.sh"
}

main "$@"
