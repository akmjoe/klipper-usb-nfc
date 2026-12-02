#!/usr/bin/env python3
"""
NFC -> Spoolman -> Klipper bridge.

Reads NTAG21x tags on a USB NFC reader, works out the Spoolman spool ID, and
sets it as the active spool through Moonraker.

Supported readers (--backend):
  pcsc   PC/SC USB readers such as the ACR122U / ACR1252U (default)
  pn532  PN532 module on a USB serial adapter, in UART/HSU mode

Ways a spool ID is found, in this order:
  1. NDEF URI/Text record containing "web+spoolman:s-<id>" or ".../spool/show/<id>"
     (the formats Spoolman's own labels use), or a bare number.
  2. NDEF JSON record (e.g. OpenSpool) with a "spool_id" / "spoolman_id" key.
  3. Spoolman's own tag links (Spoolman 0.27+), looked up by tag UID.
  4. Tag UID matched against a Spoolman spool extra field (default: "nfc_uid").

Run with --dump to print what is on a tag without changing anything, or with
--link SPOOL_ID to link the next tapped tag to that spool in Spoolman. While the
service runs, the NFC_LINK_SPOOL Klipper macro (nfc_spoolman.cfg) does the same.

Links use Spoolman's tag API (0.27+). On older versions, or with --no-tag-api,
the UID is added to the spool's UID extra field instead.
"""
import argparse
import json
import logging
import re
import signal
import socket
import threading
import time

import ndef
import requests

log = logging.getLogger("nfc-spoolman")

SPOOLMAN_RE = re.compile(r"(?:web\+spoolman:s-|/spool/show/)(\d+)", re.I)
stop = threading.Event()


# --------------------------------------------------------------------------
# Tag contents -> spool ID
# --------------------------------------------------------------------------

def decode_records(raw):
    if not raw:
        return []
    try:
        return list(ndef.message_decoder(raw, errors="relax"))
    except Exception as e:
        log.warning("Could not decode NDEF: %s", e)
        return []


def spool_id_from_records(records):
    for rec in records:
        text = None
        if isinstance(rec, ndef.UriRecord):
            text = rec.iri
        elif isinstance(rec, ndef.TextRecord):
            text = rec.text
        elif "json" in rec.type:
            try:
                obj = json.loads(rec.data)
            except ValueError:
                continue
            for key in ("spool_id", "spoolman_id"):
                if str(obj.get(key, "")).isdigit():
                    return int(obj[key])
            continue
        if text:
            m = SPOOLMAN_RE.search(text)
            if m:
                return int(m.group(1))
            if text.strip().isdigit():
                return int(text.strip())
    return None


def spool_id_from_uid(args, uid):
    r = requests.get(f"{args.spoolman}/api/v1/spool", timeout=5)
    r.raise_for_status()
    with_field = 0
    for spool in r.json():
        val = (spool.get("extra") or {}).get(args.uid_field)
        if not val:
            continue
        with_field += 1
        uids = _uid_list(val)
        log.debug("Spool #%s %s=%r -> %s", spool["id"], args.uid_field, val, sorted(uids))
        if uid in uids:
            return spool["id"]
    if not with_field:
        log.warning("No spool has a value in extra field '%s' - check --uid-field "
                    "matches the field key in Spoolman", args.uid_field)
    return None


UID_SEPARATORS = re.compile(r"[,;\n]")
NOT_HEX = re.compile(r"[^0-9A-F]")


def _uid_list(val):
    """Normalise an extra-field value holding one or more UIDs.

    Accepts "04:AB,05CD", "04 AB; 05-CD", '["04AB", "05CD"]' and the same
    JSON-encoded the way Spoolman stores extra values.
    """
    for _ in range(2):  # Spoolman's JSON encoding, then a JSON list typed into a text field
        if not isinstance(val, str):
            break
        try:
            val = json.loads(val)
        except ValueError:
            break
    items = val if isinstance(val, list) else UID_SEPARATORS.split(str(val))
    uids = set()
    for item in items:
        item = str(item).strip().upper()
        if item.startswith("0X"):
            item = item[2:]
        item = NOT_HEX.sub("", item)
        if item:
            uids.add(item)
    return uids


def _missing_route(r):
    """True if Spoolman doesn't know the endpoint at all (older version)."""
    if r.status_code not in (404, 405):
        return False
    try:
        return r.json().get("detail") in ("Not Found", "Method Not Allowed")
    except ValueError:
        return True


