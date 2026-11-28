# klipper-usb-nfc

Tap an NFC tag on a USB reader to set the active [Spoolman](https://github.com/Donkie/Spoolman) spool in Klipper.

This is for printers where the Klipper host has no free SPI or I2C pins: the reader plugs in over USB. A small Python service watches the reader, works out which spool the tag belongs to, and sets it as the active spool through [Moonraker](https://github.com/Arksine/moonraker). Spool usage is then tracked exactly as if you had picked the spool in Mainsail or Fluidd.

## Hardware

| Part | Notes |
|------|-------|
| **ACR122U** USB NFC reader (recommended) | Standard PC/SC smart-card reader, works on Linux with no custom drivers. The ACR1252U also works. |
| **NTAG213 / 215 / 216** tags | Stickers or coins. NTAG213 (144 bytes) is plenty. |

Avoid cheap "13.56MHz USB RFID readers" that act as a keyboard. They usually only send the tag's serial number as typed keystrokes and often only work with MIFARE tags.

## How a tag is matched to a spool

The service tries these in order and uses the first match:

1. **Spoolman link on the tag.** An NDEF URI or Text record containing `web+spoolman:s-<id>` or `.../spool/show/<id>` (the formats Spoolman's own labels use), or just a bare spool number.
2. **JSON on the tag.** An NDEF JSON record (for example OpenSpool format) with a `spool_id` or `spoolman_id` key.
3. **Tag serial number (UID).** Matched against a Spoolman spool extra field named `nfc_uid`. This works with any tag, including blank or locked ones.

After setting the spool, the service prints a message in the Klipper console, for example `NFC: Active spool set to #12`. Holding a tag on the reader only triggers once; remove it and tap again to re-scan.

## Requirements

- A Debian- or Ubuntu-based Klipper host (mini PC, Raspberry Pi, and so on)
- Moonraker with Spoolman already set up: a `[spoolman]` section in `moonraker.conf`
- Python 3.8 or newer

## Installation

1. Clone the repository as the user that runs Klipper (not root):

   ```bash
   cd ~
   git clone https://github.com/akmjoe/klipper-usb-nfc.git
   cd klipper-usb-nfc
   ```

2. Run the installer:

   ```bash
   ./install.sh
   ```

   The installer:
   - installs `pcscd`, the `libccid` USB reader driver and build dependencies;
   - blacklists the kernel `pn533` / `nfc` modules (see [below](#why-blacklist-the-kernel-nfc-modules));
   - creates a Python virtualenv in `./venv` and installs `requirements.txt`;
   - creates `nfc-spoolman.env` from the example;
   - installs and starts the `nfc-spoolman` systemd service;
   - adds `nfc-spoolman` to `~/printer_data/moonraker.asvc`, if that file exists, so Moonraker is allowed to restart the service.

3. Plug in the reader and check that Linux can see it:

   ```bash
   pcsc_scan
   ```

   Press Ctrl+C to exit once you see the reader listed.

4. Look at what is stored on your tags:

   ```bash
   sudo systemctl stop nfc-spoolman
   ~/klipper-usb-nfc/venv/bin/python ~/klipper-usb-nfc/nfc_spoolman.py --dump
   # tap tags, then press Ctrl+C
   sudo systemctl start nfc-spoolman
   ```

   - **If the output shows a Spoolman link or a `spool_id`**, the tags already work. Skip to step 6.
   - **Otherwise**, note each tag's `UID` and continue with step 5.

5. Map tag UIDs to spools in Spoolman:
   1. In Spoolman go to **Settings → Extra Fields → Spool** and add a **Text** field with the key `nfc_uid`.
   2. Edit each spool and paste its tag UID into that field, for example `04A1B2C3D4E580`. Colons and spaces are ignored, and upper or lower case both work.

6. Tap a tag. The Klipper console should show `NFC: Active spool set to #<id>`.

### Manual installation

If you would rather not run `install.sh`:

```bash
sudo apt install pcscd libccid pcsc-tools python3-venv python3-dev swig libpcsclite-dev
sudo cp blacklist-nfc.conf /etc/modprobe.d/
sudo modprobe -r pn533_usb pn533 nfc; sudo systemctl restart pcscd

python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp nfc-spoolman.env.example nfc-spoolman.env

sed -e "s|%USER%|$USER|g" -e "s|%DIR%|$PWD|g" nfc-spoolman.service \
  | sudo tee /etc/systemd/system/nfc-spoolman.service
sudo systemctl daemon-reload
sudo systemctl enable --now nfc-spoolman
```

## Configuration

Options go in `nfc-spoolman.env` in the repository folder:

```bash
NFC_SPOOLMAN_ARGS="--moonraker http://localhost:7125 --spoolman http://localhost:7912"
```

Restart the service after changing it: `sudo systemctl restart nfc-spoolman`.

| Option | Default | Description |
|--------|---------|-------------|
| `--moonraker URL` | `http://localhost:7125` | Moonraker address |
| `--spoolman URL` | `http://localhost:7912` | Spoolman address. Used only for UID lookups. |
| `--api-key KEY` | none | Moonraker API key. Needed only if localhost is not in Moonraker's `trusted_clients`. |
| `--uid-field NAME` | `nfc_uid` | Spoolman spool extra field that holds the tag UID |
| `--reader TEXT` | first reader | Use the reader whose name contains this text |
| `--keep-buzzer` | off | Don't silence the ACR122U beep. The beep is useful as tap feedback. |
| `--dump` | off | Print tag contents only; don't change anything |
| `-v`, `--verbose` | off | Debug logging |

## Moonraker update manager (optional)

To get updates through Mainsail or Fluidd, add this to `moonraker.conf` and restart Moonraker:

```ini
[update_manager klipper-usb-nfc]
type: git_repo
path: ~/klipper-usb-nfc
origin: https://github.com/akmjoe/klipper-usb-nfc.git
primary_branch: master
virtualenv: ~/klipper-usb-nfc/venv
requirements: requirements.txt
managed_services: nfc-spoolman
```

## Troubleshooting

**Check the logs**

```bash
journalctl -u nfc-spoolman -f
```

**The reader is not found, or `pcsc_scan` shows no reader**
- Check that the kernel NFC modules are not loaded: `lsmod | grep pn533` should print nothing. If it does, run `sudo modprobe -r pn533_usb pn533 nfc` or reboot.
- Run `sudo systemctl restart pcscd`, then replug the reader.

**"Unknown tag …" in the console**
The tag has no spool ID on it and its UID isn't in any spool's `nfc_uid` field. Add the UID shown in the message to the right spool in Spoolman.

**HTTP 401 or 403 errors in the log**
Moonraker is not trusting localhost. Either add `127.0.0.1` under `trusted_clients` in `moonraker.conf`, or pass `--api-key`.

**Tapping during a print**
This changes the active spool, which is useful after a runout swap. From that point on, filament usage is recorded against the new spool.

### Why blacklist the kernel NFC modules?

Linux ships a native NFC driver (`pn533_usb`) that claims the ACR122U as soon as it is plugged in. While that driver holds the reader, `pcscd`, which this project uses, cannot open it. Blacklisting the modules leaves the reader free for `pcscd`. This doesn't affect anything else unless you use the kernel NFC stack, for example `neard`.

## Files

| File | Purpose |
|------|---------|
| `nfc_spoolman.py` | The reader service |
| `install.sh` | Installer |
| `nfc-spoolman.service` | systemd unit template (`install.sh` fills in the user and path) |
| `nfc-spoolman.env.example` | Example options file |
| `blacklist-nfc.conf` | Kernel module blacklist |
| `requirements.txt` | Python dependencies |

## Authors

* **Joe Rothrock** - *Initial work* - [akmjoe](https://github.com/akmjoe)

## License

This project is licensed under the GPL v3 License. See the [LICENSE](LICENSE) file for details.
