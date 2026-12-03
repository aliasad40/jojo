# shellcheck shell=bash
# Step 5: application code, venv, migrations, static files, seed data, first MikroTik script.

readonly MIKROTIK_SCRIPT=/root/icpanel-mikrotik.rsc

step_app() {
  log "Step 5/14: application"
  rsync -a --delete --exclude '__pycache__/' --exclude '*.pyc' --exclude 'dev.sqlite3' \
    --exclude '.pytest_cache/' --exclude 'media/' --exclude 'staticfiles/' \
    "${ROOT_DIR}/app/" "${ICPANEL_HOME}/app/"
  chown -R root:root "${ICPANEL_HOME}/app"
  install -m 0644 -o root -g root "${ROOT_DIR}/requirements.txt" "${ICPANEL_HOME}/requirements.txt"
  install -m 0644 -o root -g root "${ROOT_DIR}/VERSION" "${ICPANEL_HOME}/VERSION"
  # Ops scripts run by the timers (backup, offsite) and by hand (healthcheck, restore, uninstall).
  rsync -a --delete "${ROOT_DIR}/installer/" "${ICPANEL_HOME}/installer/"
  chown -R root:root "${ICPANEL_HOME}/installer"
  chmod 0755 "${ICPANEL_HOME}"/installer/*.sh  # timers exec them even if the tarball lost the x bit
  install -m 0755 -o root -g root "${ROOT_DIR}/deploy/bin/icpanel-manage" "${MANAGE}"

  [[ -x ${ICPANEL_HOME}/venv/bin/python ]] || python3 -m venv "${ICPANEL_HOME}/venv"
  "${ICPANEL_HOME}/venv/bin/pip" install --disable-pip-version-check --no-input -q \
    -r "${ICPANEL_HOME}/requirements.txt"

  as_icpanel migrate --noinput
  as_icpanel collectstatic --noinput --clear -v 0
  if [[ ${INSTALL_MODE} == install ]]; then
    seed_app
    write_allow_list
    [[ -z ${CFG[ROUTER_IP]} ]] || write_mikrotik_script
  fi
}

seed_app() {
  # Admin password via the environment, never argv (seed_initial ignores it when the admin exists).
  local -a args=(
    --company "${CFG[COMPANY_NAME]}" --short-code "${CFG[SHORT_CODE]}"
    --city-code "${CFG[CITY_CODE]}" --city-name "${CFG[CITY_NAME]}"
    --admin-user "${CFG[ADMIN_USER]}" --admin-email "${CFG[ADMIN_EMAIL]}"
  )
  if [[ -n ${CFG[ROUTER_IP]} ]]; then
    args+=(--router-name "${CFG[ROUTER_NAME]}" --router-ip "${CFG[ROUTER_IP]}" --router-version "${CFG[ROUTER_VERSION]}")
  fi
  local out
  out=$(ICPANEL_ADMIN_PASSWORD=${CFG[ADMIN_PASSWORD]} as_icpanel seed_initial "${args[@]}")
  printf '%s\n' "${out}"
  # The summary (finish.sh) shows the admin password only on the run that created the admin.
  # shellcheck disable=SC2034
  [[ ${out} == *"Admin ${CFG[ADMIN_USER]} created."* ]] && ADMIN_CREATED=1
  return 0
}

# seed_initial has no allow-list option; an empty answer keeps whatever Settings already holds.
# After the first install the list belongs to Settings: a re-run writes the answer only on the run that
# created the admin, or while Settings still holds no list, so saved answers never undo a panel edit.
write_allow_list() {
  [[ -n ${CFG[ADMIN_ALLOW_LIST]} ]] || return 0
  local lines=${CFG[ADMIN_ALLOW_LIST]//,/$'\n'}
  psql_admin -d "${DB_NAME}" -v list="${lines}" -v force="${ADMIN_CREATED:-0}" <<'SQL'
UPDATE core_sitesettings SET admin_allow_list = :'list'
WHERE :force = 1 OR btrim(coalesce(admin_allow_list, '')) = '';
SQL
}

write_mikrotik_script() {
  local tmp
  tmp=$(mktemp /root/icpanel-mikrotik.XXXXXX)  # mktemp creates it 0600
  as_icpanel render_mikrotik_script "${CFG[ROUTER_NAME]}" > "${tmp}"
  mv -f "${tmp}" "${MIKROTIK_SCRIPT}"
}
