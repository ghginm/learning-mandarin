"""Speech recognition with faster-whisper on CUDA, plus parsing of user/uploader subtitles."""
from __future__ import annotations

import glob
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config, media, textutil

_MODEL = None


def _cuda_dll_setup() -> None:
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    dirs = glob.glob(str(base / "*" / "bin"))
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs) + os.pathsep + os.environ.get("PATH", "")
        for d in dirs:
            try:
                os.add_dll_directory(d)
            except (OSError, AttributeError):
                pass


def model():
    global _MODEL
    if _MODEL is None:
        _cuda_dll_setup()
        os.environ.setdefault("HF_HOME", str(config.HF_HOME))
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        from faster_whisper import WhisperModel
        name = config.get("asr", "model")
        try:
            _MODEL = WhisperModel(name, device="cuda", compute_type=config.get("asr", "compute_type"))
        except Exception as e:  # no GPU → slow but working fallback
            print(f"[asr] CUDA unavailable ({e}); falling back to CPU int8")
            _MODEL = WhisperModel(name, device="cpu", compute_type="int8")
    return _MODEL


PROMPT = "以下是普通话口语视频的字幕，使用简体中文和标点符号。"


def transcribe(media_path: Path, out_json: Path, hint_text: str | None = None) -> dict:
    audio = media.decode_16k(media_path)
    t0 = time.time()
    prompt = PROMPT + (hint_text[:150] if hint_text else "")
    segs, info = model().transcribe(
        audio, language="zh", task="transcribe", beam_size=5, word_timestamps=True,
        vad_filter=True, vad_parameters={"min_silence_duration_ms": 400, "speech_pad_ms": 200},
        condition_on_previous_text=False, initial_prompt=prompt, temperature=[0.0, 0.2, 0.4],
    )
    out = {"engine": "faster-whisper", "model": config.get("asr", "model"), "duration": info.duration,
           "segments": []}
    for s in segs:
        out["segments"].append({
            "start": round(s.start, 3), "end": round(s.end, 3), "text": textutil.simplified(s.text.strip()),
            "avg_logprob": round(s.avg_logprob, 3), "no_speech_prob": round(s.no_speech_prob, 3),
            "words": [{"start": round(w.start, 3), "end": round(w.end, 3),
                       "word": textutil.simplified(w.word), "prob": round(w.probability, 3)}
                      for w in (s.words or [])],
        })
    out["seconds"] = round(time.time() - t0, 1)
    out_json.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


# ------------------------------------------------- clip verification ---

def transcribe_short(audio) -> str:
    segs, _ = model().transcribe(audio, language="zh", beam_size=5, vad_filter=False, word_timestamps=False,
                                 condition_on_previous_text=False, initial_prompt=PROMPT)
    return textutil.simplified("".join(s.text for s in segs))


def verify_span(media_path: Path, start: float, end: float, expected: str) -> dict:
    """Re-recognize a span and compare it with the expected text, syllable by syllable (toneless pinyin,
    so homophone characters don't count as errors).

    head: "ok" | "cut" (first syllable missing) | "extra" (audio of the previous word leaks in); same for tail.
    """
    import difflib

    import numpy as np
    audio = media.decode_16k_span(media_path, start, end)
    got = transcribe_short(np.pad(audio, (8000, 8000)))  # 0.5 s of silence around helps Whisper
    a, b = textutil.syllables(expected), textutil.syllables(got)
    sim0 = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() if a and b else 0.0
    if a and sim0 < 0.5:
        # Short clips padded with silence sometimes make Whisper hallucinate ("请不吝点赞 订阅…") or drop
        # everything. Re-check with real surrounding audio: the expected syllables must all be heard there.
        ctx = transcribe_short(media.decode_16k_span(media_path, max(0.0, start - 1.5), end + 1.5))
        bc = textutil.syllables(ctx)
        cov = sum(bl.size for bl in difflib.SequenceMatcher(None, a, bc, autojunk=False).get_matching_blocks()) / len(a)
        if cov >= 0.85:
            return {"sim": round(cov, 3), "head": "ok", "tail": "ok", "heard": got, "context": ctx,
                    "by_context": True}
    if not a or not b:
        return {"sim": 0.0, "head": "cut", "tail": "cut", "heard": got}
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    sim = sm.ratio()
    blocks = [bl for bl in sm.get_matching_blocks() if bl.size]
    if not blocks:
        return {"sim": round(sim, 3), "head": "cut", "tail": "cut", "heard": got}
    first, last = blocks[0], blocks[-1]
    head = "cut" if first.a > 0 else ("extra" if first.b > 0 else "ok")
    tail = "cut" if last.a + last.size < len(a) else ("extra" if last.b + last.size < len(b) else "ok")
    return {"sim": round(sim, 3), "head": head, "tail": tail, "heard": got}


