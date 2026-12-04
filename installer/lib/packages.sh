# shellcheck shell=bash
# Step 2: timezone and distro packages.

readonly PACKAGES=(
  postgresql freeradius freeradius-postgresql freeradius-utils chrony nginx age
  python3-venv ufw zstd rsync openssl curl iputils-ping openssh-client gnupg
  # WeasyPrint runtime libraries
  libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0
)

step_packages() {
  local pkgs=("${PACKAGES[@]}") pkg missing=()
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt ]]; then pkgs+=(certbot); fi
  if [[ ${INSTALL_MODE} == update ]]; then
    # The timezone belongs to Settings (set-timezone helper) after the install, and an update must not
    # upgrade PostgreSQL/FreeRADIUS under the running panel: only packages a new release adds are installed.
    log "Step 2/14: missing packages (timezone and installed packages left unchanged)"
    for pkg in "${pkgs[@]}"; do
      # shellcheck disable=SC2016  # dpkg-query format, not a shell expansion
      [[ $(dpkg-query -W -f='${db:Status-Status}' "${pkg}" 2> /dev/null || true) == installed ]] || missing+=("${pkg}")
    done
    (( ${#missing[@]} )) || return 0
    pkgs=("${missing[@]}")
  else
    log "Step 2/14: timezone Asia/Karachi and packages"
    timedatectl set-timezone Asia/Karachi
  fi
  # confold: keep our edited conffiles (e.g. FreeRADIUS clients.conf) on package upgrades, never prompt.
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "${pkgs[@]}"
}
