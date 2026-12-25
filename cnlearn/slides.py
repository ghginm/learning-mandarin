"""The author's vocabulary slides: many videos end with tables/cards of the episode's key words and patterns.

find()  — locate slide frames in the last part of the video: a large light, low-saturation area that stays still
          (camera footage moves; slides don't). One frame per distinct slide, saved as PNG.
read()  — Claude reads the slides (image input via `claude -p` with only the Read tool) → words + patterns.
ensure() — cached in data/prepared/<video>/vocab.json (+ slides/*.png). Videos without slides get an empty
           vocab file, so the scan isn't repeated.

The result guides selection (enrich.py): phrases with the author's key words are preferred and the second wave
looks for key words the core set missed. The module page also lists the words ("Words of the episode") with the
author's own pronunciation cut from the video (word_clips: Whisper word timestamps, the most isolated occurrence).
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np

from . import config, db, media, sources, textutil

W, H = 64, 36
TAIL = 0.4          # scan the last 40 % of the video
LIGHT_MIN = 0.25    # share of light, low-saturation pixels in the central area
STILL_MAX = 6.0     # mean abs difference to the previous second (0–255)
SAME_SLIDE = 8.0    # runs whose frames differ less than this are the same slide

SCHEMA = {"type": "object", "properties": {
    "has_vocabulary": {"type": "boolean"},
    "words": {"type": "array", "items": {"type": "object", "properties": {
        "hanzi": {"type": "string"}, "pinyin": {"type": "string"}, "meaning_en": {"type": "string"},
        "meaning_ru": {"type": "string"}, "section": {"type": "string", "enum": ["core", "extra"]}},
        "required": ["hanzi", "pinyin", "meaning_en", "meaning_ru", "section"]}},
    "patterns": {"type": "array", "items": {"type": "object", "properties": {
        "pattern": {"type": "string"}, "meaning_en": {"type": "string"},
        "examples": {"type": "array", "items": {"type": "string"}}},
        "required": ["pattern", "meaning_en", "examples"]}}},
    "required": ["has_vocabulary", "words", "patterns"]}

PROMPT = """These images are frames from the end of a Mandarin learning video ("{title}"). The author often shows
summary slides: tables or picture cards of the episode's vocabulary, sometimes key sentence patterns.
Open every image file listed below with the Read tool and transcribe what the slides teach.

- words: every vocabulary item on the slides (simplified hanzi exactly as shown, pinyin with tone marks as shown,
  English meaning as shown, meaning_ru: a short Russian translation). section = "core" for the main/key vocabulary of the episode (e.g. 本集重点, Key
  Vocabulary, 核心词汇 — including core action/description words), "extra" for review/extended/bonus vocabulary
  (e.g. 复习与拓展, Extra, 拓展词汇).
- patterns: sentence patterns if a slide teaches them (e.g. "我想……"), with the example sentences shown.
- Each item once, even if it appears on several frames. Ignore frames that are not slides (a person talking,
  a room) and channel text (subscribe, source lines).
- has_vocabulary = false and empty lists if none of the images is a vocabulary/pattern slide.

