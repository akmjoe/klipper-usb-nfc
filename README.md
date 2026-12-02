# klipper-usb-nfc

Tap an NFC tag on a USB reader to set the active [Spoolman](https://github.com/Donkie/Spoolman) spool in Klipper.

This is for printers where the Klipper host has no free SPI or I2C pins: the reader plugs in over USB. A small Python service watches the reader, works out which spool the tag belongs to, and sets it as the active spool through [Moonraker](https://github.com/Arksine/moonraker). Spool usage is then tracked exactly as if you had picked the spool in Mainsail or Fluidd.

## Hardware

Pick one reader:

| Reader | Rough cost | Notes |
|--------|-----------|-------|
| **ACR122U** USB NFC reader (or a clone) | $15–45 | Plug and play: a standard USB smart-card reader with no wiring. The ACR1252U also works. |
| **PN532 module + USB serial adapter** | $8–12 | The cheapest option. Needs 4 wires; see [PN532 wiring](#pn532-wiring). |

You also need **NTAG213 / 215 / 216** tags (stickers or coins). NTAG213 (144 bytes) is plenty.

Avoid cheap "13.56MHz USB RFID readers" that act as a keyboard, and anything marked 125kHz, which can't read NTAG tags.

### PN532 wiring

**Parts**
- A PN532 module. The common red "PN532 NFC RFID Module V3" with DIP switches is fine.
- A USB serial adapter with a **CP2102** or **CH340** chip. A CP2102 is preferred, because each one has a serial number that lets the system name it reliably.
- 4 female-to-female jumper wires.

**1. Set the DIP switches to HSU (UART) mode: both OFF.**

| Mode | SW1 (or "1") | SW2 (or "2") |
|------|------|------|
| **HSU / UART (use this)** | **OFF** | **OFF** |
| I2C | ON | OFF |
| SPI | OFF | ON |

**2. Wire the module to the adapter.** In UART mode, the module's SDA and SCL pins act as TXD and RXD. Many boards print both names.

```
 PN532 module            USB serial adapter
 ────────────            ──────────────────
 GND          ───────────  GND
 VCC          ───────────  5V
 SDA / TXD    ───────────  RXD
 SCL / RXD    ───────────  TXD
```

- **TX and RX cross over:** the module's TXD goes to the adapter's RXD, and the module's RXD goes to the adapter's TXD.
- **Power the module from the adapter's 5V pin.** The module has its own regulator, and the antenna draws more current than most adapters' 3.3V pin can supply.
- **If the adapter has a 3.3V/5V logic jumper, set it to 3.3V.** The PN532 chip uses 3.3V logic.

**3. Place the module.** Mount it with the antenna (the printed coil) facing where you will tap tags, within about 3 cm. Keep it at least a few cm away from large metal surfaces, which shorten the read range.

**4. Plug in the adapter and find its device name:**

```bash
ls -l /dev/serial/by-id/
```

The adapter shows up as `/dev/ttyUSB0`, `/dev/ttyUSB1`, and so on. **Make sure you pick the adapter and not your printer's mainboard.** The printer's port is the one named in the `serial:` line of your Klipper config. If you're unsure, unplug the adapter, run the command again, and see which entry disappears.

## How a tag is matched to a spool

The service tries these in order and uses the first match:

1. **Spoolman link on the tag.** An NDEF URI or Text record containing `web+spoolman:s-<id>` or `.../spool/show/<id>` (the formats Spoolman's own labels use), or just a bare spool number.
2. **JSON on the tag.** An NDEF JSON record (for example OpenSpool format) with a `spool_id` or `spoolman_id` key.
3. **Spoolman's tag links (Spoolman 0.27 or newer).** The tag's serial number (UID) is looked up in Spoolman's own tag links. This works with any tag, including blank or locked ones. Each tap is also reported to Spoolman as a scan from reader `klipper-<hostname>`, so a Spoolman browser window paired with that reader sees it.
4. **A spool extra field holding the UID** (default name `nfc_uid`). This is for Spoolman versions older than 0.27.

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

2. Plug in the reader, then run the installer for your reader type.

   **ACR122U / other PC/SC reader:**

```bash
./install.sh
```

   **PN532:** give the adapter's device name from [PN532 wiring](#pn532-wiring), step 4:

```bash
./install.sh --pn532 /dev/ttyUSB1
```

   The installer:
   - installs the needed system packages, and creates a Python virtualenv in `./venv` with the packages from `requirements.txt`;
   - **ACR122U:** installs `pcscd` and the `libccid` reader driver, and blacklists the kernel `pn533` / `nfc` modules (see [below](#why-blacklist-the-kernel-nfc-modules));
   - **PN532:** adds your user to the `dialout` group, and creates a udev rule so the adapter always appears as `/dev/nfc-pn532`, even if the `ttyUSB` numbers change after a reboot;
   - creates `nfc-spoolman.env` with the right options for your reader;
   - installs and starts the `nfc-spoolman` systemd service;
   - adds `nfc-spoolman` to `~/printer_data/moonraker.asvc`, if that file exists, so Moonraker is allowed to restart the service;
   - links `nfc_spoolman.cfg` into `~/printer_data/config`, for the [tag linking macros](#linking-tags-to-spools).

3. Check that the reader was found:

   ```bash
   journalctl -u nfc-spoolman -n 20
   ```

   You should see a `Using reader: ...` line. For an ACR122U, you can also run `pcsc_scan`.

4. Look at what is stored on your tags:

```bash
sudo systemctl stop nfc-spoolman
source ~/klipper-usb-nfc/nfc-spoolman.env
~/klipper-usb-nfc/venv/bin/python ~/klipper-usb-nfc/nfc_spoolman.py $NFC_SPOOLMAN_ARGS --dump
# tap tags, then press Ctrl+C
sudo systemctl start nfc-spoolman
```

   With a PN532, log out and back in first, so your new `dialout` group membership applies.

   - **If the output shows a Spoolman link or a `spool_id`**, the tags already work. Skip to step 6.
   - **Otherwise**, continue with step 5 to link each tag to its spool.

5. Link each tag to its spool. See [Linking tags to spools](#linking-tags-to-spools).

6. Tap a tag. The Klipper console should show `NFC: Active spool set to #<id>`.

## Linking tags to spools

Tags that already store a spool ID need no linking. Any other tag is identified by its serial number (UID), which has to be linked to a spool once.

**From Klipper (recommended).** The installer puts `nfc_spoolman.cfg` in your Klipper config folder. Add this line to `printer.cfg` and restart Klipper:

```ini
[include nfc_spoolman.cfg]
```

Then, from the console or the macro buttons in Mainsail or Fluidd:

| Command | What it does |
|---------|--------------|
| `NFC_LINK_SPOOL` | Links the next tapped tag to the active spool |
| `NFC_LINK_SPOOL SPOOL=12` | Links the next tapped tag to spool 12 and makes it the active spool |
| `NFC_LINK_SPOOL COUNT=2` | Links the next two tapped tags to the same spool, for spools with a tag on each side |
| `NFC_LINK_SPOOL TIMEOUT=120` | Waits up to 120 seconds for each tap (default 60) |
| `NFC_LINK_CANCEL` | Stops waiting |

The service must be running. On Spoolman 0.27 or newer the tag is linked with Spoolman's tag links. On older versions, or with `--no-tag-api`, the UID is added to the spool's `nfc_uid` extra field, which has to exist first (see the extra field steps below). A tag already linked to a different spool is refused, and that cancels the rest of the linking. Tapping a tag that is already linked to the chosen spool doesn't count towards `COUNT`. You can combine the options, for example `NFC_LINK_SPOOL SPOOL=12 COUNT=2`.

**From the command line.** Run this with the spool's ID from Spoolman, then tap the tag:

```bash
sudo systemctl stop nfc-spoolman
source ~/klipper-usb-nfc/nfc-spoolman.env
~/klipper-usb-nfc/venv/bin/python ~/klipper-usb-nfc/nfc_spoolman.py $NFC_SPOOLMAN_ARGS --link 12
sudo systemctl start nfc-spoolman
```

This links the tag in Spoolman, makes spool 12 the active spool, and exits. The link is stored in Spoolman itself, so it also shows on the spool in Spoolman's web UI, and any other reader or client using Spoolman's tag links recognises the tag too.

You can also link tags from Spoolman's web UI. Pair the browser with reader `klipper-<hostname>`, the name the service reports taps under, and tap the tag while the service is running.

**Older Spoolman: edit the extra field by hand.**
1. In Spoolman go to **Settings → Extra Fields → Spool** and add a **Text** field with the key `nfc_uid`.
2. Tap the tag. The console shows `Unknown tag <UID>`.
3. Edit the spool and paste that UID into the `nfc_uid` field, for example `04A1B2C3D4E580`. To use several tags on one spool, separate the UIDs with commas, for example `04A1B2C3D4E580, 04F6A7B8C9D0E1`. Commas, semicolons or new lines can separate UIDs, and a JSON list like `["04A1B2C3D4E580", "04F6A7B8C9D0E1"]` works too. Colons, spaces and dashes inside a UID are ignored, and upper or lower case both work. If the UIDs are already in a field with a different key, point the service at it with [`--uid-field`](#configuration) instead.

Tags already set up through the `nfc_uid` field keep working after you upgrade Spoolman, so there's no need to relink them.

### Manual installation

If you would rather not run `install.sh`:

```bash
sudo apt install python3-venv python3-dev swig libpcsclite-dev
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp nfc-spoolman.env.example nfc-spoolman.env   # edit for your reader

sed -e "s|%USER%|$USER|g" -e "s|%DIR%|$PWD|g" nfc-spoolman.service \
  | sudo tee /etc/systemd/system/nfc-spoolman.service
sudo systemctl daemon-reload
sudo systemctl enable --now nfc-spoolman
```

**ACR122U**, in addition:

```bash
sudo apt install pcscd libccid pcsc-tools
sudo cp blacklist-nfc.conf /etc/modprobe.d/
sudo modprobe -r pn533_usb pn533 nfc; sudo systemctl restart pcscd
```

**PN532**, in addition:

1. Add your user to the serial port group:

   ```bash
   sudo usermod -aG dialout $USER
   ```

2. Find the adapter's details:

   ```bash
   udevadm info -q property -n /dev/ttyUSB1 | grep -E 'ID_(VENDOR_ID|MODEL_ID|SERIAL_SHORT|PATH)='
   ```

3. Create `/etc/udev/rules.d/99-nfc-pn532.rules` containing **one** of these lines.

   If the adapter has an `ID_SERIAL_SHORT`, match it by serial number:

   ```
   SUBSYSTEM=="tty", ENV{ID_VENDOR_ID}=="10c4", ENV{ID_MODEL_ID}=="ea60", ENV{ID_SERIAL_SHORT}=="0001", SYMLINK+="nfc-pn532", GROUP="dialout", MODE="0660", ENV{ID_MM_DEVICE_IGNORE}="1"
   ```

   If it has no serial number (most CH340 adapters), match it by USB port:

   ```
   SUBSYSTEM=="tty", ENV{ID_PATH}=="pci-0000:00:14.0-usb-0:2:1.0", SYMLINK+="nfc-pn532", GROUP="dialout", MODE="0660", ENV{ID_MM_DEVICE_IGNORE}="1"
   ```

   Replace the values with the ones from step 2.

4. Reload the rules:

   ```bash
   sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=tty
   ```

## Configuration

Options go in `nfc-spoolman.env` in the repository folder. Restart the service after changing it: `sudo systemctl restart nfc-spoolman`.

```bash
# ACR122U
NFC_SPOOLMAN_ARGS="--moonraker http://localhost:7125 --spoolman http://localhost:7912"
# PN532
NFC_SPOOLMAN_ARGS="--backend pn532 --device tty:nfc-pn532:pn532 --moonraker http://localhost:7125 --spoolman http://localhost:7912"
```

| Option | Default | Description |
|--------|---------|-------------|
| `--backend pcsc\|pn532` | `pcsc` | Reader type |
| `--device PATH` | `tty:nfc-pn532:pn532` | **PN532 only.** Serial device as `tty:<name in /dev>:pn532`, for example `tty:USB0:pn532` for `/dev/ttyUSB0`. |
| `--reader TEXT` | first reader | **ACR122U only.** Use the reader whose name contains this text. |
| `--keep-buzzer` | off | **ACR122U only.** Don't silence the beep. The beep is useful as tap feedback. |
| `--moonraker URL` | `http://localhost:7125` | Moonraker address |
| `--spoolman URL` | `http://localhost:7912` | Spoolman address. Used for UID lookups and linking. |
| `--api-key KEY` | none | Moonraker API key. Needed only if localhost is not in Moonraker's `trusted_clients`. |
| `--reader-id ID` | `klipper-<hostname>` | Reader name reported to Spoolman with each tap |
| `--no-tag-api` | off | Don't use Spoolman's tag links |
| `--uid-field NAME` | `nfc_uid` | Key of the Spoolman spool extra field that holds the tag UIDs, for example `--uid-field card_uids` if another tool already stores them there. Use `--uid-field ""` to turn it off. |
| `--dump` | off | Print tag contents only; don't change anything |
| `--link SPOOL_ID` | none | Link the next tapped tag to this spool, select the spool, and exit. Uses the `--uid-field` extra field on Spoolman older than 0.27. |
| `-v`, `--verbose` | off | Debug logging |

## Reacting to taps (sounds, LEDs)

After each tap, the service runs one of these macros from `nfc_spoolman.cfg`:

| Macro | When |
|-------|------|
| `_NFC_SPOOL_SET SPOOL=<id> UID=<uid> LINKED=0\|1` | A tap set the active spool. `LINKED=1` when the tag was newly linked with `NFC_LINK_SPOOL`. |
| `_NFC_UNKNOWN_TAG UID=<uid>` | The tag isn't linked to any spool. |
| `_NFC_ERROR UID=<uid>` | The tap failed: linking was refused, or Spoolman or Moonraker returned an error. The console shows why. |

They do nothing by default. To use one, define the same section again in `printer.cfg`, **below** the `[include nfc_spoolman.cfg]` line. The later definition replaces the empty one.

A tag for the spool that is already active is ignored: no console message and no hook. That way a reader left next to the spool during a print, which can read the same tag over and over, doesn't beep each time.

These hooks run only for NFC taps. Picking a spool in Mainsail, Fluidd or Spoolman doesn't call them.

### Example: a beep on each tap

This plays tones through the Klipper host's sound card with `nfc_tone.py`: a high beep when the spool is set, a rising chirp when a tag is newly linked, a low tone for an unknown tag, and three short low beeps for an error. It needs the [`gcode_shell_command`](https://github.com/dw-0/kiauh/blob/master/docs/gcode_shell_command.md) extension (install it with KIAUH), `alsa-utils`, and a speaker on the host's audio output.

1. Install the tools, and let the Klipper user use the sound card:

   ```bash
   sudo apt install alsa-utils
   sudo usermod -aG audio $USER
   sudo systemctl restart klipper
   ```

2. Find the sound card's name and the output device:

   ```bash
   aplay -l
   ```

   For example, `card 1: PCH [...], device 0: ALC233 Analog` is `plughw:PCH,0`. Use the name, not the number: card numbers can change between boots, for example when a USB webcam is plugged in.

3. Check that you hear a beep, and unmute the output if you don't:

   ```bash
   ~/klipper-usb-nfc/nfc_tone.py --device plughw:PCH,0 1500
   amixer -c PCH sset Master 80% unmute
   sudo alsactl store   # keep the volume after a reboot
   ```

   Each tone is `FREQUENCY` or `FREQUENCY:MILLISECONDS` (150 ms if left out), and several tones play one after the other. Run `nfc_tone.py --help` for details.

4. Add this to `printer.cfg` below `[include nfc_spoolman.cfg]`, using your device from step 2:

   ```ini
   [gcode_shell_command nfc_tone]
   # Runs in the background so a tap during a print doesn't pause the printer
   command: sh -c '~/klipper-usb-nfc/nfc_tone.py --device plughw:PCH,0 "$@" >/dev/null 2>&1 &' nfc_tone
   timeout: 2

   [gcode_macro _NFC_SPOOL_SET]
   gcode:
     {% if params.LINKED|default(0)|int %}
       RUN_SHELL_COMMAND CMD=nfc_tone PARAMS="1200:100 1800"
     {% else %}
       RUN_SHELL_COMMAND CMD=nfc_tone PARAMS=1500
     {% endif %}

   [gcode_macro _NFC_UNKNOWN_TAG]
   gcode:
     RUN_SHELL_COMMAND CMD=nfc_tone PARAMS=400:300

   [gcode_macro _NFC_ERROR]
   gcode:
     RUN_SHELL_COMMAND CMD=nfc_tone PARAMS="300:120 300:120 300:120"
   ```

5. Restart Klipper and tap a tag.

A printer that has a beeper on the mainboard with an `M300` macro can call that instead, for example `M300 S1500 P200`. That beeper sits in the print's move queue, so during a print the beep comes after the moves already queued.

## Moonraker update manager (optional)

To get updates through Mainsail or Fluidd, add this to `moonraker.conf` and restart Moonraker:

```ini
[update_manager nfc-spoolman]
type: git_repo
path: ~/klipper-usb-nfc
origin: https://github.com/akmjoe/klipper-usb-nfc.git
primary_branch: master
virtualenv: ~/klipper-usb-nfc/venv
requirements: requirements.txt
managed_services: nfc-spoolman
```

The section name must match the service name (`nfc-spoolman`); Moonraker only lets `managed_services` name the section's own service, `klipper` or `moonraker`.

## Troubleshooting

**Check the logs**

```bash
journalctl -u nfc-spoolman -f
```

Add `-v` to `NFC_SPOOLMAN_ARGS` for debug output.

**"Unknown tag …" in the console**
The tag has no spool ID on it and isn't linked to a spool. Link it as described in [Linking tags to spools](#linking-tags-to-spools).

**"Tag … is linked to filament #N in Spoolman, not to a spool"**
In Spoolman, the tag identifies a filament type rather than a specific spool. Link it to a spool instead.

**"tag … is already linked to spool #N" when using `--link`**
Each tag can only be linked to one spool. Remove the old link on that spool in Spoolman first.

**HTTP 401 or 403 errors in the log**
Moonraker is not trusting localhost. Either add `127.0.0.1` under `trusted_clients` in `moonraker.conf`, or pass `--api-key`.

**Tapping during a print**
This changes the active spool, which is useful after a runout swap. From that point on, filament usage is recorded against the new spool. Tapping the tag of the spool that is already active does nothing.

### ACR122U

**The reader is not found, or `pcsc_scan` shows no reader**
- Check that the kernel NFC modules are not loaded: `lsmod | grep pn533` should print nothing. If it does, run `sudo modprobe -r pn533_usb pn533 nfc` or reboot.
- Run `sudo systemctl restart pcscd`, then replug the reader.

#### Why blacklist the kernel NFC modules?

Linux ships a native NFC driver (`pn533_usb`) that claims the ACR122U as soon as it is plugged in. While that driver holds the reader, `pcscd` cannot open it. Blacklisting the modules leaves the reader free for `pcscd`. This doesn't affect anything else unless you use the kernel NFC stack, for example `neard`.

### PN532

**"PN532 not found at tty:nfc-pn532:pn532"**
- Run `ls -l /dev/nfc-pn532`. If it doesn't exist, the udev rule didn't match. Run `cat /etc/udev/rules.d/99-nfc-pn532.rules` and compare it with `udevadm info -q property -n /dev/ttyUSB1`. If the rule matches by USB port, the adapter must stay in the same port.
- Check the DIP switches: both must be OFF for UART mode. Unplug the adapter, change the switches, and plug it back in, because the module only reads them at power-up.
- Check the wiring: TX and RX must be crossed, and VCC must be on 5V.
- Test against the raw device to rule out the udev rule: `--device tty:USB1:pn532`.

**A CH340 adapter disappears right after plugging in (Ubuntu)**
The `brltty` braille-display service claims CH340 adapters. Check with `sudo dmesg | grep -i brltty`. If it shows up, remove it with `sudo apt remove brltty`.

**Permission denied on the serial port**
Your user isn't in the `dialout` group yet. Run `sudo usermod -aG dialout $USER`, then log out and back in. The service picks up the group on restart.

**Tags read only at very short range**
Check that the antenna side faces the tag and that the module isn't mounted against metal. The 5V supply also matters: a weak USB port can reduce the range.

## Files

| File | Purpose |
|------|---------|
| `nfc_spoolman.py` | The reader service |
| `nfc_spoolman.cfg` | Klipper macros for linking tags (`NFC_LINK_SPOOL`, `NFC_LINK_CANCEL`) and the [tap hooks](#reacting-to-taps-sounds-leds) |
| `nfc_tone.py` | Plays tones through the host's sound card, for the [beep example](#example-a-beep-on-each-tap) |
| `install.sh` | Installer (`--pn532 <device>` for a PN532) |
| `nfc-spoolman.service` | systemd unit template (`install.sh` fills in the user and path) |
| `nfc-spoolman.env.example` | Example options file |
| `blacklist-nfc.conf` | Kernel module blacklist (ACR122U only) |
| `requirements.txt` | Python dependencies |

## Authors

* **Joe Rothrock** - *Initial work* - [akmjoe](https://github.com/akmjoe)

## License

This project is licensed under the GPL v3 License. See the [LICENSE](LICENSE) file for details.
