#!/usr/bin/env bash
# Roll-In Shawarma LED sign Pi: add a Wi-Fi network (e.g. the store Wi-Fi).
#
#   curl -fsSL https://rollinshawarma.com/sign/add-wifi.sh -o add-wifi.sh
#   sudo bash add-wifi.sh
#
# Saves the network on the Pi alongside the one it already knows (the truck /
# hotspot Wi-Fi set in Raspberry Pi Imager). The Pi then joins whichever is in
# range by itself; when both are, it prefers the one with the higher priority.
# The password is typed at a hidden prompt, so it never lands in shell history.
# Works on Raspberry Pi OS Bookworm (NetworkManager). Run it again to change the
# password of a saved network, or with --list / --remove "Name".
set -euo pipefail

say()  { printf '%s\n' "$*"; }
bold() { printf '\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\033[31m%s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run it with sudo:  sudo bash add-wifi.sh"
# Prompts read from the keyboard even when the script itself was piped in.
if [ -n "${ADDWIFI_IN:-}" ]; then exec 3<"$ADDWIFI_IN"; elif [ -r /dev/tty ]; then exec 3</dev/tty; else exec 3<&0; fi
command -v nmcli >/dev/null 2>&1 || die "NetworkManager (nmcli) isn't on this Pi. It needs Raspberry Pi OS Bookworm or newer."

list_saved() {
  bold "Saved Wi-Fi networks (higher priority wins when both are in range):"
  nmcli -t -f NAME,TYPE,AUTOCONNECT-PRIORITY connection show | awk -F: '$2=="802-11-wireless"{printf "  %-32s priority %s\n", $1, $3}'
  local now; now=$(nmcli -t -f ACTIVE,SSID dev wifi 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')
  say "Connected now: ${now:-nothing}"
}

case "${1:-}" in
  --list) list_saved; exit 0 ;;
  --remove)
    [ -n "${2:-}" ] || die 'Usage: sudo bash add-wifi.sh --remove "Name"'
    nmcli connection delete "$2" && say "Removed \"$2\"."; list_saved; exit 0 ;;
esac

# The SD-card protection (overlay) throws away changes on every reboot.
if grep -qs ' / overlay ' /proc/mounts || [ "$(raspi-config nonint get_overlay_now 2>/dev/null || echo 1)" = "0" ]; then
  bold "SD-card protection is on, so a new Wi-Fi would be forgotten at the next reboot."
  say  "Turn it off, reboot, run this again, then turn it back on:"
  say  "  sudo raspi-config nonint disable_overlayfs && sudo reboot"
  say  "  (after adding the Wi-Fi)  sudo raspi-config nonint enable_overlayfs && sudo reboot"
  exit 1
fi

# 5 GHz channels stay blocked until the Wi-Fi country is set.
if command -v raspi-config >/dev/null 2>&1; then
  c=$(raspi-config nonint get_wifi_country 2>/dev/null || true)
  if [ -z "$c" ]; then raspi-config nonint do_wifi_country US >/dev/null 2>&1 && say "Wi-Fi country set to US."; fi
fi
nmcli radio wifi on >/dev/null 2>&1 || true

bold "Wi-Fi networks the Pi can see right now:"
nmcli -f SSID,SIGNAL,SECURITY dev wifi list --rescan yes 2>/dev/null | awk 'NR==1 || $1!="--"' | head -15 || true
say ""

read -r -p "Store Wi-Fi name (exactly as shown, capitals count): " SSID <&3
[ -n "$SSID" ] || die "No name given."
read -r -s -p "Password (leave empty for an open network): " PASS <&3; say ""
if [ -n "$PASS" ] && [ "${#PASS}" -lt 8 ]; then die "Wi-Fi passwords are at least 8 characters. Nothing was saved."; fi
read -r -p "Is it a hidden network (not in the list above)? [y/N] " HIDDEN <&3
read -r -p "Prefer it over the truck Wi-Fi when both are in range? [Y/n] " PREFER <&3

NAME="$SSID"
PRIO=$([[ "${PREFER:-y}" =~ ^[Nn] ]] && echo 5 || echo 20)
HID=$([[ "${HIDDEN:-n}" =~ ^[Yy] ]] && echo yes || echo no)

if nmcli -t -f NAME connection show | grep -Fxq "$NAME"; then
  say "\"$NAME\" is already saved. Updating it."
else
  nmcli connection add type wifi con-name "$NAME" ifname wlan0 ssid "$SSID" >/dev/null
fi
nmcli connection modify "$NAME" \
  802-11-wireless.ssid "$SSID" 802-11-wireless.hidden "$HID" \
  connection.autoconnect yes connection.autoconnect-priority "$PRIO" \
  ipv4.method auto ipv6.method auto
if [ -n "$PASS" ]; then
  nmcli connection modify "$NAME" wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PASS"
else
  nmcli connection modify "$NAME" remove wifi-sec >/dev/null 2>&1 || true
fi
unset PASS
bold "Saved \"$NAME\" (priority $PRIO)."

# Switching now would cut an SSH session that runs over Wi-Fi, so ask first.
VIA_WIFI=no
if [ -n "${SSH_CONNECTION:-}" ]; then
  ip_local=$(awk '{print $3}' <<<"$SSH_CONNECTION")
  ip -o addr show wlan0 2>/dev/null | grep -qw "$ip_local" && VIA_WIFI=yes
fi
if [ "$VIA_WIFI" = yes ]; then
  say "You're connected to this Pi over Wi-Fi, so it won't switch now (that would cut this window)."
  say "It joins \"$NAME\" by itself after a reboot, or whenever the current Wi-Fi drops."
  read -r -p "Reboot now to try it? The sign comes back on its own in about a minute. [y/N] " RB <&3
  if [[ "${RB:-n}" =~ ^[Yy] ]]; then say "Rebooting…"; systemctl reboot; fi
else
  read -r -p "Connect to \"$NAME\" now to test it? [Y/n] " GO <&3
  if [[ ! "${GO:-y}" =~ ^[Nn] ]]; then
    if nmcli --wait 30 connection up "$NAME" >/dev/null 2>&1; then
      bold "Connected to \"$NAME\"."
      if curl -fsS -m 10 -o /dev/null https://www.google.com/generate_204 2>/dev/null; then say "Internet works."; else say "Connected, but no internet yet. A guest Wi-Fi with a sign-in page won't work for the sign."; fi
    else
      say "Couldn't connect to \"$NAME\" (wrong password or out of range). It stays saved; run this again to change the password."
      nmcli connection up "$(nmcli -t -f NAME,TYPE connection show | awk -F: '$2=="802-11-wireless" && $1!="'"$NAME"'"{print $1; exit}')" >/dev/null 2>&1 || true
    fi
  fi
fi
say ""
list_saved
say ""
say "Check the sign afterwards in the staff portal (LED signs: status should be green), or: journalctl -u rollin-sign -f"
