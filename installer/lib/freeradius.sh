# shellcheck shell=bash
# Step 7: FreeRADIUS 3.2 with rlm_sql on the panel database.
#
# We ship our own files instead of editing the package's: a module file `icpanel-sql` (instance name `sql`),
# our queries.conf, and a virtual server `icpanel` that replaces `default` and `inner-tunnel`.
# Package conffiles stay untouched except clients.conf (localhost self-test client only; routers come from SQL).

readonly FR_DIR=/etc/freeradius/3.0

step_freeradius() {
  log "Step 7/14: FreeRADIUS"
  grep -q 'Mikrotik-Rate-Limit' /usr/share/freeradius/dictionary.mikrotik \
    || die "FreeRADIUS MikroTik dictionary not found (/usr/share/freeradius/dictionary.mikrotik)"
  local src=${ROOT_DIR}/deploy/freeradius changed=0
  install -d -m 0750 -o root -g freerad "${FR_DIR}/mods-config/sql/icpanel"
  render "${src}/icpanel-sql" "${FR_DIR}/mods-available/icpanel-sql" 0640 root:freerad \
    "@DB_NAME@=${DB_NAME}" "@DB_USER@=${DB_USER}" "@DB_PASSWORD@=$(env_get ICPANEL_DB_PASSWORD)"
  changed=$(( changed | RENDER_CHANGED ))
  render "${src}/queries.conf" "${FR_DIR}/mods-config/sql/icpanel/queries.conf" 0640 root:freerad
  changed=$(( changed | RENDER_CHANGED ))
  render "${src}/site-icpanel" "${FR_DIR}/sites-available/icpanel" 0640 root:freerad
  changed=$(( changed | RENDER_CHANGED ))
  render "${src}/clients.conf" "${FR_DIR}/clients.conf" 0640 root:freerad \
    "@LOCAL_SECRET@=$(env_get ICPANEL_LOCAL_RADIUS_SECRET)"
  changed=$(( changed | RENDER_CHANGED ))

  ln -sfn ../mods-available/icpanel-sql "${FR_DIR}/mods-enabled/icpanel-sql"
  ln -sfn ../sites-available/icpanel "${FR_DIR}/sites-enabled/icpanel"
  # eap needs the inner-tunnel server; PPPoE uses PAP/CHAP/MS-CHAP, so neither is loaded.
  rm -f "${FR_DIR}/sites-enabled/default" "${FR_DIR}/sites-enabled/inner-tunnel" \
    "${FR_DIR}/mods-enabled/eap" "${FR_DIR}/mods-enabled/sql"

  freeradius -XC > /dev/null 2>&1 || die "FreeRADIUS config check failed; run: freeradius -XC"
  # Boot order: start after PostgreSQL, which holds the router (client) list.
  install_dropin freeradius-icpanel.conf freeradius.service
  systemctl enable freeradius
  if (( changed )) || ! systemctl is-active --quiet freeradius; then systemctl restart freeradius; fi

  # Recreate the self-test user every run: a go-live cleanup (or anything else) may have deleted it.
  as_icpanel shell -c 'from radius.services import ensure_selftest_user; ensure_selftest_user()' > /dev/null
  local try
  for try in 1 2 3 4 5; do
    if radius_selftest; then log "RADIUS self-test login passed"; return 0; fi
    sleep "${try}"
  done
  die "RADIUS self-test login failed (user icpanel-selftest from 127.0.0.1); check: journalctl -u freeradius"
}
