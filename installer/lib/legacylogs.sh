# shellcheck shell=bash
# Step 8: remove what older releases used besides Alog: the nfcapd IPFIX collector (UDP 2055) and the rsyslog
# router-syslog input (UDP 5140), with their stored files. Annex-A NAT logs live in Alog (ClickHouse) only.
# Nothing to do on a new install.

readonly LEGACY_FLOW_DIR=/var/lib/icpanel/flows
readonly LEGACY_SYSLOG_DIR=/var/log/icpanel/syslog

step_legacy_logs() {
  log "Step 8/14: remove IPFIX and router syslog (older releases)"
  if [[ -f /etc/systemd/system/icpanel-nfcapd.service ]]; then
    systemctl disable --now icpanel-nfcapd.service || true
    rm -f /etc/systemd/system/icpanel-nfcapd.service
    systemctl daemon-reload
  fi
  rm -f "${ICPANEL_ETC}/nfcapd.sources"
  if [[ -f /etc/rsyslog.d/30-icpanel.conf ]]; then
    rm -f /etc/rsyslog.d/30-icpanel.conf
    systemctl try-restart rsyslog  # frees UDP 5140 (and 514 on a pre-Alog install)
  fi
  rm -rf "${LEGACY_FLOW_DIR}" "${LEGACY_SYSLOG_DIR}"
}
