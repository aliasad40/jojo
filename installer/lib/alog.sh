# shellcheck shell=bash
# Step 4b: Alog log server (vendor/alog) for the Annex-A NAT logs. ClickHouse + Redis, then Alog's
# receiver (UDP+TCP 514), worker and maintenance timer. Alog's web API, UI and nginx site are NOT installed:
# the panel reads ClickHouse network_logs.nat_logs as the read-only user icpanel_ro (ICPANEL_CH_* in the
# env file). Idempotent; secrets in /etc/network-log-server/.env are created once, never regenerated.

readonly CH_KEYRING=/usr/share/keyrings/clickhouse-keyring.gpg
readonly CH_KEY_URL=https://packages.clickhouse.com/rpm/lts/repodata/repomd.xml.key
# ClickHouse package signing key (packages.clickhouse.com); a different key aborts the install.
readonly CH_KEY_FPR=3A9EA1193A97B548BE1457D48919F6BD2B48D754
readonly CH_LIST=/etc/apt/sources.list.d/clickhouse.list
readonly CH_SERIES=26.3  # newest LTS that runs without AVX2 (tested on Xeon E5 v2, Dec 2026)
readonly CH_DEFAULT_PW_FILE=/etc/network-log-server/clickhouse-default.password
readonly CH_DATABASE=network_logs
readonly CH_TABLE=nat_logs
readonly ALOG_HOT_DAYS=30
readonly ALOG_RETENTION_MONTHS=14   # >= 400 days (Annex-A)

ALOG_CHANGED=0
CH_NETLOG_PW=""

step_alog() {
  log "Step 4b/15: Alog log server (ClickHouse, Redis, receiver on UDP/TCP 514)"
  alog_packages
  alog_user_dirs
  alog_secrets
  alog_redis
  alog_clickhouse
  alog_code
  alog_config
  alog_init_db
  alog_units
}

alog_packages() {
  if [[ ! -s ${CH_KEYRING} ]]; then
    local tmp fprs
    tmp=$(mktemp -d)
    curl -fsSL --max-time 60 -o "${tmp}/key.asc" "${CH_KEY_URL}" || { rm -rf "${tmp}"; die "Cannot download ${CH_KEY_URL}"; }
    gpg --batch --quiet --dearmor -o "${tmp}/key.gpg" "${tmp}/key.asc"
    fprs=$(gpg --batch --show-keys --with-colons "${tmp}/key.gpg" | awk -F: '$1 == "fpr" {print $10}')
    if ! grep -qx "${CH_KEY_FPR}" <<< "${fprs}"; then
      rm -rf "${tmp}"
      die "ClickHouse signing key fingerprint mismatch (got: ${fprs//$'\n'/ }; expected ${CH_KEY_FPR})"
    fi
    install -m 0644 -o root -g root "${tmp}/key.gpg" "${CH_KEYRING}"
    rm -rf "${tmp}"
  fi
  local line="deb [signed-by=${CH_KEYRING}] https://packages.clickhouse.com/deb stable main"
  if [[ ! -f ${CH_LIST} || $(cat "${CH_LIST}") != "${line}" ]]; then
    printf '%s\n' "${line}" > "${CH_LIST}"
    APT_TIMEOUT=120 apt_get update -qq || die "apt update failed after adding the ClickHouse repository"
  fi
  # Pin the 26.3 LTS series. Newer builds (26.8+) need AVX2/BMI2 and die with "Illegal instruction" on older
  # Xeons (seen on an E5-4657L v2, x86-64-v2); 26.3 runs there and still gets patch releases.
  # Priority above 1000 also moves a too-new version back down on a re-run.
  printf '%s\n' "# Managed by icpanel install.sh" "Package: clickhouse-*" "Pin: version ${CH_SERIES}.*" \
    "Pin-Priority: 1001" > /etc/apt/preferences.d/icpanel-clickhouse
  # No debconf prompt; the default user is then locked with a random password (clickhouse-users.xml).
  printf 'clickhouse-server clickhouse-server/default-password password\n' | debconf-set-selections
  DEBIAN_FRONTEND=noninteractive apt_get install -y -q --allow-downgrades \
    -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
    clickhouse-server clickhouse-client clickhouse-common-static redis-server
  clickhouse local --query "SELECT 1" > /dev/null 2>&1 \
    || die "ClickHouse does not run on this CPU (needs at least SSE4.2/AVX); see: clickhouse local --query 'SELECT 1'"
}

