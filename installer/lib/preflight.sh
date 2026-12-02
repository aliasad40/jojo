# shellcheck shell=bash
# Preflight checks (design v2, Installer step 1). Read-only except for refreshing the apt index.

readonly MIN_RAM_MB=3800   # a "4 GB" VM reports ~3.8-3.9 GB in MemTotal
# Override only for the CI install test: hosted runners have less than 40 GB free.
readonly MIN_DISK_GB=${ICPANEL_MIN_DISK_GB:-40}
# An update only needs room for the new code, venv and the pre-update backup.
readonly MIN_DISK_GB_UPDATE=5
# Ports the panel needs, and the processes allowed to hold each one (a re-run finds our own services).
# 514 is the Alog receiver (venv "python"); rsyslogd may still hold UDP 514 when updating a pre-Alog install.
declare -rA PORT_OWNER=([udp/1812]=freeradius [udp/1813]=freeradius [udp/514]="python rsyslogd"
  [tcp/514]=python [udp/5140]=rsyslogd [udp/2055]=nfcapd)

check_root() {
  [[ ${EUID} -eq 0 ]] || die "Run as root: sudo ./install.sh"
}

check_os() {
  [[ -r /etc/os-release ]] || die "Cannot read /etc/os-release"
  local id ver
  # shellcheck source=/dev/null
  id=$(. /etc/os-release && printf '%s' "${ID:-}")
  # shellcheck source=/dev/null
  ver=$(. /etc/os-release && printf '%s' "${VERSION_ID:-}")
  [[ ${id} == ubuntu && ${ver} == 26.04 ]] || die "Ubuntu 26.04 LTS required (found: ${id:-unknown} ${ver:-unknown})"
  [[ -d /run/systemd/system ]] || die "systemd is not running (containers are not supported)"
}

check_ram() {
  local mb
  mb=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)
  (( mb >= MIN_RAM_MB )) || die "At least 4 GB RAM required (found ${mb} MB)"
}

check_disk() {
  local gb min=${MIN_DISK_GB}
  [[ ${min} =~ ^[0-9]+$ ]] || die "ICPANEL_MIN_DISK_GB must be a number"
  if [[ ${INSTALL_MODE:-install} == update ]] && (( min > MIN_DISK_GB_UPDATE )); then min=${MIN_DISK_GB_UPDATE}; fi
  gb=$(df -BG --output=avail /var | tail -n 1 | tr -dc '0-9')
  (( gb >= min )) || die "At least ${min} GB free on /var required (found ${gb} GB)"
}

check_apt() {
  timeout 120 apt-get update -qq || die "apt repositories are not reachable; check DNS and Internet access"
}

check_ports() {
  local key proto port line owner ok
  for key in "${!PORT_OWNER[@]}"; do
    proto=${key%/*}
    port=${key#*/}
    line=$(ss -Hl"${proto:0:1}"np "sport = :${port}")  # -Hlunp or -Hltnp
    [[ -z ${line} ]] && continue
    ok=0
    # Prefix match: the receiver may show as python, python3 or python3.14.
    for owner in ${PORT_OWNER[${key}]}; do [[ ${line} == *"((\"${owner}"* ]] && ok=1; done
    (( ok )) || die "${proto^^} port ${port} is already used by another program: ${line}"
  done
}

preflight() {
  log "Step 1/15: preflight checks"
  check_root
  check_os
  check_ram
  check_disk
  check_ports
  check_apt
}
