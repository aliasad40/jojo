# shellcheck shell=bash
# Step 12: ufw defaults. The rules themselves are written by icpanel-nas-sync (step 13),
# which also owns them on every router or allow-list change.
# SSH settings are left to the admin: turning off password login from here locks out admins who log in
# with a password while another account (root, a provider key) has an authorized_keys file.

step_firewall() {
  log "Step 12/15: firewall defaults"
  ufw default deny incoming > /dev/null
  ufw default allow outgoing > /dev/null
  undo_old_ssh_dropin
}

# Earlier builds installed a key-only SSH drop-in; remove it so password logins keep working.
undo_old_ssh_dropin() {
  local dropin=/etc/ssh/sshd_config.d/10-icpanel.conf
  [[ -f ${dropin} ]] || return 0
  rm -f "${dropin}"
  sshd -t || die "sshd config test failed after removing ${dropin}"
  systemctl try-reload-or-restart ssh.service
  warn "Removed ${dropin}: icpanel no longer turns off SSH password login"
}
