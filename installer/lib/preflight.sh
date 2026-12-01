# shellcheck shell=bash
# Preflight checks (design v2, Installer step 1). Read-only except for refreshing the apt index.

readonly MIN_RAM_MB=3800   # a "4 GB" VM reports ~3.8-3.9 GB in MemTotal
# Override only for the CI install test: hosted runners have less than 40 GB free.
readonly MIN_DISK_GB=${ICPANEL_MIN_DISK_GB:-40}
# UDP ports the panel needs, and the only process allowed to hold each one (a re-run finds our own services).
declare -rA PORT_OWNER=([1812]=freeradius [1813]=freeradius [514]=rsyslogd [2055]=nfcapd)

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
  local gb
  [[ ${MIN_DISK_GB} =~ ^[0-9]+$ ]] || die "ICPANEL_MIN_DISK_GB must be a number"
  gb=$(df -BG --output=avail /var | tail -n 1 | tr -dc '0-9')
  (( gb >= MIN_DISK_GB )) || die "At least ${MIN_DISK_GB} GB free on /var required (found ${gb} GB)"
}

check_apt() {
  timeout 120 apt-get update -qq || die "apt repositories are not reachable; check DNS and Internet access"
}

check_ports() {
  local port line
  for port in "${!PORT_OWNER[@]}"; do
    line=$(ss -Hlunp "sport = :${port}")
    [[ -z ${line} ]] && continue
    [[ ${line} == *"\"${PORT_OWNER[${port}]}\""* ]] && continue
    die "UDP port ${port} is already used by another program: ${line}"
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