def spoolman_tag_scan(args, uid):
    """Look a UID up with Spoolman's tag API (0.27+).

    Returns the scan result, or None if this Spoolman version has no tag API.
    Reporting the scan also lets a Spoolman browser window paired with this
    reader (--reader-id) see the tap.
    """
    r = requests.post(f"{args.spoolman}/api/v1/tag/scan",
                      json={"uid": uid, "reader_id": args.reader_id, "name": "Klipper"},
                      timeout=5)
    if _missing_route(r):
        return None
    r.raise_for_status()
    return r.json()


def spoolman_link_tag(args, spool_id, uid):
    """Link a tag UID to a spool with Spoolman's tag API (0.27+).

    Returns "linked", "already" if it was already linked to this spool, or
    None if this Spoolman version has no tag API.
    """
    r = requests.post(f"{args.spoolman}/api/v1/spool/{spool_id}/tag",
                      json={"uid": uid}, timeout=5)
    if _missing_route(r):
        return None
    if r.status_code == 409:
        body = r.json()
        if str(body.get("spool_id")) == str(spool_id):
            return "already"
        other = body.get("spool_id") or body.get("filament_id")
        raise RuntimeError(f"tag {uid} is already linked to "
                           + (f"spool #{other}" if body.get("spool_id") else
                              f"filament #{other}" if other else "something else"))
    if r.status_code == 404:
        raise RuntimeError(f"spool #{spool_id} does not exist in Spoolman")
    r.raise_for_status()
    return "linked"


def spoolman_add_uid_field(args, spool_id, uid):
    """Add a UID to the spool's comma-separated UID extra field.

    Returns "linked", or "already" if the UID was already in the field.
    """
    r = requests.get(f"{args.spoolman}/api/v1/spool/{spool_id}", timeout=5)
    if r.status_code == 404:
        raise RuntimeError(f"spool #{spool_id} does not exist in Spoolman")
    r.raise_for_status()
    extra = r.json().get("extra") or {}
    try:
        current = json.loads(extra.get(args.uid_field) or '""')
    except ValueError:
        current = extra.get(args.uid_field)
    if uid in _uid_list(current):
        return "already"
    other = spool_id_from_uid(args, uid)
    if other is not None:
        raise RuntimeError(f"tag {uid} is already in spool #{other}'s '{args.uid_field}' field")
    try:
        as_list = json.loads(current) if isinstance(current, str) else current
    except ValueError:
        as_list = None
    if isinstance(as_list, list):  # keep a JSON list typed into the field as a list
        value = json.dumps([str(s) for s in as_list] + [uid])
    else:
        items = [s.strip() for s in UID_SEPARATORS.split(str(current or ""))]
        value = ", ".join([s for s in items if s] + [uid])
    # Spoolman replaces the whole extra dict on PATCH, so send every field back
    extra[args.uid_field] = json.dumps(value)
    r = requests.patch(f"{args.spoolman}/api/v1/spool/{spool_id}",
                       json={"extra": extra}, timeout=5)
    if r.status_code == 400:
        raise RuntimeError(f"Spoolman rejected the update - is '{args.uid_field}' set up as a "
                           f"Text extra field for spools? ({r.text})")
    r.raise_for_status()
    return "linked"


def link_tag(args, spool_id, uid):
    """Link a tag to a spool, then make that spool the active one.

    Returns False if the tag was already linked to this spool.
    """
    result = None if args.no_tag_api else spoolman_link_tag(args, spool_id, uid)
    if result is None:
        if not args.uid_field:
            raise RuntimeError("this Spoolman version cannot link tags - update to 0.27 "
                               "or newer, or turn the UID extra field back on")
        result = spoolman_add_uid_field(args, spool_id, uid)
    if result == "already":
        notify(args, f"Tag {uid} is already linked to spool #{spool_id}")
    else:
        notify(args, f"Tag {uid} linked to spool #{spool_id}")
    moonraker_post(args, "/server/spoolman/spool_id", {"spool_id": spool_id})
    notify(args, f"Active spool set to #{spool_id}")
    linked = result == "linked"
    event(args, "SPOOL_SET", spool=spool_id, uid=uid, linked=int(linked))
    return linked


