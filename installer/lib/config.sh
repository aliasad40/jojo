# shellcheck shell=bash
# Install answers: defaults with no questions (auto_config), `--interactive` prompts,
# or `--config FILE` (KEY=value lines, parsed, never sourced).

readonly ADMIN_PASSWORD_FILE=/root/icpanel-admin-password.txt

readonly CONFIG_KEYS=(COMPANY_NAME SHORT_CODE CITY_CODE CITY_NAME ADMIN_USER ADMIN_EMAIL ADMIN_PASSWORD
  SERVER_IP PANEL_HOST HTTPS_MODE ROUTER_NAME ROUTER_IP ROUTER_VERSION ADMIN_ALLOW_LIST)

declare -grA CONFIG_RE=(
  [COMPANY_NAME]='^[[:alnum:]][[:print:]]{1,99}$'
  [SHORT_CODE]='^[a-z]{2,6}$'
  [CITY_CODE]='^[A-Z]{2,5}$'
  [CITY_NAME]="^[A-Za-z][A-Za-z .'-]{1,59}$"
  [ADMIN_USER]='^[A-Za-z0-9_.@+-]{3,40}$'
  [ADMIN_EMAIL]='^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'
  [ADMIN_PASSWORD]='^[[:print:]]{10,128}$'
  [PANEL_HOST]='^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$'
  [HTTPS_MODE]='^(self-signed|letsencrypt)$'
  [ROUTER_NAME]='^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$'
  [ROUTER_VERSION]='^[67]$'
)

declare -gA CFG=()

# Canonical form, so prompts and config files accept "fsd" or "Example.COM".
normalize_value() {
  case $1 in
    CITY_CODE) printf '%s' "${2^^}" ;;
    PANEL_HOST) printf '%s' "${2,,}" ;;
    ADMIN_ALLOW_LIST) printf '%s' "$2" | tr -s ', ' '  ' | sed 's/^ //; s/ $//' | tr ' ' ',' ;;
    *) printf '%s' "$2" ;;
  esac
}

check_value() {  # check_value KEY VALUE (already normalized)
  local key=$1 value=$2 entry
  case ${key} in
    SERVER_IP) valid_ipv4 "${value}" ;;
    ROUTER_IP) [[ -z ${value} ]] || valid_ipv4 "${value}" ;;  # empty = add routers later in the panel
    PANEL_HOST) valid_ipv4 "${value}" || [[ ${value} =~ ${CONFIG_RE[PANEL_HOST]} ]] ;;
    ADMIN_ALLOW_LIST)
      [[ -z ${value} ]] && return 0
      local -a entries
      IFS=, read -ra entries <<< "${value}"
      for entry in "${entries[@]}"; do valid_cidr4 "${entry}" || return 1; done
      ;;
    *) [[ ${value} =~ ${CONFIG_RE[${key}]} ]] ;;
  esac
}

# Keys that may be empty: allow-list, admin email, and the router answers when no first router is given.
optional_key() {
  [[ $1 == ADMIN_ALLOW_LIST || $1 == ROUTER_IP || $1 == ADMIN_EMAIL ]] && return 0
  [[ $1 == ROUTER_NAME || $1 == ROUTER_VERSION ]] && [[ -z ${CFG[ROUTER_IP]:-} ]]
}

validate_config() {
  local key
  CFG[ADMIN_ALLOW_LIST]=${CFG[ADMIN_ALLOW_LIST]:-}
  CFG[ADMIN_EMAIL]=${CFG[ADMIN_EMAIL]:-}
  CFG[ROUTER_IP]=${CFG[ROUTER_IP]:-}
  if [[ -z ${CFG[ROUTER_IP]} ]]; then CFG[ROUTER_NAME]=""; CFG[ROUTER_VERSION]=""; fi
  for key in "${CONFIG_KEYS[@]}"; do
    optional_key "${key}" && continue
    [[ -n ${CFG[${key}]:-} ]] || die "Missing ${key}"
  done
  for key in "${CONFIG_KEYS[@]}"; do
    CFG[${key}]=$(normalize_value "${key}" "${CFG[${key}]:-}")
    [[ -z ${CFG[${key}]} ]] && optional_key "${key}" && continue
    check_value "${key}" "${CFG[${key}]}" || die "Invalid ${key}: see installer/install.conf.example"
  done
  [[ ${CFG[ROUTER_IP]} != "${CFG[SERVER_IP]}" ]] || die "ROUTER_IP must differ from SERVER_IP"
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt ]] && valid_ipv4 "${CFG[PANEL_HOST]}"; then
    die "Let's Encrypt needs a domain name in PANEL_HOST, not an IP"
  fi
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt && -z ${CFG[ADMIN_EMAIL]} ]]; then
    die "Let's Encrypt needs ADMIN_EMAIL (certificate expiry notices)"
  fi
}

