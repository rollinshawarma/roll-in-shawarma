#!/usr/bin/env bash
# Roll-In Shawarma LED sign gateway installer (Raspberry Pi OS Bookworm or newer).
#   curl -fsSL https://rollinshawarma.com/sign/install.sh | sudo bash -s -- <SIGN_KEY>
# Re-run any time to update; the key is optional on re-runs.
set -euo pipefail

KEY="${1:-}"
APP=/opt/truck-sign
ENV=/etc/truck-sign.env
SRC=https://rollinshawarma.com/sign/truck_sign.py
DRIVER_COMMIT=abf781b671b7a89571711127be0094b308e7f722   # coolledx, pinned (newer versions are mid-rewrite)
UX_COMMIT=9289b00c1f6f81cbe2dd4e1364e8c99a8fb02a5d       # coolledux-tools (CoolLEDUX panels), pinned, MIT
SUPABASE_URL=https://njcmcaoyzujijiyfardx.supabase.co

[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }

echo "== Installing system packages"
apt-get update -qq
apt-get install -y -qq python3 python3-venv bluetooth bluez fonts-dejavu-core curl ca-certificates >/dev/null

python3 - <<'PY' || { echo "Needs Python 3.11+ (Raspberry Pi OS Bookworm). Re-flash the card with the latest Raspberry Pi OS Lite."; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY

echo "== Setting up $APP"
mkdir -p "$APP"
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q "bleak>=0.22,<1" "pillow>=10"

echo "== Installing the sign driver (coolledx @ ${DRIVER_COMMIT:0:7})"
TMP=$(mktemp -d)
curl -fsSL "https://codeload.github.com/UpDryTwist/coolledx-driver/tar.gz/$DRIVER_COMMIT" | tar -xz -C "$TMP"
SITE=$("$APP/venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
rm -rf "$SITE/coolledx"
cp -r "$TMP"/coolledx-driver-*/src/coolledx "$SITE/coolledx"
rm -rf "$TMP"
# CoolLEDUX signs (and others) only allow "write without response" on fff1; the driver
# asks for a response on some commands and the sign refuses ("Write not permitted").
sed -i 's/response=expect_response,/response=False,/' "$SITE/coolledx/client.py"
"$APP/venv/bin/python" -c "from coolledx.client import Client; from coolledx.commands import SetText" \
  || { echo "Driver did not load."; exit 1; }

echo "== Installing the CoolLEDUX driver (coolledux-tools @ ${UX_COMMIT:0:7})"
TMP=$(mktemp -d)
curl -fsSL "https://codeload.github.com/hobsone/coolledux-tools/tar.gz/$UX_COMMIT" | tar -xz -C "$TMP"
rm -rf "$SITE/coolledux"
cp -r "$TMP"/coolledux-tools-*/src/coolledux "$SITE/coolledux"
rm -rf "$TMP"
"$APP/venv/bin/python" -c "from coolledux import Panel, Frame, plan, programs" \
  || { echo "CoolLEDUX driver did not load."; exit 1; }

echo "== Downloading the gateway"
curl -fsSL "$SRC" -o "$APP/truck_sign.py.new"
"$APP/venv/bin/python" -m py_compile "$APP/truck_sign.py.new"
mv "$APP/truck_sign.py.new" "$APP/truck_sign.py"

echo "== Settings ($ENV)"
# Older Pis ran the same program under its first name (rollin_sign.py, service rollin-sign,
# /etc/rollin-sign.env). Move them over once: keep the key, sign addresses and passwords.
OLD_ENV=/etc/rollin-sign.env
if [ ! -f "$ENV" ] && [ -f "$OLD_ENV" ]; then
  echo "   Found the older rollin-sign setup: moving its settings over"
  install -m 600 "$OLD_ENV" "$ENV"
fi
if systemctl list-unit-files rollin-sign.service >/dev/null 2>&1 && systemctl cat rollin-sign >/dev/null 2>&1; then
  echo "   Stopping the older rollin-sign service (truck-sign replaces it)"
  systemctl disable --now rollin-sign >/dev/null 2>&1 || true
fi
if [ ! -f "$ENV" ]; then
  [ -n "$KEY" ] || { echo "First install needs the sign key: ... | sudo bash -s -- <SIGN_KEY>"; exit 1; }
  # The publishable (anon) key is public - it is already in the website's pages.
  ANON=sb_publishable_KKGHpbDgmjrw0jdpxTlWKg_JzMgmCO_
  umask 077
  cat > "$ENV" <<EOF
SUPABASE_URL=$SUPABASE_URL
SUPABASE_ANON_KEY=$ANON
SIGN_KEY=$KEY
# Two signs on one Pi: MAIN_SIGN_* (everything) and ORDER_SIGN_* (order tracking).
# Find them with --scan (add --all if a sign was renamed in the CoolLED app). For one sign, set MAIN_ only.
# MAIN_SIGN_ADDRESS=AA:BB:CC:DD:EE:FF
# MAIN_SIGN_TYPE=ux                (ux = full-colour CoolLEDUX panels; leave out for CoolLEDX/M)
# MAIN_SIGN_PIN=123456             (CoolLEDUX: the password set in the CoolLED app)
# ORDER_SIGN_ADDRESS=AA:BB:CC:DD:EE:FF
# ORDER_SIGN_TYPE=ux
# ORDER_SIGN_PIN=123456
# SCROLL_PX_PER_SEC=40             (fine-tune how long scrolling messages stay up)
POLL_SECONDS=3
EOF
elif [ -n "$KEY" ]; then
  sed -i "s/^SIGN_KEY=.*/SIGN_KEY=$KEY/" "$ENV"
fi
chmod 600 "$ENV"

echo "== Service"
cat > /etc/systemd/system/truck-sign.service <<EOF
[Unit]
Description=Roll-In Shawarma LED sign
After=network-online.target bluetooth.service
Wants=network-online.target bluetooth.service

[Service]
EnvironmentFile=$ENV
ExecStart=$APP/venv/bin/python $APP/truck_sign.py
Restart=always
RestartSec=5
# Hardening: the sign program can read its settings and talk to the internet and
# Bluetooth, and nothing else (no writing to the system, no new privileges).
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=full
PrivateTmp=true
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectKernelLogs=true
ProtectControlGroups=true
ProtectClock=true
ProtectHostname=true
RestrictSUIDSGID=true
RestrictRealtime=true
RestrictNamespaces=true
LockPersonality=true
MemoryDenyWriteExecute=false
SystemCallArchitectures=native
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_BLUETOOTH AF_NETLINK
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now truck-sign >/dev/null
systemctl restart truck-sign

cat <<EOF

Done. The sign service is running.
  Watch it:      journalctl -u truck-sign -f
  Find signs:    sudo systemctl stop truck-sign; set -a; . $ENV; $APP/venv/bin/python $APP/truck_sign.py --scan; sudo systemctl start truck-sign
  Test the feed: set -a; . $ENV; $APP/venv/bin/python $APP/truck_sign.py --once

Close the CoolLED1248 app on your phone - the sign talks to one device at a time.
Lock the Pi down (firewall, automatic security updates, SSH keys):
  curl -fsSL https://rollinshawarma.com/sign/harden-pi.sh | sudo bash
Optional, after everything works: sudo raspi-config nonint enable_overlayfs && sudo reboot
(protects the SD card from sudden power-offs; turn it off again before updating).
EOF
