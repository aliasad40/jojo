# shellcheck shell=bash
# Step 4: secrets and settings in the env file, PostgreSQL tuning, database and role.
# The FreeRADIUS tables are created by the Django migrations (radius app), not by a schema file.

step_database() {
  log "Step 4/14: env file and PostgreSQL"
  [[ -f ${ENV_FILE} ]] || install -m 0640 -o root -g icpanel /dev/null "${ENV_FILE}"
  write_secrets
  write_settings
  systemctl enable --now postgresql
  pg_tune
  pg_create
}

write_secrets() {  # created once, never regenerated
  env_keep ICPANEL_DB_PASSWORD rand_hex 24
  env_keep ICPANEL_SECRET_KEY python3 -c 'import secrets; print(secrets.token_urlsafe(50))'
  env_keep ICPANEL_FERNET_KEY python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'
  env_keep ICPANEL_SELFTEST_PASSWORD rand_hex 16
  env_keep ICPANEL_LOCAL_RADIUS_SECRET rand_hex 16
}

write_settings() {  # follow the install answers on every run
  local hosts=${CFG[PANEL_HOST]}
  [[ ${hosts} == "${CFG[SERVER_IP]}" ]] || hosts+=",${CFG[SERVER_IP]}"
  # "*" last: the panel also opens on any public IP:port forwarded to it (healthcheck uses the first entry).
  env_set ICPANEL_ALLOWED_HOSTS "${hosts},*"
  env_set ICPANEL_SERVER_IP "${CFG[SERVER_IP]}"
  # ICPANEL_HSTS is set in step 11, once it is known whether a Let's Encrypt certificate is in place.
  env_set ICPANEL_DB_NAME "${DB_NAME}"
  env_set ICPANEL_DB_USER "${DB_USER}"
  env_set ICPANEL_DB_HOST 127.0.0.1
  env_set ICPANEL_DB_PORT 5432
  env_set ICPANEL_STATIC_ROOT "${STATIC_DIR}"
  env_set ICPANEL_MEDIA_ROOT "${MEDIA_DIR}"
  env_set ICPANEL_ARCHIVE_DIR "${ARCHIVE_DIR}"
  env_set ICPANEL_INTEGRITY_DIR "${INTEGRITY_DIR}"
  env_set ICPANEL_BACKUP_DIR "${BACKUP_DIR}"
}

# Design: shared_buffers 2 GB, effective_cache_size 8 GB on 16 GB RAM; scaled down on smaller servers.
pg_tune() {
  local version conf_dir mb shared cache
  version=$(find /etc/postgresql -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort -V | tail -n 1)
  conf_dir=/etc/postgresql/${version}/main/conf.d
  [[ -n ${version} && -d ${conf_dir} ]] || die "PostgreSQL cluster config not found under /etc/postgresql"
  mb=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)
  shared=$(( mb / 4 < 2048 ? mb / 4 : 2048 ))
  cache=$(( mb / 2 < 8192 ? mb / 2 : 8192 ))
  render "${ROOT_DIR}/deploy/postgresql/icpanel.conf" "${conf_dir}/icpanel.conf" 0644 postgres:postgres \
    "@SHARED_BUFFERS@=${shared}MB" "@EFFECTIVE_CACHE_SIZE@=${cache}MB"
  if (( RENDER_CHANGED )); then systemctl restart postgresql; fi
}

pg_create() {
  local password
  password=$(env_get ICPANEL_DB_PASSWORD)
  [[ ${password} =~ ^[0-9a-f]{32,}$ ]] || die "ICPANEL_DB_PASSWORD in ${ENV_FILE} must be hex"
  # The password goes through stdin, never argv; it is hex, so quoting it is safe.
  psql_admin <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${DB_USER}') THEN CREATE ROLE ${DB_USER} LOGIN; END IF;
END \$\$;
ALTER ROLE ${DB_USER} WITH LOGIN PASSWORD '${password}';
SQL
  if [[ -z $(psql_admin -tAc "SELECT 1 FROM pg_database WHERE datname = '${DB_NAME}'") ]]; then
    (cd / && runuser -u postgres -- createdb -O "${DB_USER}" -E UTF8 -T template0 "${DB_NAME}")
  fi
}
