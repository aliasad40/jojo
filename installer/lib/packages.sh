# shellcheck shell=bash
# Step 2: timezone and distro packages.

readonly PACKAGES=(
  postgresql freeradius freeradius-postgresql freeradius-utils nfdump rsyslog chrony nginx age
  python3-venv ufw zstd rsync openssl curl iputils-ping openssh-client gnupg
  # WeasyPrint runtime libraries
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0
)

step_packages() {
  log "Step 2/15: timezone Asia/Karachi and packages"
  timedatectl set-timezone Asia/Karachi
  local pkgs=("${PACKAGES[@]}")
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt ]]; then pkgs+=(certbot); fi
  # confold: keep our edited conffiles (e.g. FreeRADIUS clients.conf) on package upgrades, never prompt.
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "${pkgs[@]}"
  # The distro nfdump package can start its own collector on UDP 2055; ours is icpanel-nfcapd.
  if systemctl cat nfdump.service > /dev/null 2>&1; then
    systemctl disable --now nfdump.service
  fi
}