alog_user_dirs() {
  if ! id -u netlog > /dev/null 2>&1; then
    useradd --system --home-dir "${ALOG_DATA}" --no-create-home --shell /usr/sbin/nologin netlog
  fi
  install -d -m 0755 -o root -g root "${ALOG_HOME}"
  install -d -m 0750 -o root -g netlog "${ALOG_ETC}"
  # The maintenance unit's ReadWritePaths must exist, or systemd refuses to start it.
  install -d -m 0750 -o netlog -g netlog "${ALOG_DATA}" "${ALOG_LOG_DIR}" "${ALOG_BACKUP_DIR}" \
    "${ALOG_BACKUP_DIR}/archive"
  [[ -f ${ALOG_ENV} ]] || install -m 0640 -o root -g netlog /dev/null "${ALOG_ENV}"
  chmod 0640 "${ALOG_ENV}"
  chown root:netlog "${ALOG_ENV}"
  # The receiver asks for a 16 MB socket buffer (so_rcvbuf); the kernel clamps it to rmem_max.
  printf '# Managed by icpanel install.sh: Alog receiver UDP buffer.\nnet.core.rmem_max = 16777216\n' \
    > /etc/sysctl.d/60-icpanel-alog.conf
  sysctl -q -p /etc/sysctl.d/60-icpanel-alog.conf
}

# Print KEY from FILE, creating it once with a random hex value. Usage: alog_secret FILE KEY
alog_secret() {
  local value
  value=$(env_get "$2" "$1")
  if [[ -z ${value} ]]; then
    value=$(rand_hex 24)
    printf '%s=%s\n' "$2" "${value}" >> "$1"
  fi
  printf '%s' "${value}"
}

alog_secrets() {
  CH_NETLOG_PW=$(alog_secret "${ALOG_ENV}" NLS_CLICKHOUSE_PASSWORD)
  # Alog's config refuses to load without NLS_SECRET_KEY (>= 32 chars) even though its API is not run.
  alog_secret "${ALOG_ENV}" NLS_SECRET_KEY > /dev/null
  local ro_pw
  ro_pw=$(alog_secret "${ALOG_ENV}" NLS_CLICKHOUSE_RO_PASSWORD)
  # Redis requirepass; Alog (receiver, worker, maintenance, nls-admin) reads it from this .env file.
  alog_secret "${ALOG_ENV}" NLS_REDIS_PASSWORD > /dev/null
  [[ -f ${CH_DEFAULT_PW_FILE} ]] || install -m 0600 -o root -g root /dev/null "${CH_DEFAULT_PW_FILE}"
  alog_secret "${CH_DEFAULT_PW_FILE}" CLICKHOUSE_DEFAULT_PASSWORD > /dev/null
  # The panel's read-only access (docs/dev-contract.md).
  env_set ICPANEL_CH_HOST 127.0.0.1
  env_set ICPANEL_CH_PORT 8123
  env_set ICPANEL_CH_USER icpanel_ro
  env_set ICPANEL_CH_PASSWORD "${ro_pw}"
  env_set ICPANEL_CH_DATABASE "${CH_DATABASE}"
  env_set ICPANEL_CH_TABLE "${CH_TABLE}"
}

alog_redis() {
  local changed=0 conf=/etc/redis/redis.conf include='include /etc/redis/icpanel.conf'
  # 0640 root:redis: it holds the requirepass password.
  render "${ROOT_DIR}/deploy/alog/redis-icpanel.conf" /etc/redis/icpanel.conf 0640 root:redis \
    "@REDIS_PASSWORD@=$(env_get NLS_REDIS_PASSWORD "${ALOG_ENV}")"
  (( RENDER_CHANGED )) && changed=1
  # Last line of redis.conf, so our values win over the package defaults above it.
  if [[ $(tail -n 1 "${conf}") != "${include}" ]]; then
    sed -i "\|^${include}\$|d" "${conf}"
    printf '%s\n' "${include}" >> "${conf}"
    changed=1
  fi
  systemctl enable redis-server
  if (( changed )) || ! systemctl is-active --quiet redis-server; then systemctl restart redis-server; fi
  # A new password: the running receiver and worker must restart to pick it up (alog_units).
  if (( changed )); then ALOG_CHANGED=1; fi
}

sha256_hex() { printf '%s' "$1" | sha256sum | cut -d ' ' -f 1; }

alog_clickhouse() {
  local changed=0 i
  render "${ROOT_DIR}/deploy/alog/clickhouse-config.xml" /etc/clickhouse-server/config.d/icpanel.xml \
    0640 root:clickhouse
  (( RENDER_CHANGED )) && changed=1
  render "${ROOT_DIR}/deploy/alog/clickhouse-users.xml" /etc/clickhouse-server/users.d/icpanel.xml \
    0640 root:clickhouse \
    "@DEFAULT_HASH@=$(sha256_hex "$(env_get CLICKHOUSE_DEFAULT_PASSWORD "${CH_DEFAULT_PW_FILE}")")" \
    "@NETLOG_HASH@=$(sha256_hex "${CH_NETLOG_PW}")" \
    "@RO_HASH@=$(sha256_hex "$(env_get ICPANEL_CH_PASSWORD)")"
  (( RENDER_CHANGED )) && changed=1
  systemctl enable clickhouse-server
  if (( changed )) || ! systemctl is-active --quiet clickhouse-server; then systemctl restart clickhouse-server; fi
  for (( i = 0; i < 60; i++ )); do
    ch_query netlog "${CH_NETLOG_PW}" 'SELECT 1' > /dev/null 2>&1 && return 0
    sleep 2
  done
  die "ClickHouse does not answer as user netlog (journalctl -u clickhouse-server)"
}