Images: {files}
"""


def _dir(video: dict) -> Path:
    return config.PREPARED / sources.safe_key(video["key"])


def vocab_path(video: dict) -> Path:
    return _dir(video) / "vocab.json"


def load(video: dict) -> dict | None:
    """The slide vocabulary of a video, or None if not extracted yet / no slides."""
    p = vocab_path(video)
    if not p.exists():
        return None
    v = json.loads(p.read_text(encoding="utf-8"))
    return v if v.get("words") or v.get("patterns") else None


def find(video_path: Path, duration: float, out_dir: Path) -> list[Path]:
    start = max(0.0, duration * (1 - TAIL))
    raw = subprocess.run([media.ffmpeg(), "-v", "error", "-nostdin", "-ss", f"{start:.1f}", "-i", str(video_path),
                          "-vf", f"fps=1,scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True, creationflags=media.NO_WINDOW).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, H, W, 3).astype(np.int16)
    if not len(f):
        return []
    c = f[:, 4:32, 6:58]
    light = ((c.min(-1) > 195) & (c.max(-1) - c.min(-1) < 60)).mean((1, 2))
    diff = np.r_[255.0, np.abs(np.diff(f, axis=0)).mean((1, 2, 3))]
    is_slide = (light > LIGHT_MIN) & (diff < STILL_MAX)

    runs, cur = [], []
    for i, s in enumerate(is_slide):
        if s and (not cur or i - cur[-1] <= 2):
            cur.append(i)
        elif s:
            runs.append(cur)
            cur = [i]
    if cur:
        runs.append(cur)
    # a run may hold several pages (a page change is a single "moving" second): split on frame differences
    picks: list[int] = []
    for r in runs:
        seg = [r[0]]
        for i in r[1:]:
            if np.abs(f[i] - f[seg[-1]]).mean() > SAME_SLIDE:
                picks.append(seg[len(seg) // 2])
                seg = []
            seg.append(i)
        picks.append(seg[len(seg) // 2])
    uniq: list[int] = []
    for i in picks:
        if all(np.abs(f[i] - f[j]).mean() > SAME_SLIDE for j in uniq):
            uniq.append(i)

    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("slide_*.png"):
        old.unlink()
    files = []
    for i in uniq[:12]:
        t = start + i + 0.5
        p = out_dir / f"slide_{int(t):04d}.png"
        subprocess.run([media.ffmpeg(), "-v", "error", "-nostdin", "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                        "-frames:v", "1", str(p)], capture_output=True, check=True, creationflags=media.NO_WINDOW)
        files.append(p)
    return files


def read(video: dict, files: list[Path]) -> dict:
    from . import enrich
    res = enrich.call_claude(PROMPT.format(title=video.get("title") or "", files=", ".join(p.name for p in files)),
                             SCHEMA, images=files, timeout=600)
    seen, words = set(), []
    for w in res.get("words") or []:
        h = (w.get("hanzi") or "").strip()
        if h and h not in seen:
            seen.add(h)
            words.append({**w, "hanzi": h})
    return {"words": words if res.get("has_vocabulary", True) else [],
            "patterns": res.get("patterns") or [] if res.get("has_vocabulary", True) else []}


def ensure(video: dict, video_path: Path | None = None, log=print, force: bool = False) -> dict | None:
    """Find and read the slides once per video; returns load(video)."""
    p = vocab_path(video)
    if p.exists() and not force:
        return load(video)
    if not config.get("llm", "enabled"):
        return None
    video_path = video_path or sources.media_file(video)
    duration = video.get("duration") or media.duration(video_path)
    files = find(video_path, duration, _dir(video) / "slides")
    v = {"slides": [f.name for f in files], "words": [], "patterns": []}
    if files:
        log(f"[slides] {len(files)} slide frame(s), reading the author's vocabulary…")
        v.update(read(video, files))
    log(f"[slides] {len(v['words'])} words, {len(v['patterns'])} patterns"
        + ("" if files else " (no slides found)"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    return load(video)


# ------------------------------------------------------------- word audio ---

def _occurrences(tr: dict, word: str) -> list[tuple[tuple, tuple[float, float, float, float]]]:
    """Spoken occurrences of `word` as (clip_start, clip_end, word_start, word_end), best first: the word matching
    whole recognised words (not a syllable of a longer word: 床 inside 起床 has a neutral tone), then the most
    isolated one (the author introducing the word), then recognition probability."""
    found = []
    for seg in tr.get("segments") or []:
        toks = [(textutil.norm(w["word"]), w) for w in seg.get("words") or []]
        text, owner, starts = "", [], set()
        for i, (t, _) in enumerate(toks):
            starts.add(len(text))
            text += t
            owner += [i] * len(t)
        ends = {st for st in starts if st} | {len(text)}
        pos = text.find(word)
        while pos >= 0:
            i0, i1 = owner[pos], owner[pos + len(word) - 1]
            ws, we = toks[i0][1]["start"], toks[i1][1]["end"]
            aligned = pos in starts and (pos + len(word)) in ends
            prob = min(toks[i][1].get("prob", 1) for i in range(i0, i1 + 1))
            prev_end = toks[i0 - 1][1]["end"] if i0 > 0 else ws - 0.3
            next_start = toks[i1 + 1][1]["start"] if i1 + 1 < len(toks) else we + 0.4
            found.append(((not aligned, len(text) - len(word), -prob),
                          (max(prev_end, ws - 0.12), min(next_start, we + 0.15), ws, we)))
            pos = text.find(word, pos + 1)
    return sorted(found, key=lambda x: x[0])


def _heard(media_path: Path, start: float, end: float, word: str) -> bool:
    """The clip alone must be recognised as the word (toneless syllables; no context fallback for single words)."""
    import difflib

    from . import asr
    audio = media.decode_16k_span(media_path, start, end)
    got = asr.transcribe_short(np.pad(audio, (8000, 8000)))
    a, b = textutil.syllables(word), textutil.syllables(got)
    return bool(a and b) and difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.66


def _clean(media_path: Path, start: float, end: float, word: str) -> bool:
    """Exactly the word and nothing else: `_heard` lets a neighbour's syllable through ("是早上" for 早上), which is
    fine for the module page but misleading where the clip stands for the word itself (reading practice)."""
    from . import asr
    got = asr.transcribe_short(np.pad(media.decode_16k_span(media_path, start, end), (8000, 8000)))
    return textutil.syllables(got) == textutil.syllables(word)


def word_clips(video: dict, media_path: Path | None = None, log=print, force: bool = False) -> int:
    """Cut the author's pronunciation of each slide word from the video; stores the path in vocab.json."""
    p = vocab_path(video)
    voc = load(video)
    tp = config.TRANSCRIPTS / f"{sources.safe_key(video['key'])}.json"
    if not voc or not tp.exists():
        return 0
    tr = json.loads(tp.read_text(encoding="utf-8"))
    out_dir = config.MEDIA / sources.safe_key(video["key"]) / "vocab"
    n = 0
    for w in voc["words"]:
        h = textutil.norm(w["hanzi"])
        dest = out_dir / f"w_{hashlib.md5(h.encode()).hexdigest()[:10]}.mp3"
        if dest.exists() and w.get("audio") and not force:
            continue
        w.pop("audio", None)
        media_path = media_path or sources.media_file(video)
        occ = _occurrences(tr, h)
        pick = None
        for _, loc in occ[:4]:
            cs, ce = media.snap_to_speech(media_path, *loc, max_tail=0.25, max_head=0.15)
            if _heard(media_path, cs, ce, h):
                pick = (cs, ce, loc[2])
                break
        if pick is None and len(h) == 1:
            # Whisper rarely recognises a lone syllable; trust a confident whole-word match from the transcript
            sure = [loc for key, loc in occ if not key[0] and -key[2] >= 0.9]
            if sure:
                pick = (*media.snap_to_speech(media_path, *sure[0], max_tail=0.25, max_head=0.15), sure[0][2])
        if pick:
            media.cut_clip(media_path, pick[0], pick[1], dest)
            w["audio"] = dest.relative_to(config.MEDIA).as_posix()
            w["t"] = round(pick[2], 2)
            w["clean"] = _clean(media_path, pick[0], pick[1], h)
            n += 1
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), "words": voc["words"]},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    if n:
        log(f"[slides] {n} word clips")
    return n


