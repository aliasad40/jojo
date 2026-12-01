# shellcheck shell=bash
# Step 8: nfcapd collector unit. Its per-router sources (/etc/icpanel/nfcapd.sources) are written by
# icpanel-nas-sync, which also starts it (step 13). Only the retention job deletes flow files.

step_nfcapd() {
  log "Step 8/15: nfcapd (IPFIX on UDP 2055)"
  [[ -f ${ICPANEL_ETC}/nfcapd.sources ]] || install -m 0644 -o root -g root /dev/null "${ICPANEL_ETC}/nfcapd.sources"
  install_units icpanel-nfcapd.service
  systemctl enable icpanel-nfcapd.service
}
