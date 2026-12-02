#!/usr/bin/env bash
# Installs klipper-usb-nfc: system packages, Python venv and the
# nfc-spoolman systemd service.
#
#   ./install.sh                       ACR122U or other PC/SC reader
#   ./install.sh --pn532 /dev/ttyUSB1  PN532 on a USB serial adapter
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE=nfc-spoolman
RUN_USER="${SUDO_USER:-$USER}"
BACKEND=pcsc
PN532_DEV=""

usage() { sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --pn532) BACKEND=pn532; PN532_DEV="${2:-}"; [ -n "$PN532_DEV" ] || usage; shift 2 ;;
        -h|--help) usage ;;
        *) echo "Unknown option: $1" >&2; usage ;;
    esac
done

if [ "$(id -u)" -eq 0 ] && [ -z "${SUDO_USER:-}" ]; then
    echo "Run this as the user that runs Klipper (not root); it will use sudo." >&2
    exit 1
fi

if [ "$BACKEND" = pn532 ]; then
    PN532_DEV="$(readlink -f "$PN532_DEV")"
    if [ ! -c "$PN532_DEV" ]; then
        echo "$PN532_DEV is not a serial device. Plug in the adapter and check: ls /dev/ttyUSB* /dev/ttyACM*" >&2
        exit 1
    fi
    if grep -rqs -- "$PN532_DEV" ~/printer_data/config/*.cfg 2>/dev/null; then
        echo "$PN532_DEV appears in your Klipper config - that is the printer MCU, not the PN532." >&2
        exit 1
    fi
fi

echo "==> Installing system packages"
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev swig libpcsclite-dev

if [ "$BACKEND" = pcsc ]; then
    sudo apt-get install -y pcscd libccid pcsc-tools
    echo "==> Blacklisting kernel NFC modules"
    sudo install -m 644 "$DIR/blacklist-nfc.conf" /etc/modprobe.d/blacklist-nfc.conf
    sudo modprobe -r pn533_usb pn533 nfc 2>/dev/null || true
    sudo systemctl enable --now pcscd
    sudo systemctl restart pcscd
else
    echo "==> Adding $RUN_USER to the dialout group"
    sudo usermod -aG dialout "$RUN_USER"

    echo "==> Creating /dev/nfc-pn532 udev rule for $PN532_DEV"
    props="$(udevadm info -q property -n "$PN532_DEV")"
    prop() { echo "$props" | sed -n "s/^$1=//p"; }
    vid="$(prop ID_VENDOR_ID)"; pid="$(prop ID_MODEL_ID)"
    serial="$(prop ID_SERIAL_SHORT)"; path="$(prop ID_PATH)"
    if [ -n "$serial" ]; then
        match="ENV{ID_VENDOR_ID}==\"$vid\", ENV{ID_MODEL_ID}==\"$pid\", ENV{ID_SERIAL_SHORT}==\"$serial\""
        echo "    matching adapter by serial number $serial"
    else
        match="ENV{ID_PATH}==\"$path\""
        echo "    adapter has no serial number; matching by USB port ($path)"
        echo "    keep it plugged into this same USB port"
    fi
    echo "SUBSYSTEM==\"tty\", $match, SYMLINK+=\"nfc-pn532\", GROUP=\"dialout\", MODE=\"0660\", ENV{ID_MM_DEVICE_IGNORE}=\"1\"" \
        | sudo tee /etc/udev/rules.d/99-nfc-pn532.rules
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=tty
    sleep 1
    if [ -e /dev/nfc-pn532 ]; then
        echo "    /dev/nfc-pn532 -> $(readlink -f /dev/nfc-pn532)"
    else
        echo "    WARNING: /dev/nfc-pn532 not created; see Troubleshooting in README.md" >&2
    fi
fi

echo "==> Creating Python virtualenv"
python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install --upgrade pip
"$DIR/venv/bin/pip" install -r "$DIR/requirements.txt"

ENV_FILE="$DIR/nfc-spoolman.env"
if [ ! -f "$ENV_FILE" ]; then
    cp "$DIR/nfc-spoolman.env.example" "$ENV_FILE"
    if [ "$BACKEND" = pn532 ]; then
        sed -i -e 's/^NFC_SPOOLMAN_ARGS=/#NFC_SPOOLMAN_ARGS=/' \
               -e 's/^#NFC_SPOOLMAN_ARGS="--backend pn532/NFC_SPOOLMAN_ARGS="--backend pn532/' "$ENV_FILE"
    fi
elif ! grep -q "^NFC_SPOOLMAN_ARGS=.*--backend $BACKEND" "$ENV_FILE" && [ "$BACKEND" = pn532 ]; then
    echo "NOTE: $ENV_FILE already exists; add '--backend pn532' to NFC_SPOOLMAN_ARGS yourself."
fi

echo "==> Installing systemd service"
sed -e "s|%USER%|$RUN_USER|g" -e "s|%DIR%|$DIR|g" "$DIR/nfc-spoolman.service" \
    | sudo tee /etc/systemd/system/$SERVICE.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable $SERVICE
sudo systemctl restart $SERVICE

# Let Moonraker's update manager restart the service
ASVC="$(eval echo ~"$RUN_USER")/printer_data/moonraker.asvc"
if [ -f "$ASVC" ] && ! grep -qx "$SERVICE" "$ASVC"; then
    echo "==> Adding $SERVICE to $ASVC"
    echo "$SERVICE" >> "$ASVC"
fi

# Klipper macros for linking tags from the console
CONFIG_DIR="$(eval echo ~"$RUN_USER")/printer_data/config"
if [ -d "$CONFIG_DIR" ]; then
    echo "==> Linking nfc_spoolman.cfg into $CONFIG_DIR"
    ln -sfn "$DIR/nfc_spoolman.cfg" "$CONFIG_DIR/nfc_spoolman.cfg"
    if ! grep -qs '^\[include nfc_spoolman.cfg\]' "$CONFIG_DIR/printer.cfg"; then
        echo "    To link tags from Klipper, add  [include nfc_spoolman.cfg]  to printer.cfg"
    fi
fi

echo
echo "Done. Follow the logs with:  journalctl -u $SERVICE -f"
if [ "$BACKEND" = pn532 ]; then
    echo "Log out and back in (or reboot) before running the script by hand, so the dialout group applies."
fi
