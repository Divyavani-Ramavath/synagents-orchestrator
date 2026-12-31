#!/bin/bash
# Starts SynAgents in a GitHub codespace and shows the link and the password.
#
#   internet -> GitHub's port forwarding -> gate (password) -> dashboard, demo app
#
# Safe to run again: it keeps the data and the password, and starts only what
# is not running. The passwords are stored outside the Git checkout.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="${REPO:-https://github.com/Divyavani-Ramavath/synagents-orchestrator}"
APP_VERSION="${APP_VERSION:-fd49798}"
DATA="${DATA:-/workspaces/.synagents-live}"
LOG="$DATA/start.log"

sudo mkdir -p "$DATA"
sudo chown "$(id -u):$(id -g)" "$DATA"
chmod 700 "$DATA"
exec 9> "$DATA/lock"
if ! flock -n 9; then echo "SynAgents is already being started in another terminal."; exit 0; fi

trap 'echo; echo "This step did not work. The last messages were:"; tail -n 15 "$LOG"; echo; echo "Send a screenshot of this window to Claude."' ERR
say() { echo; echo "$1"; }
retry() { local n; for n in 1 2 3; do "$@" >> "$LOG" 2>&1 9>&- && return 0; sleep $((n * 5)); done; return 1; }
secret() { ( umask 077; [ -s "$DATA/$1" ] || openssl rand -hex "$2" > "$DATA/$1" ); cat "$DATA/$1"; }

: > "$LOG"
echo "Starting SynAgents. The first time takes about 5 to 10 minutes; later starts are quicker."

say "Step 1 of 4: waiting for Docker..."
for _ in $(seq 60); do docker info > /dev/null 2>&1 && break; sleep 2; done
docker info >> "$LOG" 2>&1

status() { curl --noproxy '*' -s -o /dev/null -m 10 -w '%{http_code}' "$@" || true; }
wait_until_ready() {  # $1 = how many tries, 3 seconds apart
  local n
  for n in $(seq "$1"); do
    CODE="$(status -u "reviewer:$SITE_PASSWORD" http://127.0.0.1:8081/api/health)"
    [ "$CODE" = 200 ] && return 0
    sleep 3
  done
  echo "with password: $CODE" >> "$LOG"
  return 1
}
SITE_PASSWORD="$(secret site-password 8)"
APPROVER_TOKEN="$(secret approver-token 16)"

# After the first time, Docker starts everything again by itself: only wait for it.
if [ -f "$DATA/ready" ] && wait_until_ready 30; then
  echo; echo "Everything is already running."
else

say "Step 2 of 4: getting the project..."
if [ -f "$HERE/docker-compose.yml" ]; then
  APP="$HERE"   # these files are inside the project itself
else
  APP="$DATA/app"
  [ -d "$APP/.git" ] || retry git clone "$REPO" "$APP"
  git -C "$APP" checkout --quiet "$APP_VERSION" >> "$LOG" 2>&1
fi
cd "$APP"
if [ ! -f .env ]; then
  cp .env.example .env
  setting() { sed -i "s|^$1=.*|$1=$2|" .env; grep -q "^$1=$2\$" .env; }
  setting APPROVER_TOKEN "$APPROVER_TOKEN"
  setting POSTGRES_PASSWORD "$(openssl rand -hex 24)"
  setting GRAFANA_ADMIN_PASSWORD "$(openssl rand -hex 24)"
  setting EVENT_WEBHOOK_SECRET "$(openssl rand -hex 24)"
  setting REPORT_TIMEZONE Asia/Kolkata
  chmod 600 .env
fi
# The containers write here as ordinary users.
mkdir -p backend/models demo/scratch
sudo chown 10001:10001 backend/models
sudo chmod 777 demo/scratch
# The Docker proxy cannot start with IPv6 on machines that do not have it.
cat > "$DATA/extra.yml" <<'YAML'
services:
  socket-proxy:
    environment:
      DISABLE_IPV6: 1
YAML

say "Step 3 of 4: building and starting the project (the longest step)..."
app() { docker compose --project-directory "$APP" -f "$APP/docker-compose.yml" -f "$DATA/extra.yml" "$@"; }
retry app build
retry app up -d

say "Step 4 of 4: starting the password page..."
( umask 077; printf 'reviewer:{PLAIN}%s\n' "$SITE_PASSWORD" > "$DATA/gate.htpasswd" )
chmod 644 "$DATA/gate.htpasswd"   # read by nginx's user; the folder itself is private
cp "$HERE/live-gate.conf" "$DATA/gate.conf"
cat > "$DATA/docker-compose.yml" <<'YAML'
name: synagents-public
services:
  gate:
    image: nginxinc/nginx-unprivileged:alpine
    restart: unless-stopped
    ports: ["127.0.0.1:8081:8081"]
    volumes:
      - ./gate.conf:/etc/nginx/conf.d/default.conf:ro
      - ./gate.htpasswd:/tmp/gate.htpasswd:ro
    networks: [dashboard, demo]
networks:
  dashboard: {external: true, name: synagents_default}
  demo: {external: true, name: synagents_monitoring}
YAML
retry docker compose -f "$DATA/docker-compose.yml" up -d
wait_until_ready 60
touch "$DATA/ready"

fi

# Never make the port public unless it really asks for the password.
OPEN="$(status http://127.0.0.1:8081/)"
echo "without password: $OPEN" >> "$LOG"
[ "$OPEN" = 401 ]

PUBLIC=no
if [ -n "${CODESPACE_NAME:-}" ]; then
  LINK="https://$CODESPACE_NAME-8081.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
  if gh codespace ports visibility 8081:public -c "$CODESPACE_NAME" >> "$LOG" 2>&1 9>&-; then PUBLIC=yes; fi
else
  LINK="http://127.0.0.1:8081"
fi

cat <<TEXT

==================== YOUR PROJECT IS RUNNING ====================
  Link:            $LINK
  Demo app:        $LINK/demo
  User name:       reviewer
  Password:        $SITE_PASSWORD

  Approver token:  $APPROVER_TOKEN
                   (keep this one private: it approves actions)
=================================================================
TEXT
if [ "$PUBLIC" = yes ]; then
  echo "Anyone with the link and the password can open it."
else
  echo "Only YOU can open the link so far. To let others open it: click the PORTS tab"
  echo "above, right-click port 8081, choose Port Visibility, then Public."
fi
echo "When you finish, stop it at https://github.com/codespaces to save your free hours."
