#!/usr/bin/env bash
# Phase 0 lab kit, server side. TEST VM ONLY: it edits FreeRADIUS, rsyslog and chrony config.
# Every change is marked "icpanel-phase0" and removed by the cleanup command.
# shellcheck disable=SC2154  # ROUTER_IP, SECRET, API_PASSWORD are loaded from the state file
set -Eeuo pipefail

KIT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=../../installer/lib/common.sh
. "${KIT_DIR}/../../installer/lib/common.sh"

readonly STATE=/root/icpanel-phase0.env
readonly RSC_OUT=/root/phase0-router.rsc
readonly FLOW_DIR=/var/tmp/phase0-flows
readonly NFCAPD_PID=/run/phase0-nfcapd.pid
readonly FR_DIR=/etc/freeradius/3.0
readonly FR_USERS=${FR_DIR}/mods-config/files/authorize
readonly RSYSLOG_CONF=/etc/rsyslog.d/10-icpanel-phase0.conf
readonly SYSLOG_OUT=/var/log/phase0-router.log
readonly CHRONY_CONF=/etc/chrony/conf.d/icpanel-phase0.conf
readonly MARK_BEGIN="# BEGIN icpanel-phase0"
readonly MARK_END="# END icpanel-phase0"
readonly TEST_USER=phase0

usage() {
  cat <<'EOF'
Usage: sudo tools/phase0/server-phase0.sh <command>

  setup <router-ip> <server-ip>  Install FreeRADIUS, nfdump, chrony; configure them for the
                                 test router; write /root/phase0-router.rsc
  acct                           Show the latest RADIUS accounting records (test T1)
  coa <rate>                     Change the live speed of user "phase0", e.g. coa 5M/5M (T2)
  disconnect                     Disconnect user "phase0" (T2)
  flows                          Show recent flows: raw (all IPFIX fields) and NAT columns (T3, T4)
  syslog                         Show the last router syslog lines (T6)
  stats                          Flow count and disk use so far (T5)
  cleanup                        Remove every phase0 change (packages stay installed)
EOF
}

