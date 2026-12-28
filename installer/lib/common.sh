# shellcheck shell=bash
# shellcheck disable=SC2034  # constants and RENDER_CHANGED are used by the files that source this one
# Shared helpers for install.sh and the ops scripts. Sourced, never executed.

# Single source of truth: the VERSION file at the release/install root (../../ from here).
ICPANEL_VERSION=$(tr -d '[:space:]' < "$(dirname -- "${BASH_SOURCE[0]}")/../../VERSION" 2> /dev/null) || true
: "${ICPANEL_VERSION:=0.0.0-unknown}"
readonly ICPANEL_VERSION

# Runtime layout (docs/dev-contract.md).
readonly ICPANEL_HOME=/opt/icpanel
readonly ICPANEL_ETC=/etc/icpanel
readonly ENV_FILE=/etc/icpanel/icpanel.env
readonly ANSWERS_FILE=/etc/icpanel/install.answers
readonly MANAGE=/opt/icpanel/bin/icpanel-manage
readonly NAS_SYNC=/usr/local/sbin/icpanel-nas-sync
readonly DATA_DIR=/var/lib/icpanel
readonly ARCHIVE_DIR=/var/lib/icpanel/archive
readonly INTEGRITY_DIR=/var/lib/icpanel/integrity
readonly MEDIA_DIR=/var/lib/icpanel/media
readonly STATIC_DIR=/opt/icpanel/static
readonly BACKUP_DIR=/var/backups/icpanel
readonly OFFSITE_STAMP=/var/lib/icpanel/offsite.stamp
readonly OFFSITE_KEY=/etc/icpanel/offsite_ed25519
readonly BACKUP_PUB=/etc/icpanel/backup.pub
readonly BACKUP_PRIVATE_KEY=/root/icpanel-backup-key.txt
readonly DB_NAME=icpanel
readonly DB_USER=icpanel

# Alog log server (vendor/alog, installed by installer/lib/alog.sh): firewall NAT logs into ClickHouse.
readonly ALOG_HOME=/opt/network-log-server
readonly ALOG_ETC=/etc/network-log-server
readonly ALOG_ENV=/etc/network-log-server/.env
readonly ALOG_DATA=/var/lib/network-log-server
readonly ALOG_LOG_DIR=/var/log/network-log-server
readonly ALOG_BACKUP_DIR=/var/backups/network-log-server
readonly ALOG_UNITS=(network-log-server-receiver.service network-log-server-worker.service
  network-log-server-maintenance.timer)
readonly NLS_ADMIN=/usr/local/sbin/nls-admin
readonly SERVICE_CONTROL=/usr/local/sbin/icpanel-service-control

log()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# Report the failing command and line instead of exiting silently under set -e.
trap 'die "command failed at ${BASH_SOURCE[0]}:${LINENO}: ${BASH_COMMAND}"' ERR

# apt-get that waits while another apt run (apt-daily, unattended-upgrades) holds apt's locks, instead of
# failing the install or update. DPkg::Lock::Timeout covers only the dpkg frontend lock; the lists and archives
# locks have no wait option, so a lock error is retried: 10 tries, 30 s apart. APT_TIMEOUT (seconds, default
# 0 = none) bounds each try. Usage: [DEBIAN_FRONTEND=...] [APT_TIMEOUT=120] apt_get <apt-get arguments>
apt_get() {
  local - out try rc
  set -o pipefail  # apt-get's status, not tee's (local -: the option ends with the function)
  out=$(mktemp)
  for try in 1 2 3 4 5 6 7 8 9 10; do
    rc=0
    # LC_MESSAGES only (English errors for the grep): LC_ALL would also reach the packages' maintainer scripts,
    # e.g. the locale of the PostgreSQL cluster a fresh install creates.
    LC_MESSAGES=C timeout "${APT_TIMEOUT:-0}" apt-get -o DPkg::Lock::Timeout=60 "$@" 2>&1 | tee "${out}" || rc=$?
    (( rc == 0 )) && { rm -f "${out}"; return 0; }
    grep -q -E 'Could not get lock|Unable to lock' "${out}" || break
    log "apt is busy (another apt run holds its lock); retry ${try}/10 in 30 s"
    sleep 30
  done
  rm -f "${out}"
  return "${rc}"
}

# IPv4 without leading zeros (avoids octal ambiguity in other tools).
valid_ipv4() {
  [[ $1 =~ ^(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,2})$ ]] || return 1
  local octet
  for octet in "${BASH_REMATCH[@]:1}"; do (( octet <= 255 )) || return 1; done
}

valid_cidr4() {  # an IPv4 address or IPv4/prefix
  [[ $1 == */* ]] || { valid_ipv4 "$1"; return; }
  [[ ${1#*/} =~ ^([0-9]|[12][0-9]|3[0-2])$ ]] && valid_ipv4 "${1%/*}"
}

rand_hex() { openssl rand -hex "$1"; }