def translate(video: dict) -> int:
    """Fill meaning_ru for words read before the field existed (one Claude call per video)."""
    voc = load(video)
    todo = [w for w in (voc or {}).get("words", []) if not w.get("meaning_ru")]
    if not todo:
        return 0
    from . import enrich
    schema = {"type": "object", "properties": {"words": {"type": "array", "items": {"type": "object", "properties": {
        "hanzi": {"type": "string"}, "meaning_ru": {"type": "string"}}, "required": ["hanzi", "meaning_ru"]}}},
        "required": ["words"]}
    res = enrich.call_claude("Give a short Russian translation (meaning_ru) for each Chinese word, matching the English "
                             "meaning given (vocabulary from a beginner video):\n"
                             + "\n".join(f"{w['hanzi']} ({w['pinyin']}): {w['meaning_en']}" for w in todo), schema)
    ru = {r["hanzi"]: r["meaning_ru"] for r in res.get("words") or []}
    for w in voc["words"]:
        if not w.get("meaning_ru") and ru.get(w["hanzi"]):
            w["meaning_ru"] = ru[w["hanzi"]]
    p = vocab_path(video)
    p.write_text(json.dumps({**json.loads(p.read_text(encoding="utf-8")), "words": voc["words"]},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    return len(ru)


def module_words(con, module_id: int, phrases: list[str]) -> list[dict]:
    """Slide words of a module's videos for the module page, marking those used by the given phrases."""
    text = "".join(textutil.norm(x) for x in phrases)
    out, seen = [], set()
    for v in db.rows(con, "SELECT v.* FROM videos v JOIN module_videos mv ON mv.video_id=v.id WHERE mv.module_id=? "
                          "ORDER BY mv.position", (module_id,)):
        for w in (load(v) or {}).get("words", []):
            h = textutil.norm(w["hanzi"])
            if h in seen:
                continue
            seen.add(h)
            out.append({**w, "in_phrases": h in text,
                        "audio_url": config.media_url(w.get("audio"))})
    return out