valid_ip() {
  [[ $1 =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
  local octet
  for octet in "${BASH_REMATCH[@]:1}"; do (( octet <= 255 )) || return 1; done
}

load_state() {
  [[ -r ${STATE} ]] || die "Run setup first (${STATE} not found)"
  # shellcheck source=/dev/null
  . "${STATE}"
}

remove_block() {  # remove our marked block from a config file, if present
  [[ -f $1 ]] && sed -i "/^${MARK_BEGIN}\$/,/^${MARK_END}\$/d" "$1"
  return 0
}

cmd_setup() {
  local router_ip=${1:-} server_ip=${2:-}
  if ! valid_ip "${router_ip}" || ! valid_ip "${server_ip}"; then
    die "setup needs <router-ip> <server-ip>"
  fi
  [[ ! -d /opt/icpanel ]] || die "/opt/icpanel exists: this looks like a real install, refusing"
  local answer
  read -r -p "This changes FreeRADIUS, rsyslog and chrony on THIS machine. Type TEST to continue: " answer
  [[ ${answer} == TEST ]] || die "Aborted"

  log "Installing packages"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq freeradius freeradius-utils nfdump chrony openssl

  # Keep secrets from an earlier run so the router config stays valid.
  local secret api_password
  if [[ -r ${STATE} ]]; then
    # shellcheck source=/dev/null
    . "${STATE}"; secret=${SECRET}; api_password=${API_PASSWORD}
  else
    secret=$(openssl rand -hex 16); api_password=$(openssl rand -hex 12)
  fi
  install -m 600 /dev/null "${STATE}"
  printf 'ROUTER_IP=%s\nSERVER_IP=%s\nSECRET=%s\nAPI_PASSWORD=%s\n' \
    "${router_ip}" "${server_ip}" "${secret}" "${api_password}" > "${STATE}"

  log "FreeRADIUS: client ${router_ip} and test user ${TEST_USER}"
  remove_block "${FR_DIR}/clients.conf"
  cat >> "${FR_DIR}/clients.conf" <<EOF
${MARK_BEGIN}
client phase0-router {
  ipaddr = ${router_ip}
  secret = ${secret}
}
${MARK_END}
EOF
  remove_block "${FR_USERS}"
  local users_tmp
  users_tmp=$(mktemp)
  cat > "${users_tmp}" <<EOF
${MARK_BEGIN}
${TEST_USER} Cleartext-Password := "Phase0-Test-1"
  Mikrotik-Rate-Limit = "10M/10M",
  Acct-Interim-Interval = 300
${MARK_END}
EOF
  cat "${FR_USERS}" >> "${users_tmp}"
  cat "${users_tmp}" > "${FR_USERS}"   # keeps owner and mode of the original file
  rm -f "${users_tmp}"
  freeradius -XC > /dev/null || die "FreeRADIUS config check failed; run: freeradius -XC"
  systemctl restart freeradius

  log "rsyslog: UDP 514 -> ${SYSLOG_OUT}"
  cat > "${RSYSLOG_CONF}" <<EOF
# icpanel-phase0
module(load="imudp")
input(type="imudp" port="514" ruleset="phase0")
ruleset(name="phase0") { action(type="omfile" file="${SYSLOG_OUT}") }
EOF
  rsyslogd -N1 > /dev/null 2>&1 || die "rsyslog config check failed; run: rsyslogd -N1"
  systemctl restart rsyslog

  log "chrony: serve NTP to ${router_ip}"
  printf '# icpanel-phase0\nallow %s\n' "${router_ip}" > "${CHRONY_CONF}"
  systemctl restart chrony

  log "nfcapd: UDP 2055 -> ${FLOW_DIR}"
  # The distro package may ship its own collector on 2055; stop it for the test.
  systemctl disable --now nfdump.service > /dev/null 2>&1 || true
  stop_nfcapd
  mkdir -p "${FLOW_DIR}"
  nfcapd -D -p 2055 -w "${FLOW_DIR}" -t 300 -P "${NFCAPD_PID}"

  sed -e "s/__ROUTER_IP__/${router_ip}/g" -e "s/__SERVER_IP__/${server_ip}/g" \
      -e "s/__SECRET__/${secret}/g" -e "s/__API_PASSWORD__/${api_password}/g" \
      "${KIT_DIR}/router-phase0.rsc.tpl" > "${RSC_OUT}"
  chmod 600 "${RSC_OUT}"

  log "Done. Copy ${RSC_OUT} to the router and follow docs/phase0.md."
  log "Test PPPoE login: user ${TEST_USER}, password Phase0-Test-1"
  if [[ $(ufw status 2> /dev/null | head -n 1) == "Status: active" ]]; then
    warn "ufw is active: allow UDP 1812,1813,514,2055,123 from ${router_ip}"
  fi
}

stop_nfcapd() {
  if [[ -r ${NFCAPD_PID} ]]; then
    kill "$(cat "${NFCAPD_PID}")" 2> /dev/null || true
  fi
}

radclient_send() {  # $1 = coa|disconnect, stdin = attributes
  load_state
  radclient -x "${ROUTER_IP}:3799" "$1" "${SECRET}"
}

cmd_coa() {
  local rate=${1:-}
  [[ ${rate} =~ ^[0-9]+[kKM]/[0-9]+[kKM]$ ]] || die "coa needs a rate like 5M/5M"
  printf 'User-Name = "%s"\nMikrotik-Rate-Limit = "%s"\n' "${TEST_USER}" "${rate}" | radclient_send coa
}

cmd_disconnect() {
  printf 'User-Name = "%s"\n' "${TEST_USER}" | radclient_send disconnect
}

cmd_acct() {
  load_state
  local dir=/var/log/freeradius/radacct/${ROUTER_IP}
  [[ -d ${dir} ]] || die "No accounting received from ${ROUTER_IP} yet (${dir} missing)"
  local newest
  newest=$(find "${dir}" -maxdepth 1 -name 'detail-*' -printf '%T@ %p\n' | sort -n | tail -n 1 | cut -d' ' -f2-)
  [[ -n ${newest} ]] || die "No accounting detail file in ${dir}"
  tail -n 60 "${newest}"
}

cmd_flows() {
  [[ -d ${FLOW_DIR} ]] || die "Run setup first"
  log "One raw record: look for post-NAT / xlate source address and port fields (T3) and the exporter IP (T4)"
  nfdump -R "${FLOW_DIR}" -o raw -c 1
  log "Last 20 flows: start, end, proto, src, src-port, NAT src, NAT src-port, dst, dst-port, exporter"
  nfdump -R "${FLOW_DIR}" -c 20 -o 'fmt:%ts %te %pr %sa %sp %xsa %xsp %da %dp %ra'
}

cmd_syslog() {
  [[ -r ${SYSLOG_OUT} ]] || die "No syslog received yet (${SYSLOG_OUT} missing)"
  tail -n 40 "${SYSLOG_OUT}"
}

cmd_stats() {
  [[ -d ${FLOW_DIR} ]] || die "Run setup first"
  nfdump -R "${FLOW_DIR}" -I
  du -sh "${FLOW_DIR}"
}

cmd_cleanup() {
  log "Removing phase0 changes"
  stop_nfcapd
  remove_block "${FR_DIR}/clients.conf"
  remove_block "${FR_USERS}"
  rm -f "${RSYSLOG_CONF}" "${CHRONY_CONF}" "${RSC_OUT}" "${STATE}"
  systemctl restart freeradius rsyslog chrony
  log "Done. Flow files kept in ${FLOW_DIR} and ${SYSLOG_OUT} for your notes; delete them by hand when finished."
}

main() {
  local cmd=${1:-}
  shift || true
  case ${cmd} in
    -h | --help | "") usage ;;
    setup | acct | coa | disconnect | flows | syslog | stats | cleanup)
      [[ ${EUID} -eq 0 ]] || die "Run as root"
      "cmd_${cmd}" "$@" ;;
    *) usage >&2; exit 64 ;;
  esac
}

main "$@"
