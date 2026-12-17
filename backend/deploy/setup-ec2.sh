#!/usr/bin/env bash
# One-time setup on an Ubuntu 24.04 EC2 server. Run as the normal user (ubuntu):
#   git clone https://github.com/ADhanaseelan/jaw-ai-app.git
#   bash jaw-ai-app/backend/deploy/setup-ec2.sh
# Safe to run again (it keeps your .env). Ports 80 and 443 must be open in the security group.
set -euo pipefail
APP="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

sudo apt-get update -y
sudo apt-get install -y python3-venv caddy curl

python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

if [ ! -f "$APP/.env" ]; then
  password=""
  while [ "${#password}" -lt 8 ]; do
    read -rsp "New admin password (8 or more characters): " password; echo
  done
  key() { python3 -c "import secrets; print(secrets.token_hex(32))"; }
  (umask 077; printf 'ADMIN_USER=admin\nADMIN_PASSWORD=%s\nSECRET_KEY=%s\nINGEST_KEY=%s\nSOURCE=sim\n' \
    "$password" "$(key)" "$(key)" > "$APP/.env")
fi

if [ -z "${DOMAIN:-}" ]; then
  token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
  ip=$(curl -sf -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/public-ipv4)
  DOMAIN="${ip//./-}.sslip.io"   # free name that points to this IP, needed for HTTPS
fi

sudo tee /etc/systemd/system/jaw-ai.service >/dev/null <<UNIT
[Unit]
Description=Jaw AI backend
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000 --ws-max-size 2000000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

printf '%s {\n    reverse_proxy 127.0.0.1:8000\n}\n' "$DOMAIN" | sudo tee /etc/caddy/Caddyfile >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable jaw-ai caddy
sudo systemctl restart jaw-ai caddy

echo
echo "Done. Server address:  https://$DOMAIN"
echo "Put this in the app's .env.local:  VITE_API_URL=https://$DOMAIN"
