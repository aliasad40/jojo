# shellcheck shell=bash
# Step 12: ufw defaults and key-only SSH. The rules themselves are written by icpanel-nas-sync (step 13),
# which also owns them on every router or allow-list change.

step_firewall() {
  log "Step 12/15: firewall defaults and SSH"
  ufw default deny incoming > /dev/null
  ufw default allow outgoing > /dev/null
  ssh_key_only
}

# Disable SSH password login only when the admin running the installer has a key, so nobody is locked out.
ssh_key_only() {
  [[ -d /etc/ssh/sshd_config.d ]] && command -v sshd > /dev/null || return 0
  local user=${SUDO_USER:-root} home
  home=$(getent passwd "${user}" | cut -d: -f6)
  if [[ ! -s ${home}/.ssh/authorized_keys ]]; then
    warn "No SSH key for ${user}: SSH password login stays on. Add a key and re-run install.sh to turn it off."
    return 0
  fi
  render "${ROOT_DIR}/deploy/ssh/10-icpanel.conf" /etc/ssh/sshd_config.d/10-icpanel.conf 0644 root:root
  sshd -t || die "sshd config test failed"
  systemctl try-reload-or-restart ssh.service
}