load_config_file() {
  local file=$1 mode
  parse_kv "${file}" CFG "${CONFIG_KEYS[@]}"
  mode=$(stat -c '%a' "${file}")
  [[ ${mode} =~ [1-7]$ ]] && warn "${file} is readable by other users and holds the admin password"
  validate_config
}

ask() {  # ask KEY PROMPT [DEFAULT]
  local key=$1 prompt=$2 default=${3:-} value
  while true; do
    read -r -p "${prompt}${default:+ [${default}]}: " value || die "No input"
    value=$(normalize_value "${key}" "${value:-${default}}")
    if check_value "${key}" "${value}"; then
      CFG[${key}]=${value}
      return 0
    fi
    warn "Invalid value, try again."
  done
}

ask_password() {
  local first second
  while true; do
    read -r -s -p "Admin password (at least 10 characters): " first || die "No input"
    printf '\n'
    read -r -s -p "Repeat admin password: " second || die "No input"
    printf '\n'
    if [[ ${first} != "${second}" ]]; then warn "Passwords do not match."; continue; fi
    if check_value ADMIN_PASSWORD "${first}"; then CFG[ADMIN_PASSWORD]=${first}; return 0; fi
    warn "Password must be 10 to 128 printable characters."
  done
}

prompt_config() {
  [[ -t 0 ]] || die "No terminal for prompts; use --config FILE"
  local -A prev=()
  # A re-run offers the previous answers (the password is never stored).
  [[ -r ${ANSWERS_FILE} ]] && parse_kv "${ANSWERS_FILE}" prev "${CONFIG_KEYS[@]}"
  ask COMPANY_NAME "Company name" "${prev[COMPANY_NAME]:-}"
  ask SHORT_CODE "Short code (2-6 lowercase letters, used in PPPoE usernames)" "${prev[SHORT_CODE]:-}"
  ask CITY_CODE "Default city code (e.g. FSD)" "${prev[CITY_CODE]:-}"
  ask CITY_NAME "Default city name (e.g. Faisalabad)" "${prev[CITY_NAME]:-}"
  ask ADMIN_USER "Admin username" "${prev[ADMIN_USER]:-admin}"
  ask ADMIN_EMAIL "Admin email" "${prev[ADMIN_EMAIL]:-}"
  ask_password
  ask SERVER_IP "Server LAN IP (static; routers send to it)" "${prev[SERVER_IP]:-}"
  ask PANEL_HOST "Panel address (IP or domain)" "${prev[PANEL_HOST]:-${CFG[SERVER_IP]}}"
  ask HTTPS_MODE "HTTPS mode (self-signed or letsencrypt)" "${prev[HTTPS_MODE]:-self-signed}"
  ask ROUTER_IP "First router LAN IP (empty = add routers later in Settings > Routers)" "${prev[ROUTER_IP]:-}"
  if [[ -n ${CFG[ROUTER_IP]} ]]; then
    ask ROUTER_NAME "First router name" "${prev[ROUTER_NAME]:-NAS-1}"
    ask ROUTER_VERSION "First router RouterOS version (6 or 7)" "${prev[ROUTER_VERSION]:-7}"
  fi
  ask ADMIN_ALLOW_LIST "Admin allow-list for SSH/HTTPS, IPs or CIDRs, comma-separated (empty = open)" \
    "${prev[ADMIN_ALLOW_LIST]:-}"
  validate_config
}