# --------------------------------------------------------------------------
# Moonraker
# --------------------------------------------------------------------------

def moonraker_post(args, path, payload):
    headers = {"X-Api-Key": args.api_key} if args.api_key else {}
    r = requests.post(f"{args.moonraker}{path}", json=payload,
                      headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()


def moonraker_get(args, path, params=None):
    headers = {"X-Api-Key": args.api_key} if args.api_key else {}
    r = requests.get(f"{args.moonraker}{path}", params=params,
                     headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()


LINK_MACRO = "gcode_macro NFC_LINK_SPOOL"


def pending_link(args):
    """(spool ID, tags left) NFC_LINK_SPOOL is waiting for, or None.

    A spool ID of 0 means the active spool.
    """
    try:
        status = moonraker_get(args, "/printer/objects/query",
                               {LINK_MACRO: "pending,remaining"})["result"]["status"]
    except Exception as e:
        log.debug("Could not read %s: %s", LINK_MACRO, e)
        return None
    macro = status.get(LINK_MACRO, {})  # absent if the macro isn't installed
    pending, remaining = macro.get("pending", -1), macro.get("remaining", 1)
    if not isinstance(pending, int) or pending < 0:
        return None
    return pending, max(remaining if isinstance(remaining, int) else 1, 1)


def active_spool(args):
    return moonraker_get(args, "/server/spoolman/spool_id")["result"].get("spool_id")


def notify(args, msg):
    log.info(msg)
    msg = msg.replace('"', "'")  # a double quote would end RESPOND's MSG early
    try:
        moonraker_post(args, "/printer/gcode/script",
                       {"script": f'RESPOND PREFIX="NFC" MSG="{msg}"'})
    except Exception as e:
        log.debug("RESPOND failed: %s", e)


def gcode(args, script):
    moonraker_post(args, "/printer/gcode/script", {"script": script})


def event(args, name, **params):
    """Run the _NFC_<NAME> macro, if the printer config defines it.

    These hooks let the printer react to a tap (a sound, LEDs, a display
    message). Checking first keeps a printer without nfc_spoolman.cfg from
    showing "Unknown command" on every tap.
    """
    macro = f"_NFC_{name}"
    try:
        objects = moonraker_get(args, "/printer/objects/list")["result"]["objects"]
        if f"gcode_macro {macro}" not in objects:
            return
        gcode(args, " ".join([macro] + [f"{k.upper()}={v}" for k, v in params.items()]))
    except Exception as e:
        log.debug("%s failed: %s", macro, e)


def link_pending(args, uid, spool_id, remaining):
    """Link a tag for NFC_LINK_SPOOL, then wait for the next one or finish."""
    try:
        spool_id = spool_id or active_spool(args)
        if not spool_id:
            raise RuntimeError("no active spool - run NFC_LINK_SPOOL SPOOL=<id>")
        if link_tag(args, spool_id, uid):
            remaining -= 1
        if remaining > 0:
            # Pin the spool ID so later tags go to the same spool
            gcode(args, f"_NFC_LINK_NEXT SPOOL={spool_id} REMAINING={remaining}")
        else:
            gcode(args, "NFC_LINK_CANCEL QUIET=1")
    except Exception as e:
        # Stop waiting, so a failed link doesn't capture the next tap too
        try:
            gcode(args, "NFC_LINK_CANCEL QUIET=1")
        except Exception:
            pass
        notify(args, f"Linking tag {uid} failed, linking cancelled: {e}")
        event(args, "ERROR", uid=uid)


def handle_tag(args, uid, ndef_bytes):
    """Called once per tag tap with the UID (hex) and raw NDEF message bytes."""
    try:
        records = decode_records(ndef_bytes)
        if args.dump:
            print(f"UID: {uid}")
            for rec in records:
                print(f"  {rec!r}")
            if not records:
                print("  (no NDEF records)")
            return

        if args.link is not None:
            try:
                link_tag(args, args.link, uid)
            finally:
                stop.set()  # one tag per --link run, whether or not it worked
            return

        pending = pending_link(args)
        if pending is not None:
            link_pending(args, uid, *pending)
            return

        spool_id = spool_id_from_records(records)

        tag_api = False
        if not args.no_tag_api:
            try:
                result = spoolman_tag_scan(args, uid)
            except Exception as e:
                # Still try the UID extra field below
                log.warning("Spoolman tag lookup for %s failed: %s", uid, e)
                result = None
            tag_api = result is not None
            if result and spool_id is None:
                spool_id = result.get("matched_spool_id")
                if spool_id is None and result.get("matched_filament_id"):
                    notify(args, f"Tag {uid} is linked to filament "
                                 f"#{result['matched_filament_id']} in Spoolman, not to a spool")
                    event(args, "ERROR", uid=uid)
                    return

        if spool_id is None and args.uid_field:
            spool_id = spool_id_from_uid(args, uid)

        if spool_id is None:
            if tag_api:
                notify(args, f"Unknown tag {uid} - run NFC_LINK_SPOOL and tap it again, "
                             f"or link it in Spoolman")
            else:
                notify(args, f"Unknown tag {uid} - run NFC_LINK_SPOOL and tap it again, "
                             f"or set extra field '{args.uid_field}' in Spoolman")
            event(args, "UNKNOWN_TAG", uid=uid)
            return

        # A reader left next to the spool sees the same tag again and again;
        # stay quiet unless the active spool would actually change.
        try:
            current = active_spool(args)
        except Exception as e:
            log.debug("Could not read the active spool: %s", e)
            current = None
        if current is not None and int(current) == int(spool_id):
            log.info("Tag %s: spool #%s is already active", uid, spool_id)
            return

        moonraker_post(args, "/server/spoolman/spool_id", {"spool_id": spool_id})
        notify(args, f"Active spool set to #{spool_id}")
        event(args, "SPOOL_SET", spool=spool_id, uid=uid, linked=0)
    except Exception as e:
        log.error("Handling tag %s failed: %s", uid, e)
        event(args, "ERROR", uid=uid)


# --------------------------------------------------------------------------
# Backend: PC/SC readers (ACR122U, ACR1252U, ...)
# --------------------------------------------------------------------------

APDU_GET_UID = [0xFF, 0xCA, 0x00, 0x00, 0x00]
APDU_BUZZER_OFF = [0xFF, 0x00, 0x52, 0x00, 0x00]  # ACR122U only


def extract_ndef(mem):
    """Find the NDEF message TLV (type 0x03) in NTAG user memory."""
    i = 0
    while i < len(mem):
        t = mem[i]
        if t == 0x00:  # NULL TLV
            i += 1
            continue
        if t == 0xFE or i + 1 >= len(mem):  # terminator
            break
        length, hdr = mem[i + 1], 2
        if length == 0xFF:
            length, hdr = int.from_bytes(mem[i + 2:i + 4], "big"), 4
        if t == 0x03:
            return mem[i + hdr:i + hdr + length]
        i += hdr + length
    return None


def run_pcsc(args):
    from smartcard.Exceptions import CardConnectionException, NoCardException
    from smartcard.System import readers

    def apdu(conn, cmd):
        data, sw1, sw2 = conn.transmit(cmd)
        if (sw1, sw2) != (0x90, 0x00):
            raise IOError(f"APDU {bytes(cmd).hex()} failed: {sw1:02X}{sw2:02X}")
        return bytes(data)

    def read_tag(conn):
        uid = apdu(conn, APDU_GET_UID).hex().upper()
        # READ BINARY returns 16 bytes (4 pages); page 3 is the capability container
        cc = apdu(conn, [0xFF, 0xB0, 0x00, 3, 0x10])[:4]
        size = cc[2] * 8 if cc[0] == 0xE1 else 144  # NTAG213 = 144 bytes
        mem, page = b"", 4
        while len(mem) < size:
            mem += apdu(conn, [0xFF, 0xB0, 0x00, page, 0x10])
            page += 4
        return uid, extract_ndef(mem[:size])

    def pick_reader():
        for r in readers():
            if args.reader.lower() in str(r).lower():
                return r
        return None

    last_uid = None
    buzzer_done = False
    reader_logged = None
    while not stop.is_set():
        reader = pick_reader()
        if reader is None:
            if reader_logged is not False:
                log.warning("No PC/SC reader found, waiting...")
                reader_logged = False
            time.sleep(2)
            continue
        if reader_logged is not True:
            log.info("Using reader: %s", reader)
            reader_logged = True
        conn = reader.createConnection()
        try:
            conn.connect()
        except (NoCardException, CardConnectionException):
            last_uid = None  # tag removed; allow re-scanning the same one
            time.sleep(0.3)
            continue
        try:
            if not buzzer_done and not args.keep_buzzer:
                try:
                    apdu(conn, APDU_BUZZER_OFF)
                except Exception:
                    pass
                buzzer_done = True
            uid, ndef_bytes = read_tag(conn)
        except Exception as e:
            log.warning("Read failed: %s", e)
            time.sleep(0.5)
            continue
        finally:
            try:
                conn.disconnect()
            except Exception:
                pass

        if uid != last_uid:
            last_uid = uid
            handle_tag(args, uid, ndef_bytes)
        time.sleep(0.3)


# --------------------------------------------------------------------------
# Backend: PN532 over a USB serial adapter (via nfcpy)
# --------------------------------------------------------------------------

def run_pn532(args):
    import nfc

    def on_connect(tag):
        uid = bytes(tag.identifier).hex().upper()
        try:
            ndef_bytes = tag.ndef.octets if tag.ndef else b""
        except Exception as e:
            log.warning("Could not read NDEF from %s: %s", uid, e)
            ndef_bytes = b""
        handle_tag(args, uid, ndef_bytes)
        return True  # keep the tag "connected" so connect() waits for removal

    rdwr = {"on-connect": on_connect, "targets": ["106A"], "beep-on-connect": False}
    logged_missing = False
    nfc_log = logging.getLogger("nfc")
    while not stop.is_set():
        # nfcpy logs an error on every failed open; we log our own once instead
        if not args.verbose:
            nfc_log.setLevel(logging.CRITICAL)
        try:
            clf = nfc.ContactlessFrontend(args.device)
        except OSError as e:
            if not logged_missing:
                log.warning("PN532 not found at %s (%s), waiting...", args.device, e)
                logged_missing = True
            stop.wait(3)
            continue
        finally:
            nfc_log.setLevel(logging.NOTSET)
        logged_missing = False
        log.info("Using reader: %s on %s", clf.device, args.device)
        try:
            while not stop.is_set():
                # Returns True after a tag was tapped and removed, False on a
                # device error (e.g. unplugged), None when stop is set.
                if clf.connect(rdwr=rdwr, terminate=stop.is_set) is False:
                    log.warning("Reader error, reopening")
                    break
        finally:
            clf.close()
        stop.wait(1)


# --------------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--backend", choices=["pcsc", "pn532"], default="pcsc",
                   help="Reader type (default: pcsc)")
    p.add_argument("--device", default="tty:nfc-pn532:pn532",
                   help="pn532: nfcpy device path, e.g. tty:nfc-pn532:pn532 for "
                        "/dev/nfc-pn532, or tty:USB0:pn532 for /dev/ttyUSB0")
    p.add_argument("--reader", default="",
                   help="pcsc: substring of reader name (default: first reader)")
    p.add_argument("--keep-buzzer", action="store_true",
                   help="pcsc: don't silence the ACR122U beep")
    p.add_argument("--moonraker", default="http://localhost:7125")
    p.add_argument("--spoolman", default="http://localhost:7912")
    p.add_argument("--api-key", default=None, help="Moonraker API key (if not a trusted client)")
    p.add_argument("--reader-id", default=None,
                   help="Reader id reported to Spoolman's tag API (default: klipper-<hostname>)")
    p.add_argument("--no-tag-api", action="store_true",
                   help="Don't use Spoolman's tag links (Spoolman 0.27+)")
    p.add_argument("--uid-field", default="nfc_uid",
                   help="Spoolman spool extra field holding the tag UID; '' to turn off")
    p.add_argument("--dump", action="store_true", help="Only print tag contents")
    p.add_argument("--link", type=int, metavar="SPOOL_ID",
                   help="Link the next tapped tag to this spool in Spoolman, select it, and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    args.moonraker = args.moonraker.rstrip("/")
    args.spoolman = args.spoolman.rstrip("/")
    if args.reader_id is None:
        host = re.sub(r"[^A-Za-z0-9._:-]", "-", socket.gethostname())
        args.reader_id = ("klipper-" + host)[:64]
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())

    if args.link is not None:
        log.info("Tap the tag to link to spool #%s...", args.link)

    if args.backend == "pn532":
        run_pn532(args)
    else:
        run_pcsc(args)


if __name__ == "__main__":
    main()
