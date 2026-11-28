#!/usr/bin/env python3
"""
NFC -> Spoolman -> Klipper bridge.

Reads NTAG21x tags on a USB PC/SC reader (ACR122U, ACR1252U, ...), works out
the Spoolman spool ID, and sets it as the active spool through Moonraker.

Ways a spool ID is found, in this order:
  1. NDEF URI/Text record containing "web+spoolman:s-<id>" or ".../spool/show/<id>"
     (the formats Spoolman's own labels use), or a bare number.
  2. NDEF JSON record (e.g. OpenSpool) with a "spool_id" / "spoolman_id" key.
  3. Tag UID matched against a Spoolman spool extra field (default: "nfc_uid").

Run with --dump to print what is on a tag without changing anything.
"""
import argparse
import json
import logging
import re
import time

import ndef
import requests
from smartcard.Exceptions import CardConnectionException, NoCardException
from smartcard.System import readers

log = logging.getLogger("nfc-spoolman")

APDU_GET_UID = [0xFF, 0xCA, 0x00, 0x00, 0x00]
APDU_BUZZER_OFF = [0xFF, 0x00, 0x52, 0x00, 0x00]  # ACR122U only
SPOOLMAN_RE = re.compile(r"(?:web\+spoolman:s-|/spool/show/)(\d+)", re.I)


def apdu(conn, cmd):
    data, sw1, sw2 = conn.transmit(cmd)
    if (sw1, sw2) != (0x90, 0x00):
        raise IOError(f"APDU {bytes(cmd).hex()} failed: {sw1:02X}{sw2:02X}")
    return bytes(data)


def read_page_block(conn, page):
    """READ BINARY: returns 16 bytes (4 NTAG pages) starting at `page`."""
    return apdu(conn, [0xFF, 0xB0, 0x00, page, 0x10])


def read_tag(conn):
    uid = apdu(conn, APDU_GET_UID).hex().upper()
    cc = read_page_block(conn, 3)[:4]  # capability container
    size = cc[2] * 8 if cc[0] == 0xE1 else 144  # NTAG213 = 144 bytes
    mem = b""
    page = 4
    while len(mem) < size:
        mem += read_page_block(conn, page)
        page += 4
    return uid, mem[:size]


def extract_ndef(mem):
    """Find the NDEF message TLV (type 0x03) in tag memory."""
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
    for spool in r.json():
        val = (spool.get("extra") or {}).get(args.uid_field)
        if not val:
            continue
        try:
            val = json.loads(val)  # Spoolman stores extra values JSON-encoded
        except ValueError:
            pass
        if str(val).replace(":", "").replace(" ", "").upper() == uid:
            return spool["id"]
    return None


def moonraker_post(args, path, payload):
    headers = {"X-Api-Key": args.api_key} if args.api_key else {}
    r = requests.post(f"{args.moonraker}{path}", json=payload,
                      headers=headers, timeout=10)
    r.raise_for_status()
    return r.json()


def notify(args, msg):
    log.info(msg)
    try:
        moonraker_post(args, "/printer/gcode/script",
                       {"script": f'RESPOND PREFIX="NFC" MSG="{msg}"'})
    except Exception as e:
        log.debug("RESPOND failed: %s", e)


def handle_tag(args, uid, mem):
    records = decode_records(extract_ndef(mem))
    if args.dump:
        print(f"UID: {uid}")
        for rec in records:
            print(f"  {rec!r}")
        if not records:
            print("  (no NDEF records)")
        return

    spool_id = spool_id_from_records(records)
    if spool_id is None:
        spool_id = spool_id_from_uid(args, uid)
    if spool_id is None:
        notify(args, f"Unknown tag {uid} - set extra field '{args.uid_field}' in Spoolman")
        return

    moonraker_post(args, "/server/spoolman/spool_id", {"spool_id": spool_id})
    notify(args, f"Active spool set to #{spool_id}")


def pick_reader(name_filter):
    for r in readers():
        if name_filter.lower() in str(r).lower():
            return r
    return None


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--moonraker", default="http://localhost:7125")
    p.add_argument("--spoolman", default="http://localhost:7912")
    p.add_argument("--api-key", default=None, help="Moonraker API key (if not a trusted client)")
    p.add_argument("--uid-field", default="nfc_uid", help="Spoolman spool extra field holding tag UID")
    p.add_argument("--reader", default="", help="Substring of reader name (default: first reader)")
    p.add_argument("--keep-buzzer", action="store_true", help="Don't silence the ACR122U beep")
    p.add_argument("--dump", action="store_true", help="Only print tag contents")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    args.moonraker = args.moonraker.rstrip("/")
    args.spoolman = args.spoolman.rstrip("/")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    last_uid = None
    buzzer_done = False
    while True:
        reader = pick_reader(args.reader)
        if reader is None:
            log.debug("No reader found")
            time.sleep(2)
            continue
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
            uid, mem = read_tag(conn)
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
            try:
                handle_tag(args, uid, mem)
            except Exception as e:
                log.error("Handling tag %s failed: %s", uid, e)
        time.sleep(0.3)


if __name__ == "__main__":
    main()
