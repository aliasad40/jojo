#!/usr/bin/env bash
# Remove icpanel. By default the app goes and the data stays: database, /etc/icpanel, flows, syslog,
# archive, integrity manifest and backups.
#   --purge  also deletes all of that. Refused unless an Archive Export covering the retention window
#            exists (or --i-understand-compliance-loss is given), plus a typed confirmation.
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
    warn "--purge deletes ${ARCHIVE_DIR} too. Copy that file OFF this server first and keep it for 1 year."
  elif (( FORCE_LOSS )); then
    warn "No Archive Export covers the last 400 days. Compliance logs (PECA 2016 s.32) will be LOST."
  else
    die "No Archive Export covering the last 400 days in ${ARCHIVE_DIR}. Run Compliance > Archive Export and copy it off the server, or pass --i-understand-compliance-loss."
  fi
  read -r -p "Type DELETE ALL DATA to delete the database, logs, flows, backups and settings: " answer
  [[ ${answer} == "DELETE ALL DATA" ]] || die "Aborted"
}

remove_app() {
  local units
  units=$(systemctl list-unit-files --plain --no-legend 'icpanel-*' | awk '{print $1}' | grep -v '@\.service$' || true)
  # shellcheck disable=SC2086  # unit names have no spaces
  [[ -z ${units} ]] || systemctl disable --now ${units}
  rm -f /etc/systemd/system/icpanel-*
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

  rm -f /etc/sudoers.d/icpanel "${NAS_SYNC}" /etc/ssh/sshd_config.d/10-icpanel.conf
  systemctl try-reload-or-restart ssh.service
  rm -rf "${ICPANEL_HOME}"
  log "App removed. Kept: database ${DB_NAME}, ${ICPANEL_ETC}, ${DATA_DIR}, /var/log/icpanel, ${BACKUP_DIR}."
}

purge_data() {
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
