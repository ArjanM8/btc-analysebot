#!/usr/bin/env bash
# Installs the BTC analysis bot as systemd services on Ubuntu or Debian.
#
# Usage:  sudo ./install.sh
#
# You can safely run this script again (for example after an update): it leaves /opt/btcbot/.env and the
# database in /opt/btcbot/data alone and only updates the code, the environment and the services.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this script with sudo." >&2
  exit 1
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST="/opt/btcbot"
PORT="8080"

echo "==> Installing packages (python3, venv, curl)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv curl ca-certificates >/dev/null

echo "==> Copying code to $DEST"
mkdir -p "$DEST/data"
rm -rf "$DEST/btcbot" "$DEST/deploy"
cp -r "$SRC/btcbot" "$SRC/deploy" "$DEST/"
find "$DEST/btcbot" -name '__pycache__' -type d -prune -exec rm -rf {} +
cp "$SRC/requirements.txt" "$SRC/.env.example" "$DEST/"

echo "==> Building the Python environment (this can take a few minutes)"
[ -d "$DEST/venv" ] || python3 -m venv "$DEST/venv"
"$DEST/venv/bin/pip" install -q --upgrade pip
"$DEST/venv/bin/pip" install -q -r "$DEST/requirements.txt"

if [ ! -f "$DEST/.env" ]; then
  echo "==> Creating an empty .env (notifications are optional)"
  cp "$DEST/.env.example" "$DEST/.env"
fi
sed -i 's/\r$//' "$DEST/.env"   # strip Windows line endings
chmod 600 "$DEST/.env"

echo "==> Installing services and timers"
cp "$DEST"/deploy/*.service "$DEST"/deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now btcbot-collector btcbot-web btcbot-monitor.timer btcbot-analysis.timer >/dev/null 2>&1

# The Telegram bot only works with a token and chat id; without those values it stays off.
telegram_ready() {
  grep -qE '^BTCBOT_TELEGRAM_TOKEN=.+' "$DEST/.env" && grep -qE '^BTCBOT_TELEGRAM_CHAT_ID=.+' "$DEST/.env"
}
if telegram_ready; then
  systemctl enable --now btcbot-bot >/dev/null 2>&1
  echo "    Telegram bot started."
else
  systemctl disable --now btcbot-bot >/dev/null 2>&1 || true
  echo "    Telegram bot not started: fill in BTCBOT_TELEGRAM_TOKEN and BTCBOT_TELEGRAM_CHAT_ID in $DEST/.env"
  echo "    and then run: sudo systemctl enable --now btcbot-bot"
fi

echo "==> Waiting for the dashboard to respond"
for _ in $(seq 1 45); do
  if curl -fs -o /dev/null "http://127.0.0.1:$PORT/"; then
    HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
    echo "Done. Open http://${HOST:-localhost}:$PORT in your browser."
    echo
    echo "The collector is now fetching history from 2017; all of it takes roughly two hours."
    echo "As soon as the 1-hour data is there (after a few minutes) you can start the analysis and monitor yourself:"
    echo "  sudo systemctl start btcbot-analysis && sudo systemctl start btcbot-monitor"
    echo "Progress:   journalctl -u btcbot-collector -f"
    echo "Analysis:   runs every night at 04:10, or now with: sudo systemctl start btcbot-analysis"
    exit 0
  fi
  sleep 1
done
echo "The dashboard did not respond within 45 seconds. Check with: journalctl -u btcbot-web -n 50" >&2
exit 1
