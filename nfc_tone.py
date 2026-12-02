#!/usr/bin/env python3
"""
Play short tones through the Klipper host's sound card, for the tap hooks.

    nfc_tone.py [--device DEV] TONE [TONE ...]

Each TONE is FREQ_HZ or FREQ_HZ:MS (default 150 ms), for example:

    nfc_tone.py --device plughw:PCH,0 1500           one beep
    nfc_tone.py --device plughw:PCH,0 1200:100 1800  rising two-note chirp

Needs only Python and aplay (alsa-utils). The tone is generated here and
piped to aplay, which starts much faster than speaker-test: with
speaker-test, a short beep ends before any sound comes out.
"""
import argparse
import array
import math
import subprocess
import sys

RATE = 48000
VOLUME = 16000          # of 32767; leaves headroom so the speaker doesn't clip
GAP_MS = 40             # silence between tones in a sequence
FADE_MS = 5             # fade in and out, so tones start and end without a click


def tone(spec):
    freq, _, ms = spec.partition(":")
    try:
        freq, ms = float(freq), int(ms or 150)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected FREQ or FREQ:MS, got {spec!r}")
    if not (20 <= freq <= 20000 and 1 <= ms <= 5000):
        raise argparse.ArgumentTypeError(f"{spec!r}: frequency 20-20000 Hz, length 1-5000 ms")
    return freq, ms


def samples(tones):
    out = array.array("h")
    for index, (freq, ms) in enumerate(tones):
        if index:
            out.extend([0] * (RATE * GAP_MS // 1000))
        n = RATE * ms // 1000
        fade = max(1, min(n // 2, RATE * FADE_MS // 1000))
        out.extend(int(VOLUME * min(1, i / fade, (n - i) / fade)
                       * math.sin(2 * math.pi * freq * i / RATE))
                   for i in range(n))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--device", default="default",
                   help="ALSA output device, for example plughw:PCH,0 (see: aplay -l)")
    p.add_argument("tones", nargs="+", type=tone, metavar="TONE")
    args = p.parse_args()
    pcm = samples(args.tones)
    if sys.byteorder != "little":
        pcm.byteswap()
    subprocess.run(["aplay", "-q", "-D", args.device, "-t", "raw",
                    "-f", "S16_LE", "-r", str(RATE), "-c", "1"],
                   input=pcm.tobytes(), check=True)


if __name__ == "__main__":
    main()
