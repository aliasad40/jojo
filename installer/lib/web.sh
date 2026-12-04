# shellcheck shell=bash
# Step 11: nginx with TLS (self-signed or Let's Encrypt), Gunicorn, worker units and timers.

readonly TLS_DIR=/etc/icpanel/tls
readonly ACME_ROOT=/var/www/icpanel-acme
readonly SERVICES=(icpanel-web.service icpanel-nms.service)
readonly TIMERS=(icpanel-expiry icpanel-billing icpanel-jobs icpanel-integrity icpanel-verify icpanel-retention icpanel-backup
  icpanel-offsite icpanel-health icpanel-update)

step_web() {
  log "Step 10/14: nginx, TLS, systemd units"
  ensure_selfsigned
  install -d -m 0755 -o root -g root "${ACME_ROOT}"
  # nginx must serve port 80 (self-signed on 443) before certbot can answer the HTTP challenge.
  write_nginx "${TLS_DIR}/selfsigned.crt" "${TLS_DIR}/selfsigned.key"
  local le_dir=/etc/letsencrypt/live/${CFG[PANEL_HOST]} hsts=0
  if [[ ${CFG[HTTPS_MODE]} == letsencrypt ]] && { [[ -s ${le_dir}/fullchain.pem ]] || request_letsencrypt; }; then
    write_nginx "${le_dir}/fullchain.pem" "${le_dir}/privkey.pem"
    hsts=1
  fi
  # HSTS only with a trusted certificate: with a self-signed one browsers would refuse the panel outright.
  env_set ICPANEL_HSTS "${hsts}"
  install_app_units
}

install_app_units() {
  local timer units=(icpanel-alert@.service "${SERVICES[@]}")
  for timer in "${TIMERS[@]}"; do units+=("${timer}.service" "${timer}.timer"); done
  install_units "${units[@]}"
  systemctl enable "${SERVICES[@]}"
  # restart, not start: a re-run or update must load the new code.
  systemctl restart "${SERVICES[@]}"
  local timers=("${TIMERS[@]/%/.timer}")
  if [[ ${INSTALL_MODE} == update ]]; then
    systemctl enable "${timers[@]}"
    PAUSED_TIMERS+=("${timers[@]}")  # started when install.sh exits (resume_timers), after the last step
  else
    systemctl enable --now "${timers[@]}"
  fi
}

ensure_selfsigned() {
  install -d -m 0750 -o root -g root "${TLS_DIR}"
  [[ -s ${TLS_DIR}/selfsigned.crt && -s ${TLS_DIR}/selfsigned.key ]] && return 0
  local host=${CFG[PANEL_HOST]} san="IP:${CFG[SERVER_IP]}"
  if ! valid_ipv4 "${host}"; then
    san="DNS:${host},${san}"
  elif [[ ${host} != "${CFG[SERVER_IP]}" ]]; then
    san="IP:${host},${san}"
  fi
  (umask 077 && openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=${host}" \
    -addext "subjectAltName=${san}" -keyout "${TLS_DIR}/selfsigned.key" -out "${TLS_DIR}/selfsigned.crt" 2> /dev/null)
  chmod 0644 "${TLS_DIR}/selfsigned.crt"
}

write_nginx() {  # write_nginx CERT KEY
  render "${ROOT_DIR}/deploy/nginx/icpanel.conf" /etc/nginx/sites-available/icpanel 0644 root:root \
    "@TLS_CERT@=$1" "@TLS_KEY@=$2" "@ACME_ROOT@=${ACME_ROOT}" "@STATIC_DIR@=${STATIC_DIR}" "@MEDIA_DIR@=${MEDIA_DIR}"
  ln -sfn ../sites-available/icpanel /etc/nginx/sites-enabled/icpanel
  rm -f /etc/nginx/sites-enabled/default
  nginx -t > /dev/null 2>&1 || die "nginx config test failed; run: nginx -t"
  systemctl enable nginx
  if systemctl is-active --quiet nginx; then systemctl reload nginx; else systemctl start nginx; fi
}

# Needs DNS for PANEL_HOST pointing here and port 80 reachable. On failure the panel stays on the
# self-signed certificate; re-run install.sh once DNS is ready.
request_letsencrypt() {
  if certbot certonly --webroot -w "${ACME_ROOT}" -d "${CFG[PANEL_HOST]}" --non-interactive --agree-tos \
    -m "${CFG[ADMIN_EMAIL]}" --keep-until-expiring --deploy-hook 'systemctl reload nginx'; then
    return 0
  fi
  warn "Let's Encrypt certificate request failed; using the self-signed certificate for now."
  return 1
}
