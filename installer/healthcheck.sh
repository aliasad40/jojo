#!/usr/bin/env bash
# Health check: services (panel and Alog), ports, HTTPS, ClickHouse, RADIUS self-test, routers, disk, clock,
# accounting, backups and off-site sync. Prints PASS/WARN/FAIL lines; exits 1 when anything FAILs.
set -Eeuo pipefail

LIB_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/lib" && pwd)
# shellcheck source=installer/lib/common.sh
. "${LIB_DIR}/common.sh"

FAILS=0
pass() { printf 'PASS  %s\n' "$*"; }
note() { printf 'WARN  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; FAILS=$((FAILS + 1)); }

minutes_since() { printf '%s' $(( ($(date +%s) - $1) / 60 )); }  # $1 = epoch seconds

check_services() {
  local unit
  local -a units=(postgresql freeradius nginx rsyslog chrony icpanel-web icpanel-nms redis-server clickhouse-server
    network-log-server-receiver network-log-server-worker)
  for unit in "${units[@]}"; do
    if systemctl is-active --quiet "${unit}"; then pass "service ${unit}"; else fail "service ${unit} is not running"; fi
  done
  for unit in expiry billing jobs integrity verify retention backup offsite health; do
    if systemctl is-active --quiet "icpanel-${unit}.timer"; then
      pass "timer icpanel-${unit}"
    else
      fail "timer icpanel-${unit} is not active"
    fi
  done
  if systemctl is-active --quiet network-log-server-maintenance.timer; then
    pass "timer network-log-server-maintenance"
  else
    fail "timer network-log-server-maintenance is not active"
  fi
  if db_query "SELECT 1" > /dev/null 2>&1; then pass "database answers"; else fail "database does not answer"; fi
}

# The panel's view of the Alog NAT logs: ClickHouse as the read-only user, rows from the last hour.
check_clickhouse() {
  local user password table rows
  user=$(env_get ICPANEL_CH_USER)
  password=$(env_get ICPANEL_CH_PASSWORD)
  table="$(env_get ICPANEL_CH_DATABASE).$(env_get ICPANEL_CH_TABLE)"
  if [[ -z ${user} || -z ${password} ]]; then
    fail "ICPANEL_CH_USER / ICPANEL_CH_PASSWORD missing in ${ENV_FILE}"
    return 0
  fi
  if [[ $(ch_query "${user}" "${password}" 'SELECT 1' 2> /dev/null) == 1 ]]; then
    pass "ClickHouse answers as ${user}"
  else
    fail "ClickHouse does not answer as ${user}"
    return 0
  fi
  rows=$(ch_query "${user}" "${password}" \
    "SELECT count() FROM ${table} WHERE timestamp > now() - INTERVAL 1 HOUR" 2> /dev/null || printf 'unknown')
  printf 'INFO  NAT log rows inserted in the last hour: %s\n' "${rows}"
}

check_ports() {
  local port
  local -a udp=(1812 1813 514)
  # chrony serves NTP (123) only once a router is active (icpanel-nas-sync).
  if grep -q '^allow ' /etc/chrony/conf.d/icpanel.conf 2> /dev/null; then udp+=(123); fi
  for port in "${udp[@]}"; do
    if [[ -n $(ss -Hlun "sport = :${port}") ]]; then pass "UDP ${port} listening"; else fail "UDP ${port} not listening"; fi
  done
  for port in 80 443 514; do
    if [[ -n $(ss -Hltn "sport = :${port}") ]]; then pass "TCP ${port} listening"; else fail "TCP ${port} not listening"; fi
  done
}

check_https() {
  local host code
  host=$(env_get ICPANEL_ALLOWED_HOSTS)
  host=${host%%,*}
  code=$(curl -ks -o /dev/null -w '%{http_code}' --max-time 15 --resolve "${host}:443:127.0.0.1" \
    "https://${host}/login/" || true)
  if [[ ${code} == 200 ]]; then pass "HTTPS login page (${host})"; else fail "HTTPS login page returned '${code}'"; fi
}

check_radius() {
  if radius_selftest; then pass "RADIUS self-test login"; else fail "RADIUS self-test login failed"; fi
}

check_routers() {
  local rows ip name
  rows=$(db_query "SELECT host(ip), name FROM radius_nas WHERE is_active ORDER BY id" -F $'\t' 2> /dev/null || true)
  while IFS=$'\t' read -r ip name; do
    valid_ipv4 "${ip:-x}" || continue
    if ping -c 2 -W 2 "${ip}" > /dev/null 2>&1; then
      pass "router ${name} (${ip}) answers ping"
    else
      note "router ${name} (${ip}) does not answer ping"
    fi
  done <<< "${rows}"
}

check_disk() {
  local used
  used=$(df --output=pcent /var | tail -n 1 | tr -dc '0-9')
  if (( used >= 90 )); then
    fail "disk /var ${used}% used"
  elif (( used >= 80 )); then
    note "disk /var ${used}% used"
  else
    pass "disk /var ${used}% used"
  fi
}

check_clock() {
  local tracking ref offset="" dir=""
  tracking=$(chronyc -n tracking 2> /dev/null || true)
  ref=$(sed -n 's/^Reference ID *: //p' <<< "${tracking}")
  read -r offset dir < <(sed -n 's/^System time *: \([0-9.]*\) seconds \(fast\|slow\) .*/\1 \2/p' \
    <<< "${tracking}") || true
  # Only WARN (note), never FAIL: a FAIL makes selfupdate.sh roll the update back.
  if [[ ! ${tracking} =~ Leap\ status\ *:\ Normal ]]; then
    note "server clock not synchronised upstream (see: chronyc tracking)"
  elif [[ ${ref^^} == *7F7F0101* || ${ref^^} == *LOCAL* ]]; then
    note "server clock follows its own local clock, not an NTP server (see: chronyc sources)"
  elif [[ -z ${offset} ]]; then
    note "server clock offset unknown (see: chronyc tracking)"
  elif awk -v o="${offset}" 'BEGIN { exit !(o > 5) }'; then
    note "server clock ${offset} s ${dir} of NTP time (over 5 s, see: chronyc tracking)"
  else
    pass "server clock synchronised (${offset} s ${dir} of NTP time)"
  fi
}

check_accounting() {
  local last
  last=$(db_query "SELECT COALESCE(to_char(max(acctupdatetime), 'YYYY-MM-DD HH24:MI:SS TZ'), 'never') FROM radacct" \
    2> /dev/null || printf 'unknown')
  printf 'INFO  last RADIUS accounting update: %s\n' "${last}"
}

check_backups() {
  local newest mins target
  newest=$(find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'icpanel-*.tar.age' -printf '%T@\n' 2> /dev/null \
    | sort -n | tail -n 1 || true)
  if [[ -z ${newest} ]]; then
    note "no backup yet (the first one runs at 02:00)"
  else
    mins=$(minutes_since "${newest%.*}")
    if (( mins <= 26 * 60 )); then pass "last backup $(( mins / 60 )) h ago"; else note "last backup $(( mins / 60 )) h ago (stale)"; fi
  fi

  target=$(db_query "SELECT offsite_target FROM core_sitesettings ORDER BY id LIMIT 1" 2> /dev/null || true)
  if [[ -z ${target//[[:space:]]/} ]]; then
    note "off-site sync not configured (Settings > Off-site sync)"
  elif [[ ! -e ${OFFSITE_STAMP} ]]; then
    note "off-site sync has not succeeded yet"
  else
    mins=$(minutes_since "$(stat -c %Y "${OFFSITE_STAMP}")")
    if (( mins <= 26 * 60 )); then pass "last off-site sync $(( mins / 60 )) h ago"; else note "last off-site sync $(( mins / 60 )) h ago (stale)"; fi
  fi
  if [[ -e ${BACKUP_PRIVATE_KEY} ]]; then note "backup private key still on this server: ${BACKUP_PRIVATE_KEY}"; fi
}

main() {
  [[ ${EUID} -eq 0 ]] || die "Run as root"
  check_services
  check_ports
  check_clickhouse
  check_https
  check_radius
  check_routers
  check_disk
  check_clock
  check_accounting
  check_backups
  if (( FAILS )); then
    printf '%d check(s) failed\n' "${FAILS}"
    exit 1
  fi
  printf 'All required checks passed\n'
}

main "$@"
