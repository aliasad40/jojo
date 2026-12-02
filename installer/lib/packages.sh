# shellcheck shell=bash
# Step 2: timezone and distro packages.

readonly PACKAGES=(
  postgresql freeradius freeradius-postgresql freeradius-utils chrony nginx age
  python3-venv ufw zstd rsync openssl curl iputils-ping openssh-client gnupg
  # WeasyPrint runtime libraries
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0
)

step_packages() {
  log "Step 2/14: timezone Asia/Karachi and packages"
  timedatectl set-timezone Asia/Karachi
  local pkgs=("${PACKAGES[@]}")
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt ]]; then pkgs+=(certbot); fi
  # confold: keep our edited conffiles (e.g. FreeRADIUS clients.conf) on package upgrades, never prompt.
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "${pkgs[@]}"
}
