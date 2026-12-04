# shellcheck shell=bash
# Step 3: icpanel system user and directories (design "Paths on disk").

step_system() {
  log "Step 3/14: icpanel user and directories"
  if ! id -u icpanel > /dev/null 2>&1; then
    useradd --system --home-dir "${DATA_DIR}" --no-create-home --shell /usr/sbin/nologin icpanel
  fi
  # Code is root-owned and read-only for the panel user.
  install -d -m 0755 -o root -g root "${ICPANEL_HOME}" "${ICPANEL_HOME}/bin" "${DATA_DIR}" /var/log/icpanel
  install -d -m 0750 -o root -g icpanel "${ICPANEL_ETC}" "${INTEGRITY_DIR}"
  # 0751: the panel (group) lists backups; nginx may open a file by name (X-Accel-Redirect downloads).
  install -d -m 0751 -o root -g icpanel "${BACKUP_DIR}"
  install -d -m 0755 -o icpanel -g icpanel "${STATIC_DIR}" "${MEDIA_DIR}" "${MEDIA_DIR}/branding"
  # Archives are plaintext IPDR: not world-readable. Group www-data (setgid: new files inherit it) so nginx can send
  # them (X-Accel-Redirect /protected-archives/); build_archive makes each file 0640.
  install -d -m 2750 -o icpanel -g www-data "${ARCHIVE_DIR}"
  find "${ARCHIVE_DIR}" -maxdepth 1 -name 'icpanel-archive-*' -type f -exec chgrp www-data {} + -exec chmod 0640 {} +
  # Auto-update: the hourly check (as icpanel) writes update-status.json here; the panel reads it.
  install -d -m 0750 -o icpanel -g icpanel "${DATA_DIR}/state"
  # Settings > Backup > Restore uploads (backup and key); the root helper moves them out before use.
  install -d -m 0700 -o icpanel -g icpanel "${DATA_DIR}/restore-upload"
  # uninstall.sh --purge uses this as the start of the data an Archive Export must cover.
  [[ -s ${ICPANEL_ETC}/installed-on ]] || date +%F > "${ICPANEL_ETC}/installed-on"
  install_units icpanel-alert@.service
}

# Copy unit files from deploy/systemd and reload systemd.
install_units() {
  local unit
  for unit in "$@"; do
    render "${ROOT_DIR}/deploy/systemd/${unit}" "/etc/systemd/system/${unit}" 0644 root:root
  done
  systemctl daemon-reload
}

# Install deploy/systemd/TEMPLATE as /etc/systemd/system/UNIT.d/icpanel.conf for each UNIT, then reload.
# Usage: install_dropin TEMPLATE UNIT...
install_dropin() {
  local src=$1 unit
  shift
  for unit in "$@"; do
    install -d -m 0755 -o root -g root "/etc/systemd/system/${unit}.d"
    render "${ROOT_DIR}/deploy/systemd/${src}" "/etc/systemd/system/${unit}.d/icpanel.conf" 0644 root:root
  done
  systemctl daemon-reload
}
