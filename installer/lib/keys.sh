# shellcheck shell=bash
# Step 14: age key pair for backups and the SSH key for off-site rsync. Existing keys are never replaced.

step_keys() {
  log "Step 13/14: backup and off-site keys"
  if [[ ! -s ${BACKUP_PUB} ]]; then
    [[ -s ${BACKUP_PRIVATE_KEY} ]] || (umask 077 && age-keygen -o "${BACKUP_PRIVATE_KEY}" 2> /dev/null)
    age-keygen -y "${BACKUP_PRIVATE_KEY}" > "${BACKUP_PUB}"
    chmod 0644 "${BACKUP_PUB}"
  fi
  if [[ ! -s ${OFFSITE_KEY} ]]; then
    ssh-keygen -q -t ed25519 -N '' -C "icpanel-offsite@$(hostname)" -f "${OFFSITE_KEY}"
  fi
  chmod 0600 "${OFFSITE_KEY}"
  chown root:root "${OFFSITE_KEY}"
}
