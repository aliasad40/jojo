#!/usr/bin/env bash
# icpanel installer. See docs/design-v2.md, "Installer and operations scripts".
# Re-running it repairs or updates the install; existing secrets and keys are never regenerated.
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
readonly ROOT_DIR

# shellcheck source=installer/lib/common.sh
. "${ROOT_DIR}/installer/lib/common.sh"
for _lib in preflight config packages system database app network freeradius nfcapd rsyslog chrony web \
  firewall nassync keys finish; do
  # shellcheck source=/dev/null
  . "${ROOT_DIR}/installer/lib/${_lib}.sh"
done
unset _lib

INSTALL_MODE=install
CONFIG_FILE=""

usage() {
  cat <<'EOF'
Usage: sudo ./install.sh [--config FILE]

Installs or repairs the ISP Commencement Panel on Ubuntu 26.04 LTS.

  --config FILE   Unattended install: KEY=value answers (see installer/install.conf.example).
                  The file holds the admin password: delete it after the install.
  --update        Used by installer/update.sh: no prompts, reuses the saved answers, no seeding.
  -h, --help      This help.
EOF
}

parse_args() {
  while (( $# )); do
    case $1 in
      --config)
        [[ -n ${2:-} ]] || { usage >&2; exit 64; }
        CONFIG_FILE=$2
        shift 2
        ;;
      --update) INSTALL_MODE=update; shift ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; exit 64 ;;
    esac
  done
}

collect_answers() {
  if [[ ${INSTALL_MODE} == update ]]; then
    [[ -r ${ANSWERS_FILE} ]] || die "${ANSWERS_FILE} not found: run install.sh first"
    load_answers
  elif [[ -n ${CONFIG_FILE} ]]; then
    load_config_file "${CONFIG_FILE}"
  else
    prompt_config
  fi
}

# Rollback path for updates: an encrypted backup taken with the currently installed scripts.
pre_update_backup() {
  if [[ -x ${ICPANEL_HOME}/installer/backup.sh && -s ${BACKUP_PUB} ]]; then
    log "Backup before update"
    "${ICPANEL_HOME}/installer/backup.sh"
  else
    warn "No backup taken before the update (backup script or key missing)"
  fi
}

main() {
  parse_args "$@"
  log "icpanel ${ICPANEL_VERSION} installer (${INSTALL_MODE})"
  preflight
  collect_answers
  [[ ${INSTALL_MODE} == update ]] && pre_update_backup

  step_packages
  step_system
  save_answers
  step_database
  step_app
  step_network
  step_freeradius
  step_nfcapd
  step_rsyslog
  step_chrony
  step_web
  step_firewall
  step_nas_sync
  step_keys
  step_finish
}

main "$@"