# Default mode: no questions. Everything here is changed later in the web panel (Settings).
# A re-run keeps the previous answers.
auto_config() {
  local -A prev=()
  [[ -r ${ANSWERS_FILE} ]] && parse_kv "${ANSWERS_FILE}" prev "${CONFIG_KEYS[@]}"
  local ip=${prev[SERVER_IP]:-}
  if [[ -z ${ip} ]]; then
    ip=$(ip -4 route get 1.1.1.1 2> /dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')
    [[ -n ${ip} ]] || die "Cannot detect this server's IPv4 address; use --config FILE"
  fi
  CFG=(
    [COMPANY_NAME]=${prev[COMPANY_NAME]:-My ISP}
    [SHORT_CODE]=${prev[SHORT_CODE]:-isp}
    [CITY_CODE]=${prev[CITY_CODE]:-HQ}
    [CITY_NAME]=${prev[CITY_NAME]:-Head Office}
    [ADMIN_USER]=${prev[ADMIN_USER]:-admin}
    [ADMIN_EMAIL]=${prev[ADMIN_EMAIL]:-}
    [SERVER_IP]=${ip}
    [PANEL_HOST]=${prev[PANEL_HOST]:-${ip}}
    [HTTPS_MODE]=${prev[HTTPS_MODE]:-self-signed}
    [ROUTER_IP]=${prev[ROUTER_IP]:-}
    [ROUTER_NAME]=${prev[ROUTER_NAME]:-}
    [ROUTER_VERSION]=${prev[ROUTER_VERSION]:-}
    [ADMIN_ALLOW_LIST]=${prev[ADMIN_ALLOW_LIST]:-}
  )
  CFG[ADMIN_PASSWORD]=$(admin_password)
  validate_config
  log "Server IP ${CFG[SERVER_IP]}, panel https://${CFG[PANEL_HOST]}/ (change company, city, logo and routers in Settings)"
}

# Random admin password, made once and kept in a root-only file so a re-run uses the same one.
# seed_initial only uses it when it creates the admin; an existing admin's password is never changed.
admin_password() {
  if [[ ! -s ${ADMIN_PASSWORD_FILE} ]]; then
    (umask 077 && openssl rand -base64 24 | tr -d '/+=\n' | cut -c 1-20 > "${ADMIN_PASSWORD_FILE}")
  fi
  cat "${ADMIN_PASSWORD_FILE}"
}

load_answers() {  # update mode: previous answers, no password
  parse_kv "${ANSWERS_FILE}" CFG "${CONFIG_KEYS[@]}"
  CFG[ADMIN_PASSWORD]=unused-in-update
  validate_config
}

save_answers() {
  local key tmp
  tmp=$(mktemp "${ANSWERS_FILE}.XXXXXX")
  {
    printf '# Install answers for re-runs and update.sh. Managed by install.sh. No passwords here.\n'
    for key in "${CONFIG_KEYS[@]}"; do
      [[ ${key} == ADMIN_PASSWORD ]] || printf '%s=%s\n' "${key}" "${CFG[${key}]}"
    done
  } > "${tmp}"
  chmod 600 "${tmp}"
  mv -f "${tmp}" "${ANSWERS_FILE}"
}

# Lockout guard: warn when this SSH session's address is outside the allow-list. Reads the list from Settings
# (what icpanel-nas-sync just applied), not the install answer, which a panel edit may have replaced since.
check_allow_list_lockout() {
  local client raw entry
  local -a nets=()
  client=$(who -m 2> /dev/null | sed -n 's/.*(\([0-9.]*\)).*/\1/p')
  valid_ipv4 "${client:-x}" || return 0
  raw=$(db_query "SELECT admin_allow_list FROM core_sitesettings ORDER BY id LIMIT 1" 2> /dev/null || true)
  while IFS= read -r entry; do
    entry=${entry//[[:space:]]/}
    if valid_cidr4 "${entry}"; then nets+=("${entry}"); fi  # same filter as icpanel-nas-sync
  done <<< "${raw//,/$'\n'}"
  (( ${#nets[@]} )) || return 0
  if python3 -I -c 'import ipaddress, sys
ip = ipaddress.ip_address(sys.argv[1])
sys.exit(0 if any(ip in ipaddress.ip_network(n, strict=False) for n in sys.argv[2:]) else 1)' "${client}" "${nets[@]}"; then
    return 0
  fi
  warn "Your SSH address ${client} is NOT in the admin allow-list; new SSH logins from it will be blocked."
  if [[ -t 0 ]]; then
    local answer
    read -r -p "Continue anyway? Type yes: " answer
    [[ ${answer} == yes ]] || die "Aborted; fix the allow-list in Settings (or psql core_sitesettings.admin_allow_list)"
  fi
}
