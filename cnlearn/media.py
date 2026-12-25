"""FFmpeg helpers: decoding for ASR, clip extraction, frames, quality probes."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

# Windows: run console tools without opening a terminal window (the dashboard runs windowless, so every
# ffmpeg/PowerShell call would otherwise flash a new console and steal focus).
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def ffmpeg() -> str:
    p = shutil.which("ffmpeg") or r"C:\ffmpeg\ffmpeg.exe"
    return p


def ffprobe() -> str:
    p = shutil.which("ffprobe") or str(Path(ffmpeg()).with_name("ffprobe.exe"))
    return p


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(creationflags=NO_WINDOW, args=[ffmpeg(), "-hide_banner", "-nostdin", "-y", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=True)


def decode_16k(path: Path) -> np.ndarray:
    raw = subprocess.run(creationflags=NO_WINDOW, args=[ffmpeg(), "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def decode_16k_span(path: Path, start: float, end: float) -> np.ndarray:
    raw = subprocess.run(creationflags=NO_WINDOW, args=[ffmpeg(), "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-t", f"{max(0.1, end - start):.3f}",
                          "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def snap_to_speech(path: Path, clip_start: float, clip_end: float, word_start: float, word_end: float,
                   max_tail: float = 0.45, max_head: float = 0.3) -> tuple[float, float]:
    """Widen clip bounds to where the voice really fades out / starts, using the energy envelope.

    Whisper word timestamps often end too early on the last syllable (a falling tone decays for 0.1–0.3 s), so a
    cut at the timestamp clips it. The tail is only ever widened: up to the first ≥80 ms of silence within
    `max_tail` after the last word (else the quietest point there). The head goes back to the pause within
    `max_head` if the voice is already sounding at the timestamp, or forward to the real onset if the
    timestamp sits in silence."""
    pre, post = max_head + 0.1, max_tail + 0.2
    t0 = max(0.0, word_start - pre)
    a = decode_16k_span(path, t0, word_end + post)
    hop = 160  # 10 ms
    n = len(a) // hop
    if n < 10:
        return clip_start, clip_end
    db_ = 20 * np.log10(np.sqrt(np.mean(a[:n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-9)
    idx = lambda t: int(round((t - t0) / 0.01))  # noqa: E731
    tm = lambda i: t0 + i * 0.01  # noqa: E731
    speech = db_[max(0, idx(word_start)):max(idx(word_start) + 1, idx(word_end))]
    ref = float(np.percentile(speech, 95)) if len(speech) else float(db_.max())
    thr = max(-55.0, ref - 30.0)
    quiet = db_ < thr
    run = 8  # 80 ms of silence

    ce = clip_end
    i_end, i_lim = max(0, idx(word_end) - 2), min(n - run, idx(word_end + max_tail))
    sil = next((i for i in range(i_end, i_lim + 1) if quiet[i:i + run].all()), None)
    if sil is not None:
        ce = max(clip_end, tm(sil) + 0.06)
    elif i_lim > i_end:
        valley = i_end + int(np.argmin(db_[i_end:i_lim]))
        ce = max(clip_end, tm(valley) + 0.01)

    cs = clip_start
    i_st = idx(word_start)
    if quiet[i_st:i_st + run].all():
        # Whisper put the word start into silence (its first-word timings can be ~0.5 s early): start just
        # before the real onset — 3 loud frames in a row — so the card doesn't open with dead air
        hi_i = min(n - 3, idx(word_start + 0.8))
        on = next((i for i in range(i_st, hi_i) if not quiet[i:i + 3].any()), None)
        if on is not None:
            cs = max(0.0, tm(on) - 0.15)
    else:
        # voice already going at the timestamp: widen back to the pause before it
        i_lo = max(run, idx(word_start - max_head))
        sil = next((i for i in range(i_st, i_lo - 1, -1) if quiet[i - run:i].all()), None)
        if sil is not None:
            cs = min(clip_start, max(0.0, tm(sil) - 0.04))
    return round(cs, 3), round(ce, 3)


def after_stray_head(path: Path, start: float, end: float) -> float | None:
    """A clip may open with a stray scrap (the end of the previous word, a click, a noise; ≤ 0.75 s) followed by a
    pause of ≥ 0.35 s — recognition ignores it, but the listener hears a broken start and dead air. Returns the
    start just before the real phrase, or None. The scrap may also be a real first word: the caller must verify."""
    a = decode_16k_span(path, start, end)
    hop = 160  # 10 ms
    n = len(a) // hop
    if n < 60:
        return None
    env = 20 * np.log10(np.sqrt(np.mean(a[:n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-9)
    loud = env > max(-55.0, float(np.percentile(env, 95)) - 22.0)
    on = [i for i in range(n - 2) if loud[i:i + 3].all()]
    if not on:
        return None
    runs = [[on[0], on[0]]]                       # stretches of sound separated by pauses
    for i in on[1:]:
        if i - runs[-1][1] > 37:
            runs.append([i, i])
        else:
            runs[-1][1] = i
    if runs[0][1] - runs[0][0] + 3 > 75:
        return None
    # the phrase starts at the first stretch long enough to be speech (clicks in between are skipped)
    cur = next((r[0] for r in runs[1:] if r[1] - r[0] + 3 >= 20), runs[0][0])
    return round(start + cur * 0.01 - 0.12, 3) if cur > 37 else None


def duration(path: Path) -> float:
    p = subprocess.run(creationflags=NO_WINDOW, args=[ffprobe(), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(p.stdout)["format"]["duration"])


def has_video(path: Path) -> bool:
    p = subprocess.run(creationflags=NO_WINDOW, args=[ffprobe(), "-v", "error", "-select_streams", "v", "-show_entries", "stream=index",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return bool(p.stdout.strip())


def cut_clip(src: Path, start: float, end: float, dest: Path) -> None:
    """Original audio segment → mono MP3 with short fades, loudness normalization and a silent tail."""
    dur = max(0.3, end - start)
    fade_out = max(0.0, dur - 0.06)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-vn", "-ac", "1", "-ar", "44100",
          # apad: 0.3 s of trailing silence — some players (Android, Bluetooth) drop the last fraction of a
          # second of a short MP3, which would otherwise swallow the end of the last syllable
          "-af", f"afade=t=in:d=0.03,afade=t=out:st={fade_out:.3f}:d=0.06,loudnorm=I=-16:TP=-1.5:LRA=11,"
                 "apad=pad_dur=0.3",
          "-c:a", "libmp3lame", "-q:a", "4", str(dest)])


def grab_frame(src: Path, t: float, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run(["-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "5", str(dest)])
        return dest.exists() and dest.stat().st_size > 1000
    except subprocess.CalledProcessError:
        return False


def volume_stats(path: Path) -> dict:
    """mean/max volume in dB (used by quality checks to catch silent or clipped clips)."""
    p = subprocess.run(creationflags=NO_WINDOW, args=[ffmpeg(), "-hide_banner", "-nostdin", "-i", str(path), "-af", "volumedetect", "-f", "null",
                        "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    mean = re.search(r"mean_volume:\s*(-?[\d.]+)", p.stderr)
    mx = re.search(r"max_volume:\s*(-?[\d.]+)", p.stderr)
    return {"mean": float(mean.group(1)) if mean else None, "max": float(mx.group(1)) if mx else None}
