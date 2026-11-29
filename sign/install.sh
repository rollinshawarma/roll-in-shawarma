#!/usr/bin/env bash
# Roll-In Shawarma LED sign gateway installer (Raspberry Pi OS Bookworm or newer).
#   curl -fsSL https://rollinshawarma.com/sign/install.sh | sudo bash -s -- <SIGN_KEY>
# Re-run any time to update; the key is optional on re-runs.
set -euo pipefail

KEY="${1:-}"
APP=/opt/rollin-sign
ENV=/etc/rollin-sign.env
SRC=https://rollinshawarma.com/sign/rollin_sign.py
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
curl -fsSL "$SRC" -o "$APP/rollin_sign.py.new"
"$APP/venv/bin/python" -m py_compile "$APP/rollin_sign.py.new"
mv "$APP/rollin_sign.py.new" "$APP/rollin_sign.py"

echo "== Settings ($ENV)"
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
cat > /etc/systemd/system/rollin-sign.service <<EOF
[Unit]
Description=Roll-In Shawarma LED sign
After=network-online.target bluetooth.service
Wants=network-online.target bluetooth.service

[Service]
EnvironmentFile=$ENV
ExecStart=$APP/venv/bin/python $APP/rollin_sign.py
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectHome=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now rollin-sign >/dev/null
systemctl restart rollin-sign

cat <<EOF

Done. The sign service is running.
  Watch it:      journalctl -u rollin-sign -f
  Find signs:    sudo systemctl stop rollin-sign; set -a; . $ENV; $APP/venv/bin/python $APP/rollin_sign.py --scan; sudo systemctl start rollin-sign
  Test the feed: set -a; . $ENV; $APP/venv/bin/python $APP/rollin_sign.py --once

Close the CoolLED1248 app on your phone - the sign talks to one device at a time.
Optional, after everything works: sudo raspi-config nonint enable_overlayfs && sudo reboot
(protects the SD card from sudden power-offs; turn it off again before updating).
EOF
