"""Background listening tracks: one MP3 per started module, for passive review (drawing, commuting).

Optional extra, not part of the study workflow: nothing here writes attempts or progress.

Per phrase:  zh-en-zh: original clip → pause → English translation (Windows voice) → clip again → pause
             zh-zh:    original clip → pause → clip again → pause
The Chinese is always the original speech from the video; only the English hint is synthetic (offline SAPI voice).
Phrases follow the video order. A track is rebuilt only when its inputs change (clips, translations, phrase set).
The PC also builds the tracks of prepared modules in advance (`prebuild`): the hosted copy has no English voice, so
the track must already be there when the module is started on the site.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config, db, media, study

SR = 24000
MODES = ("zh-en-zh", "zh-zh")
OUT = config.DATA / "listen"
TTS_CACHE = config.CACHE / "tts"
PAUSE_RECALL = 2.0   # time to recall the meaning before the hint
PAUSE_INNER = 0.5
PAUSE_AFTER = 2.0
# A module is listed as soon as its first pass is started (a cancelled start doesn't count)
STARTED = "SELECT module_id FROM attempts WHERE finished_at IS NOT NULL OR abandoned = 0"
HAS_TTS = sys.platform == "win32"  # English hints use the Windows voice; the hosted copy gets tracks from the PC


def modules(con) -> list[dict]:
    """Started modules in study order, each with the phrase count of its track."""
    mods = db.rows(con, f"""
        SELECT m.id, m.seq, m.title, json_extract(m.data, '$.title_en') title_en,
               (SELECT MAX(finished_at) FROM attempts a WHERE a.module_id = m.id) finished_at
        FROM modules m
        WHERE m.id IN ({STARTED})
        ORDER BY m.seq""")
    for m in mods:
        m["n_phrases"] = len(items(con, m["id"]))
    return mods


def items(con, module_id: int, unstarted: bool = False) -> list[dict]:
    """Phrases of one module in video order (the waves open so far, at least the first two: the track stays the same
    when the first pass is finished). Empty for a module not started yet, unless `unstarted` (building in advance)."""
    rows = db.rows(con, f"""
        SELECT e.id, e.hanzi, e.pinyin, e.meaning_en, e.meaning_ru, e.status, c.audio_path
        FROM module_items mi
        JOIN expressions e ON e.id = mi.expression_id
        JOIN clips c ON c.id = mi.clip_id
        WHERE mi.module_id = ? AND c.audio_path IS NOT NULL AND mi.tier <= ?
          AND (? OR mi.module_id IN ({STARTED}))
        ORDER BY mi.tier, mi.position""", (module_id, max(2, study.open_tier(con, module_id)), int(unstarted)))
    seen, out = set(), []
    for r in rows:
        if r["id"] in seen or not (config.DATA / r["audio_path"]).exists():
            continue
        seen.add(r["id"])
        out.append(r)
    return out


def _pcm(path: Path) -> bytes:
    p = subprocess.run(creationflags=media.NO_WINDOW, args=[media.ffmpeg(), "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", str(SR),
                        "-f", "s16le", "-"], capture_output=True, check=True)
    return p.stdout


def _silence(sec: float) -> bytes:
    return b"\x00\x00" * int(SR * sec)


def _tts(texts: list[str]) -> dict[str, Path]:
    """English speech via the built-in Windows voice (offline). Cached by text."""
    TTS_CACHE.mkdir(parents=True, exist_ok=True)
    paths = {t: TTS_CACHE / (hashlib.md5(t.encode()).hexdigest()[:16] + ".wav") for t in texts}
    todo = [t for t, p in paths.items() if not p.exists()]
    if todo:
        with tempfile.TemporaryDirectory() as d:
            spec = Path(d) / "tts.json"
            spec.write_text(json.dumps([{"text": t, "path": str(paths[t])} for t in todo], ensure_ascii=False),
                            encoding="utf-8")
            script = (
                "Add-Type -AssemblyName System.Speech;"
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
                "try { $s.SelectVoiceByHints('Female', 'Adult', 0, [Globalization.CultureInfo]'en-US') } catch {};"
                "$s.Rate = -1;"
                f"$items = Get-Content -Raw -Encoding UTF8 '{spec}' | ConvertFrom-Json;"
                "foreach ($i in $items) { $s.SetOutputToWaveFile($i.path); $s.Speak($i.text) };"
                "$s.SetOutputToNull()")
            subprocess.run(creationflags=media.NO_WINDOW, args=["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, check=True, timeout=600)
    return {t: p for t, p in paths.items() if p.exists()}


def _clean_meaning(text: str) -> str:
    return (text or "").split(" / ")[0].strip()


def _key(its: list[dict], mode: str) -> str:
    # no expression status here: it changes when a module is started and would make a track built in advance stale
    h = hashlib.sha1(f"v4:{mode}".encode())
    for it in its:
        p = config.DATA / it["audio_path"]
        h.update(f"{it['id']}:{it['meaning_en']}:{p.stat().st_size}:{int(p.stat().st_mtime)}".encode())
    return h.hexdigest()[:12]


def track(con, module_id: int, mode: str = "zh-en-zh", rebuild: bool = False,
          unstarted: bool = False) -> dict | None:
    """Build (if needed) and describe one module's track: {"mp3": Path, "items": [...with t0/t1], "minutes"}."""
    mode = mode if mode in MODES else MODES[0]
    its = items(con, module_id, unstarted)
    if not its:
        return None
    OUT.mkdir(parents=True, exist_ok=True)
    key = _key(its, mode)
    mp3, meta = OUT / f"m{module_id}_{mode}.mp3", OUT / f"m{module_id}_{mode}.json"
    if not rebuild and mp3.exists() and meta.exists():
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("key") == key:
            return {**m, "mp3": mp3}
    no_hints = mode == "zh-en-zh" and not HAS_TTS
    if no_hints:
        # without a voice for the hints: a stand-in track under another name, until the PC sends the real one
        mp3, meta = OUT / f"m{module_id}_{mode}.nohint.mp3", OUT / f"m{module_id}_{mode}.nohint.json"
        if not rebuild and mp3.exists() and meta.exists():
            m = json.loads(meta.read_text(encoding="utf-8"))
            if m.get("key") == key:
                return {**m, "mp3": mp3}

    order = its  # video order: the phrases follow the story of the episode
    hints = _tts([_clean_meaning(it["meaning_en"]) for it in order if it["meaning_en"]]) \
        if mode == "zh-en-zh" and not no_hints else {}

    pcm, listing = bytearray(), []
    for it in order:
        t0 = len(pcm) / 2 / SR
        clip = _pcm(config.DATA / it["audio_path"])
        pcm += clip + _silence(PAUSE_RECALL)
        hint = hints.get(_clean_meaning(it["meaning_en"]))
        if hint:
            pcm += _pcm(hint) + _silence(PAUSE_INNER)
        pcm += clip + _silence(PAUSE_AFTER)
        listing.append({"t0": round(t0, 2), "t1": round(len(pcm) / 2 / SR, 2), "hanzi": it["hanzi"],
                        "pinyin": it["pinyin"], "meaning_en": it["meaning_en"], "meaning_ru": it["meaning_ru"]})

    with tempfile.TemporaryDirectory() as d:
        raw = Path(d) / "track.pcm"
        raw.write_bytes(bytes(pcm))
        tmp = mp3.with_suffix(".tmp.mp3")
        subprocess.run(creationflags=media.NO_WINDOW, args=[media.ffmpeg(), "-v", "error", "-nostdin", "-y", "-f", "s16le", "-ar", str(SR), "-ac", "1",
                        "-i", str(raw), "-codec:a", "libmp3lame", "-b:a", "64k", str(tmp)], check=True,
                       capture_output=True)
        tmp.replace(mp3)
    m = {"key": key, "mode": mode, "module_id": module_id, "no_hints": no_hints, "items": listing, "minutes": round(len(pcm) / 2 / SR / 60, 1),
         "n_phrases": len(listing)}
    meta.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    return {**m, "mp3": mp3}


def prebuild(con, log=print) -> None:
    """PC, before sending files to the hosted copy: both tracks of started modules, and the track with English hints
    of every other prepared module. One failed track doesn't stop the rest."""
    done = {m["id"] for m in modules(con)}
    for r in db.rows(con, "SELECT id FROM modules ORDER BY seq"):
        for mode in MODES if r["id"] in done else MODES[:1]:
            try:
                track(con, r["id"], mode, unstarted=True)
            except Exception as e:
                log(f"[listen] module {r['id']} {mode} skipped: {e}")
