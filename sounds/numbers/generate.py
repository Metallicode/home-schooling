#!/usr/bin/env python3
"""Pre-record the spoken numbers 1-16 for pulse_grid.html with edge-tts.

Writes numbers.js next to this file. It holds every clip as FLAC data, so the page has all of
them in memory before Play is pressed, and it also works when opened straight from disk.

Each number comes in four lengths, so long words still fit between fast beats. "lead" is the
time from the start of the clip to its stressed vowel: "six", but "eLEVen" and "thirTEEN".
That is where a word is *felt* to land, so the page starts the clip that much before the beat.

The shortest set uses the drummer's count: 11 is "lev'n" and 13-16 are "thir, four, fif, six".

    python3 sounds/numbers/generate.py        (needs edge-tts, numpy, and ffmpeg with rubberband)
"""
import base64
import json
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

VOICE = "en-US-JennyNeural"
WORDS = ("One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve "
         "Thirteen Fourteen Fifteen Sixteen").split()
TIERS = [(520, "+0%"), (330, "+50%"), (230, "+90%"), (160, "+100%")]   # longest clip in ms, speaking rate
SHORT = {"Eleven": "Eleven", "Thirteen": "Thirteen", "Fourteen": "Four", "Fifteen": "Fif", "Sixteen": "Six"}   # what to record for the shortest set
SR = 24000
HERE = Path(__file__).resolve().parent


def ffmpeg(args, data=None):
    return subprocess.run(["ffmpeg", "-v", "error", *args], input=data, capture_output=True, check=True).stdout


def envelope(x, ms=8):
    n = int(SR * ms / 1000)
    return np.sqrt(np.convolve(x ** 2, np.ones(n) / n, "same"))


def trim(x):
    env = envelope(x)
    first = np.argmax(env > env.max() * 0.01)          # low, to keep soft sounds like the f in "five"
    last = np.where(env > env.max() * 0.03)[0][-1]
    return x[max(0, first - 48): last]


def strip_padding(flac):
    """ffmpeg adds 8 KB of empty padding to every FLAC. Keep only the required header and the audio."""
    pos, last = 4, False
    while not last:
        last = bool(flac[pos] & 0x80)
        pos += 4 + int.from_bytes(flac[pos + 1: pos + 4], "big")
    info = bytearray(flac[4:42])
    info[0] |= 0x80
    return b"fLaC" + bytes(info) + flac[pos:]


def band(x, lo, hi, ms):
    f = np.fft.rfft(x)
    hz = np.fft.rfftfreq(len(x), 1 / SR)
    f[(hz < lo) | (hz > hi)] = 0
    return envelope(np.fft.irfft(f, len(x)), ms)


def beat_point(x, word):
    """Seconds until the stressed vowel gets going, which is the part that should hit the beat."""
    env, start = band(x, 150, 2500, 12), 0
    if word == "Eleven" or word.endswith("teen"):
        # Stress is on the second syllable: skip to the dip before it (the "l", or the closed "t")
        lo, hi = (0.08, 0.45) if word == "Eleven" else (0.25, 0.7)
        if word == "Eleven":
            env = band(x, 500, 2500, 12)        # an "l" is quiet up here
        start = int(len(x) * lo) + int(np.argmin(env[int(len(x) * lo): int(len(x) * hi)]))
    rest = env[start:]
    return (start + float(np.argmax(rest > rest.max() * 0.45))) / SR


def cut_short(x, word):
    """Keep only "lev'n" or "thir" of the full word."""
    if word == "Eleven":
        return x[int(beat_point(x, word) * SR) - int(0.03 * SR):]       # a touch of the "l", then the vowel
    # Cut in the silence of the closed "t": the quietest spot in the middle, over all frequencies
    env = envelope(x, 12)
    lo, hi = int(len(x) * 0.2), int(len(x) * 0.6)
    return x[: lo + int(np.argmin(env[lo:hi]))]


def render(job):
    word, (cap, rate), folder = job
    number, short = word, cap == TIERS[-1][0] and word in SHORT
    if short:
        word, rate = SHORT[word], "+50%"
    mp3 = Path(folder) / f"{number}{cap}.mp3"
    subprocess.run(["edge-tts", "--voice", VOICE, f"--rate={rate}", "--text", word + ".", "--write-media", str(mp3)],
                   check=True, capture_output=True)
    raw = ["-f", "f32le", "-ar", str(SR), "-ac", "1"]
    x = trim(np.frombuffer(ffmpeg(["-i", str(mp3), *raw, "-"]), np.float32))
    if short and word in ("Eleven", "Thirteen"):
        x = trim(cut_short(x, word))
        word = {"Eleven": "Lev'n", "Thirteen": "Thir"}[word]
    if word == "Fif":       # this voice says a very soft "f", so lift the hiss
        f = np.fft.rfft(x)
        f[np.fft.rfftfreq(len(x), 1 / SR) > 2500] *= 2.5
        x = np.fft.irfft(f, len(x)).astype(np.float32)
    squeeze = len(x) / SR * 1000 / cap
    if squeeze > 1:     # shorten without changing the pitch
        x = trim(np.frombuffer(ffmpeg([*raw, "-i", "-", "-af", f"rubberband=tempo={squeeze:.4f}:transients=crisp", *raw, "-"],
                                      x.tobytes()), np.float32))
    x = x[: int(cap * SR / 1000)].copy()
    x *= 0.16 / np.sqrt(np.mean(x ** 2))                       # same loudness for every number
    x = np.tanh(x * 1.1) / 1.1
    fade_in, fade_out = 48, int(SR * 0.012)
    x[:fade_in] *= np.linspace(0, 1, fade_in)
    x[-fade_out:] *= np.linspace(1, 0, fade_out)
    flac = ffmpeg([*raw, "-i", "-", "-sample_fmt", "s16", "-compression_level", "12", "-f", "flac", "-"], x.astype(np.float32).tobytes())
    print(f"{word:9} cap {cap}  length {len(x) / SR * 1000:4.0f} ms  beat at {beat_point(x, word) * 1000:3.0f} ms  squeezed x{max(1, squeeze):.2f}")
    return {"lead": round(beat_point(x, word), 4), "flac": base64.b64encode(strip_padding(flac)).decode()}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(6) as pool:
        clips = list(pool.map(render, [(w, t, folder) for t in TIERS for w in WORDS]))
    n = len(WORDS)
    tiers = [{"ms": t[0], "clips": clips[i * n:(i + 1) * n]} for i, t in enumerate(TIERS)]
    out = HERE / "numbers.js"
    out.write_text("// Made by generate.py. Spoken numbers 1-16 for pulse_grid.html\nwindow.NUMBER_CLIPS = " + json.dumps(tiers) + ";\n")
    print(out, out.stat().st_size // 1024, "KB")