# Alog code and venv under /opt/network-log-server (root-owned, read-only for netlog).
alog_code() {
  local dir out=""
  for dir in backend database systemd; do
    out+=$(rsync -a -i --delete --exclude '__pycache__/' --exclude '*.pyc' \
      "${ROOT_DIR}/vendor/alog/${dir}/" "${ALOG_HOME}/${dir}/")
  done
  install -m 0644 -o root -g root "${ROOT_DIR}/deploy/alog/requirements.txt" "${ALOG_HOME}/requirements.txt"
  chown -R root:root "${ALOG_HOME}/backend" "${ALOG_HOME}/database" "${ALOG_HOME}/systemd"
  [[ -z ${out} ]] || ALOG_CHANGED=1
  [[ -x ${ALOG_HOME}/venv/bin/python ]] || python3 -m venv "${ALOG_HOME}/venv"
  "${ALOG_HOME}/venv/bin/pip" install --disable-pip-version-check --no-input -q -r "${ALOG_HOME}/requirements.txt"
  install -m 0755 -o root -g root "${ROOT_DIR}/deploy/bin/nls-admin" "${NLS_ADMIN}"
}

alog_config() {
  render "${ROOT_DIR}/deploy/alog/log-server.yaml" "${ALOG_ETC}/log-server.yaml" 0640 root:netlog
  (( RENDER_CHANGED )) && ALOG_CHANGED=1
  return 0
}

# init-db is idempotent (CREATE ... IF NOT EXISTS) and takes the TTL from Alog's SQLite settings.
# Our retention (Annex-A: >= 400 days) is applied whenever the stored one is shorter, e.g. an older
# install still on Alog's 12-month default. A longer one set with nls-admin apply-retention is kept
# (MODIFY TTL rewrites every part, so it is not re-applied on every run).
alog_init_db() {
  local stored
  "${NLS_ADMIN}" init-db --schema "${ALOG_HOME}/database/schema/clickhouse.sql"
  stored=$(alog_setting retention_months)
  if [[ ! ${stored} =~ ^[0-9]+$ ]] || (( stored < ALOG_RETENTION_MONTHS )); then
    log "Alog retention ${stored:-unset} months -> ${ALOG_RETENTION_MONTHS}"
    "${NLS_ADMIN}" apply-retention --hot-days "${ALOG_HOT_DAYS}" --retention-months "${ALOG_RETENTION_MONTHS}"
  fi
}

# A value from Alog's SQLite settings table, "0" when unset. Usage: alog_setting KEY
alog_setting() {
  (cd / && runuser -u netlog -- env NLS_CONFIG_DIR="${ALOG_ETC}" PYTHONPATH="${ALOG_HOME}/backend" \
    "${ALOG_HOME}/venv/bin/python" -P -c 'import sys
from app.config import get_config
from app.database.meta import MetadataStore
print(MetadataStore(get_config().paths.metadata_db).get_setting(sys.argv[1], "0"))' "$1")
}

# Only the receiver, worker and maintenance timer: not network-log-server-api (no web UI, no nginx site).
alog_units() {
  local unit
  for unit in network-log-server-receiver.service network-log-server-worker.service \
    network-log-server-maintenance.service network-log-server-maintenance.timer; do
    render "${ROOT_DIR}/vendor/alog/systemd/${unit}" "/etc/systemd/system/${unit}" 0644 root:root
    (( RENDER_CHANGED )) && ALOG_CHANGED=1
  done
  # OnFailure= alert drop-ins (vendor units stay unmodified); daemon-reload is enough for them.
  install_dropin alog-onfailure.conf network-log-server-receiver.service network-log-server-worker.service \
    network-log-server-maintenance.service
  systemctl enable "${ALOG_UNITS[@]}"
  # On an update from a pre-Alog install rsyslog still holds UDP 514 until step 8 removes its icpanel input;
  # the receiver (Restart=always) binds as soon as it is free.
  if (( ALOG_CHANGED )); then
    systemctl restart "${ALOG_UNITS[@]}"
  else
    systemctl start "${ALOG_UNITS[@]}"
  fi
}