def drop_stray_head(media_path: Path, s: float, e: float, hanzi: str, r: dict) -> tuple[float, dict]:
    """Cut a stray sound + pause off the clip's start, unless recognition then misses anything of the phrase."""
    ns = media.after_stray_head(media_path, s, e)
    if ns is None:
        return s, r
    r2 = verify_span(media_path, ns, e, hanzi)
    if r2["head"] != "ok" or r2["sim"] < r["sim"] or r2.get("by_context"):
        return s, r
    # Whisper can guess a missing first word from the rest of the phrase. If the first syllable really sounds
    # after `ns`, cutting deeper must lose it; if nothing changes, it was a guess → keep the clip as it is.
    want = textutil.syllables(hanzi)
    for deeper in (0.35, 0.45, 0.55):
        got = textutil.syllables(verify_span(media_path, ns + deeper, e, hanzi)["heard"])
        if got[:1] != want[:1] or len(got) < len(want):
            return ns, r2
    return s, r


def refine_items(media_path: Path, items: list[dict], log=print) -> None:
    """Adjust clip boundaries where the first/last syllable is clipped or a neighbour's syllable leaks in."""
    for it in items:
        s, e = float(it["clip_start"]), float(it["clip_end"])
        lo, hi = float(it.get("start", s)), float(it.get("end", e))   # word timings: don't cut into the phrase
        r = verify_span(media_path, s, e, it["hanzi"])
        for _ in range(6):
            if r["head"] == "ok" and r["tail"] == "ok":
                break
            ns, ne = s, e
            if r["head"] == "cut":
                ns = max(0.0, s - 0.15)
            elif r["head"] == "extra":
                # first snap to the word timestamp, then step inside (timings can be early), max 0.6 s
                ns = lo if s < lo - 0.02 else min(s + 0.1, lo + 0.6)
            if r["tail"] == "cut":
                ne = e + 0.2
            elif r["tail"] == "extra":
                ne = hi + 0.05 if e > hi + 0.07 else max(e - 0.1, hi - 0.3)
            if (ns, ne) == (s, e) or ne - ns < 0.5:
                break
            r2 = verify_span(media_path, ns, ne, it["hanzi"])
            # accept only if nothing got worse: similarity not lower, and we didn't cut into the phrase
            if r2["sim"] < r["sim"] or (r["head"] != "cut" and r2["head"] == "cut") \
                    or (r["tail"] != "cut" and r2["tail"] == "cut"):
                break
            s, e, r = ns, ne, r2
        # Energy envelope has the last word: let the last syllable decay fully (Whisper word ends are often
        # early) and start at the real voice onset (Whisper may "hear" a phantom neighbour word in leading
        # silence). Rejected only if recognition then loses a syllable or hears the next word.
        ns, ne = media.snap_to_speech(media_path, s, e, lo, hi,
                                      max_tail=0.15 if r["tail"] == "extra" else 0.45, max_head=0.4)
        if (ns, ne) != (s, e):
            r2 = verify_span(media_path, ns, ne, it["hanzi"])
            widened_head = ns < s - 0.01  # moving the start back may pull in a real neighbour word
            if r2["sim"] >= r["sim"] - 0.1 and not (r2["tail"] == "extra" and r["tail"] != "extra") \
                    and not (widened_head and r2["head"] == "extra" and r["head"] != "extra") \
                    and not (r2["head"] == "cut" and r["head"] != "cut") \
                    and not (r2["tail"] == "cut" and r["tail"] != "cut"):
                s, e, r = ns, ne, r2
            elif ne != e:  # keep at least the tail fix
                r3 = verify_span(media_path, s, ne, it["hanzi"])
                if r3["sim"] >= r["sim"] - 0.1 and not (r3["tail"] == "extra" and r["tail"] != "extra") \
                        and not (r3["tail"] == "cut" and r["tail"] != "cut"):
                    e, r = ne, r3
        s, r = drop_stray_head(media_path, s, e, it["hanzi"], r)
        it["clip_start"], it["clip_end"] = round(s, 3), round(e, 3)
        it["verify"] = r
        flag = "" if r["sim"] >= 0.8 and r["head"] == r["tail"] == "ok" else f"  <-- check ({r['head']}/{r['tail']})"
        if r.get("by_context"):
            flag = f"  (confirmed in context: {r['context']})"
        log(f"[verify] {r['sim']:.2f} {it['hanzi']} | heard: {r['heard']}{flag}")


# ------------------------------------------------------ subtitle files ---

_TS = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{3})|(\d{2}):(\d{2})[.,](\d{3})")


def _ts(s: str) -> float:
    m = _TS.search(s)
    if not m:
        raise ValueError(s)
    if m.group(1):
        h, mi, se, ms = m.group(1, 2, 3, 4)
    else:
        h, (mi, se, ms) = 0, m.group(5, 6, 7)
    return int(h) * 3600 + int(mi) * 60 + int(se) + int(ms) / 1000


def parse_subtitles(path: Path) -> dict:
    """SRT/VTT → transcript dict with segment timings (no word timings)."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    segs = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [l for l in block.split("\n") if l.strip()]
        for i, l in enumerate(lines):
            if "-->" in l:
                a, b = l.split("-->")[:2]
                body = " ".join(re.sub(r"<[^>]+>", "", x) for x in lines[i + 1:]).strip()
                if body:
                    segs.append({"start": _ts(a), "end": _ts(b.split()[0] if b.split() else b),
                                 "text": textutil.simplified(body), "avg_logprob": 0.0,
                                 "no_speech_prob": 0.0, "words": []})
                break
    return {"engine": "subtitles", "source": path.name, "segments": segs}


def subtitles_text(path: Path) -> str:
    return "".join(s["text"] for s in parse_subtitles(path)["segments"])
