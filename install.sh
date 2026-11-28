#!/usr/bin/env bash
# Installs klipper-usb-nfc: system packages, kernel module blacklist,
# Python venv and the nfc-spoolman systemd service.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE=nfc-spoolman
RUN_USER="${SUDO_USER:-$USER}"

if [ "$(id -u)" -eq 0 ] && [ -z "${SUDO_USER:-}" ]; then
    echo "Run this as the user that runs Klipper (not root); it will use sudo." >&2
    exit 1
fi

echo "==> Installing system packages"
sudo apt-get update
sudo apt-get install -y pcscd libccid pcsc-tools python3-venv python3-dev swig libpcsclite-dev

echo "==> Blacklisting kernel NFC modules"
sudo install -m 644 "$DIR/blacklist-nfc.conf" /etc/modprobe.d/blacklist-nfc.conf
sudo modprobe -r pn533_usb pn533 nfc 2>/dev/null || true
sudo systemctl enable --now pcscd
sudo systemctl restart pcscd

echo "==> Creating Python virtualenv"
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install --upgrade pip
"$DIR/venv/bin/pip" install -r "$DIR/requirements.txt"

if [ ! -f "$DIR/nfc-spoolman.env" ]; then
    cp "$DIR/nfc-spoolman.env.example" "$DIR/nfc-spoolman.env"
fi

echo "==> Installing systemd service"
sed -e "s|%USER%|$RUN_USER|g" -e "s|%DIR%|$DIR|g" "$DIR/nfc-spoolman.service" \
    | sudo tee /etc/systemd/system/$SERVICE.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now $SERVICE

# Let Moonraker's update manager restart the service
ASVC="$(eval echo ~"$RUN_USER")/printer_data/moonraker.asvc"
if [ -f "$ASVC" ] && ! grep -qx "$SERVICE" "$ASVC"; then
    echo "==> Adding $SERVICE to $ASVC"
    echo "$SERVICE" >> "$ASVC"
fi

echo
echo "Done. Follow the logs with:  journalctl -u $SERVICE -f"
echo "Check tag contents with:     sudo systemctl stop $SERVICE && $DIR/venv/bin/python $DIR/nfc_spoolman.py --dump"
