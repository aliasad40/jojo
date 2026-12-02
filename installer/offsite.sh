#!/usr/bin/env bash
# Off-site copy: rsync over SSH of the encrypted backups, flow files, router syslog, the integrity manifest and
# Alog's monthly NAT-log archive to SiteSettings.offsite_target (user@host:path). Nothing to do when the target is empty.
# Run by icpanel-offsite.timer (03:00) as root. A failure exits non-zero, so OnFailure= raises an alert.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

readonly KNOWN_HOSTS=/var/lib/icpanel/offsite_known_hosts

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  local target
  target=$(db_query "SELECT offsite_target FROM core_sitesettings ORDER BY id LIMIT 1")
  target=${target//[[:space:]]/}
  if [[ -z ${target} ]]; then
    log "Off-site target not set; nothing to do."
    return 0
  fi
  # user@host:path; user and host must not start with "-" (no ssh option injection).
  [[ ${target} =~ ^[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:[A-Za-z0-9._/-]+$ ]] \
    || die "offsite_target '${target}' is not user@host:path"
  [[ -s ${OFFSITE_KEY} ]] || die "${OFFSITE_KEY} missing; re-run install.sh"

  # First connection trusts and pins the host key (accept-new); a changed key fails the sync.
  local ssh_cmd="ssh -i ${OFFSITE_KEY} -o BatchMode=yes -o ConnectTimeout=30"
  ssh_cmd+=" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=${KNOWN_HOSTS}"
  local -a sources=("${BACKUP_DIR}" "${FLOW_DIR}" "${SYSLOG_DIR}" "${INTEGRITY_DIR}")
  # Alog's monthly NAT-log archive (Annex-A): the only long-term copy of the ClickHouse data.
  if [[ -d ${ALOG_BACKUP_DIR}/archive ]]; then sources+=("${ALOG_BACKUP_DIR}/archive"); fi
  # --relative keeps full paths on the target (…/var/lib/icpanel/flows/…). No --delete: the off-site copy
  # keeps files that retention removed here. Work dirs and half-written files (.tmp, .partial) are skipped.
  rsync -a --relative --partial --exclude '.work.*' --exclude '*.tmp' --exclude '*.partial' -e "${ssh_cmd}" \
    "${sources[@]}" "${target%/}/"
  touch "${OFFSITE_STAMP}"
  log "Off-site sync to ${target} done"
}

main "$@"