# Read KEY=value lines into an associative array. Never `source`d, so a config file cannot run code.
# Usage: parse_kv FILE ARRAY_NAME ALLOWED_KEY...
parse_kv() {
  local file=$1
  local -n _kv=$2
  shift 2
  local -A allowed=()
  local key value line n=0
  for key in "$@"; do allowed[${key}]=1; done
  [[ -r ${file} ]] || die "Cannot read ${file}"
  while IFS= read -r line || [[ -n ${line} ]]; do
    n=$((n + 1))
    line=${line%$'\r'}
    [[ ${line} =~ ^[[:space:]]*(#|$) ]] && continue
    [[ ${line} =~ ^([A-Z_]+)=(.*)$ ]] || die "${file}:${n}: expected KEY=value"
    key=${BASH_REMATCH[1]}
    value=${BASH_REMATCH[2]}
    [[ -n ${allowed[${key}]:-} ]] || die "${file}:${n}: unknown key ${key}"
    [[ -z ${_kv[${key}]+set} ]] || die "${file}:${n}: duplicate key ${key}"
    if [[ ${value} =~ ^\"(.*)\"$ || ${value} =~ ^\'(.*)\'$ ]]; then value=${BASH_REMATCH[1]}; fi
    _kv["${key}"]=${value}
  done < "${file}"
}

# Value of KEY in a KEY=value file (default: the env file); empty when absent.
env_get() {
  local file=${2:-${ENV_FILE}}
  [[ -r ${file} ]] || return 0
  sed -n "s/^$1=//p" "${file}" | tail -n 1
}

# Add or replace KEY=value in the env file (640 root:icpanel). Values must be plain (no quotes,
# spaces or newlines) so systemd EnvironmentFile= and the icpanel-manage parser read them the same way.
env_set() {
  local key=$1 value=$2 tmp
  case ${value} in *[[:space:]\"\'\\]*) die "Unsafe value for ${key} in ${ENV_FILE}" ;; esac
  tmp=$(mktemp "${ENV_FILE}.XXXXXX")
  grep -v "^${key}=" "${ENV_FILE}" > "${tmp}" || true
  printf '%s=%s\n' "${key}" "${value}" >> "${tmp}"
  chmod 640 "${tmp}"
  chown root:icpanel "${tmp}"
  mv -f "${tmp}" "${ENV_FILE}"
}

# Set KEY from COMMAND's output only when KEY is missing: secrets are never regenerated.
env_keep() {
  local key=$1 value
  shift
  [[ -n $(env_get "${key}") ]] && return 0
  value=$("$@")
  env_set "${key}" "${value}"
}

# Fill @KEY@ placeholders and install DEST atomically. RENDER_CHANGED=1 when DEST content changed.
# Usage: render TEMPLATE DEST MODE OWNER:GROUP [@KEY@=value ...]
RENDER_CHANGED=0
render() {
  local src=$1 dest=$2 mode=$3 owner=$4 kv key val tmp
  shift 4
  local args=(-e '')
  for kv in "$@"; do
    key=${kv%%=*}
    val=${kv#*=}
    [[ ${val} != *$'\n'* ]] || die "Template value for ${key} contains a newline"
    val=$(printf '%s' "${val}" | sed -e 's/[\\&|]/\\&/g')
    args+=(-e "s|${key}|${val}|g")
  done
  tmp=$(mktemp "${dest}.XXXXXX")
  sed "${args[@]}" "${src}" > "${tmp}"
  if grep -qE '@[A-Z_]+@' "${tmp}"; then
    rm -f "${tmp}"
    die "Unfilled placeholder while rendering ${dest}"
  fi
  RENDER_CHANGED=0
  if cmp -s "${tmp}" "${dest}"; then
    rm -f "${tmp}"
  else
    mv -f "${tmp}" "${dest}"
    RENDER_CHANGED=1
  fi
  chmod "${mode}" "${dest}"
  chown "${owner}" "${dest}"
}

# One ClickHouse query over HTTP on loopback. The password goes through stdin (curl -K -), never argv.
# Usage: ch_query USER PASSWORD SQL   (USER is a plain name, PASSWORD hex)
ch_query() {
  printf 'header = "X-ClickHouse-User: %s"\nheader = "X-ClickHouse-Key: %s"\n' "$1" "$2" \
    | curl -fsS --max-time 30 -K - --data-binary "$3" http://127.0.0.1:8123/
}

# psql as the postgres superuser (peer auth, no password). cd / avoids "could not change directory".
psql_admin() { (cd / && runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 "$@"); }

# One query against the panel database; unaligned output. Usage: db_query SQL [psql options]
db_query() {
  local sql=$1
  shift
  psql_admin -At -d "${DB_NAME}" "$@" -c "${sql}"
}

# Django management command as the icpanel user (the environment, e.g. ICPANEL_ADMIN_PASSWORD, is kept).
as_icpanel() { (cd / && runuser -u icpanel -- "${MANAGE}" "$@"); }

# Log in as the self-test user from localhost. Secret via a 0600 file, password via stdin: never argv.
radius_selftest() {
  local secret password secret_file rc=0
  secret=$(env_get ICPANEL_LOCAL_RADIUS_SECRET)
  password=$(env_get ICPANEL_SELFTEST_PASSWORD)
  [[ -n ${secret} && -n ${password} ]] || return 1
  secret_file=$(mktemp)
  printf '%s\n' "${secret}" > "${secret_file}"
  printf 'User-Name = "icpanel-selftest"\nUser-Password = "%s"\nNAS-IP-Address = 127.0.0.1\n' "${password}" \
    | radclient -r 2 -t 3 -S "${secret_file}" 127.0.0.1:1812 auth > /dev/null 2>&1 || rc=$?
  rm -f "${secret_file}"
  return "${rc}"
}
