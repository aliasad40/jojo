#!/usr/bin/env bash
# Remove icpanel. By default the app and the Alog services go and the data stays: database, /etc/icpanel,
# flows, syslog, archive, integrity manifest, backups, and Alog's ClickHouse NAT logs, config and archive.
#   --purge  also deletes all of that. Refused unless an Archive Export covering the retention window
#            exists (or --i-understand-compliance-loss is given), a typed confirmation that Alog's NAT-log
#            archive was copied off the server, and a final typed confirmation.
# Packages and ufw rules are left in place (removing the SSH rule could lock you out).
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

readonly FR_DIR=/etc/freeradius/3.0
PURGE=0
FORCE_LOSS=0

usage() { printf 'Usage: sudo uninstall.sh [--purge [--i-understand-compliance-loss]]\n'; }

# Archive files are named icpanel-archive-<from>-<to>.tar.zst (app/compliance/archive.py). One must cover
# from (today - 400 days, or the install date if later) up to yesterday.
covering_archive() {
  local need_from need_to installed f name
  need_from=$(date -d '-400 days' +%F)
  installed=$(cat "${ICPANEL_ETC}/installed-on" 2> /dev/null || true)
  if [[ ${installed} =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ && ${installed} > ${need_from} ]]; then need_from=${installed}; fi
  need_to=$(date -d yesterday +%F)
  for f in "${ARCHIVE_DIR}"/icpanel-archive-*.tar.zst; do
    [[ -f ${f} ]] || continue
    name=${f##*/}
    [[ ${name} =~ ^icpanel-archive-([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9]{4}-[0-9]{2}-[0-9]{2})\.tar\.zst$ ]] || continue
    if [[ ! ${BASH_REMATCH[1]} > ${need_from} && ! ${BASH_REMATCH[2]} < ${need_to} ]]; then
      printf '%s\n' "${f}"
      return 0
    fi
  done
  return 1
}

check_purge_allowed() {
  local archive answer
  if archive=$(covering_archive); then
    log "Archive Export found: ${archive}"
    warn "--purge deletes ${ARCHIVE_DIR}, the ClickHouse NAT logs and ${ALOG_BACKUP_DIR} too. Copy the archives OFF this server first and keep them for 1 year."
  elif (( FORCE_LOSS )); then
    warn "No Archive Export covers the last 400 days. Compliance logs (PECA 2016 s.32) will be LOST."
  else
    die "No Archive Export covering the last 400 days in ${ARCHIVE_DIR}. Run Compliance > Archive Export and copy it off the server, or pass --i-understand-compliance-loss."
  fi
  # The Archive Export covers the panel's data; the ClickHouse NAT logs live only in Alog's monthly archive.
  warn "--purge drops the ClickHouse NAT logs (network_logs) and deletes Alog's archive ${ALOG_BACKUP_DIR}/archive."
  read -r -p "Type ALOG ARCHIVE COPIED once that archive is copied OFF this server: " answer
  [[ ${answer} == "ALOG ARCHIVE COPIED" ]] || die "Aborted: copy ${ALOG_BACKUP_DIR}/archive off the server first"
  read -r -p "Type DELETE ALL DATA to delete the database, logs, flows, backups and settings: " answer
  [[ ${answer} == "DELETE ALL DATA" ]] || die "Aborted"
}

remove_app() {
  local units
  units=$(systemctl list-unit-files --plain --no-legend 'icpanel-*' | awk '{print $1}' | grep -v '@\.service$' || true)
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl disable --now ${units}
  rm -f /etc/systemd/system/icpanel-*
  rm -f /etc/systemd/system/freeradius.service.d/icpanel.conf
  systemctl daemon-reload

  rm -f /etc/nginx/sites-enabled/icpanel /etc/nginx/sites-available/icpanel
  if systemctl is-active --quiet nginx; then systemctl reload nginx; fi

  rm -f /etc/rsyslog.d/30-icpanel.conf /etc/chrony/conf.d/icpanel.conf
  systemctl try-restart rsyslog chrony

  # FreeRADIUS has nothing to serve without the panel database.
  systemctl disable --now freeradius
  rm -f "${FR_DIR}/sites-enabled/icpanel" "${FR_DIR}/sites-available/icpanel" \
    "${FR_DIR}/mods-enabled/icpanel-sql" "${FR_DIR}/mods-available/icpanel-sql"
  rm -rf "${FR_DIR}/mods-config/sql/icpanel"

  remove_alog

  rm -f /etc/sudoers.d/icpanel "${NAS_SYNC}" "${SERVICE_CONTROL}" /etc/ssh/sshd_config.d/10-icpanel.conf
  systemctl try-reload-or-restart ssh.service
  rm -rf "${ICPANEL_HOME}"
  log "App removed. Kept: database ${DB_NAME}, ${ICPANEL_ETC}, ${DATA_DIR}, /var/log/icpanel, ${BACKUP_DIR}."
}

# Alog services and code go; ClickHouse (NAT logs), Redis, its config, data and archive stay unless --purge.
remove_alog() {
  local units
  units=$(systemctl list-unit-files --plain --no-legend 'network-log-server-*' | awk '{print $1}' || true)
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl disable --now ${units}
  # Units and our OnFailure= drop-in directories (network-log-server-*.service.d).
  rm -rf /etc/systemd/system/network-log-server-*
  systemctl daemon-reload
  rm -rf "${ALOG_HOME}"
  rm -f "${NLS_ADMIN}"
  log "Alog removed. Kept: ClickHouse database network_logs, Redis, ${ALOG_ETC}, ${ALOG_DATA}, ${ALOG_BACKUP_DIR}."
}

purge_alog() {
  local password
  password=$(env_get CLICKHOUSE_DEFAULT_PASSWORD "${ALOG_ETC}/clickhouse-default.password")
  if [[ -n ${password} ]] && systemctl is-active --quiet clickhouse-server; then
    ch_query default "${password}" 'DROP DATABASE IF EXISTS network_logs SYNC' \
      || warn "Could not drop ClickHouse database network_logs"
  else
    warn "ClickHouse not running or its password file is missing: database network_logs was not dropped"
  fi
  rm -f /etc/clickhouse-server/users.d/icpanel.xml /etc/clickhouse-server/config.d/icpanel.xml \
    /etc/redis/icpanel.conf /etc/sysctl.d/60-icpanel-alog.conf
  sed -i '\|^include /etc/redis/icpanel.conf$|d' /etc/redis/redis.conf 2> /dev/null || true
  systemctl try-restart clickhouse-server redis-server
  rm -rf "${ALOG_ETC}" "${ALOG_DATA}" "${ALOG_LOG_DIR}" "${ALOG_BACKUP_DIR}"
  if id -u netlog > /dev/null 2>&1; then userdel netlog; fi
}

purge_data() {
  purge_alog
  psql_admin -c "DROP DATABASE IF EXISTS ${DB_NAME} WITH (FORCE)" -c "DROP ROLE IF EXISTS ${DB_USER}"
  # The integrity manifest is append-only (chattr +a); clear the flag so it can be deleted.
  if [[ -d ${INTEGRITY_DIR} ]]; then chattr -R -a "${INTEGRITY_DIR}" 2> /dev/null || true; fi
  rm -rf "${DATA_DIR}" /var/log/icpanel "${BACKUP_DIR}" "${ICPANEL_ETC}" /root/icpanel-mikrotik.rsc
  if id -u icpanel > /dev/null 2>&1; then userdel icpanel; fi
  log "All icpanel data deleted. ${BACKUP_PRIVATE_KEY} (if still here) and ufw rules were left alone."
}

main() {
  while (( $# )); do
    case $1 in
      --purge) PURGE=1 ;;
      --i-understand-compliance-loss) FORCE_LOSS=1 ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; exit 64 ;;
    esac
    shift
  done
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  (( FORCE_LOSS == 0 || PURGE )) || die "--i-understand-compliance-loss only goes with --purge"
  if (( PURGE )); then check_purge_allowed; fi
  remove_app
  if (( PURGE )); then purge_data; fi
}

main "$@"
