"""Selection + enrichment of candidate expressions.

Uses Claude Code headless (`claude -p`) with a JSON schema. Falls back to a heuristic selection with
automatic pinyin (no translations) if the CLI is unavailable; the module is then marked as needing review.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config, db, media, textutil

KW = {"type": "object", "properties": {
    "hanzi": {"type": "string"}, "pinyin": {"type": "string"},
    "meaning_ru": {"type": "string"}, "meaning_en": {"type": "string"}},
    "required": ["hanzi", "pinyin", "meaning_ru", "meaning_en"]}

SCHEMA = {
    "type": "object",
    "properties": {
        "title_ru": {"type": "string"}, "title_en": {"type": "string"}, "title_zh": {"type": "string"},
        "topic": {"type": "string"}, "level": {"type": "integer"}, "summary_ru": {"type": "string"},
        "summary_en": {"type": "string"},
        "expressions": {"type": "array", "items": {"type": "object", "properties": {
            "candidate_id": {"type": "string"}, "trim_to": {"type": "string"},
            "hanzi": {"type": "string"}, "pinyin": {"type": "string"},
            "meaning_ru": {"type": "string"}, "meaning_en": {"type": "string"}, "note_ru": {"type": "string"},
            "note_en": {"type": "string"}, "key_words": {"type": "array", "items": KW}, "shadow": {"type": "boolean"},
            "situation_ru": {"type": "string"}, "situation_en": {"type": "string"}},
            "required": ["candidate_id", "hanzi", "pinyin", "meaning_ru", "meaning_en", "key_words", "shadow",
                         "situation_ru"]}},
        "patterns": {"type": "array", "items": {"type": "object", "properties": {
            "pattern": {"type": "string"}, "pattern_en": {"type": "string"}, "meaning_ru": {"type": "string"},
            "meaning_en": {"type": "string"}, "example_zh": {"type": "string"}},
            "required": ["pattern", "pattern_en", "meaning_ru", "meaning_en", "example_zh"]}},
        "conversation": {"type": "object", "properties": {
            "goal_ru": {"type": "string"}, "topic_ru": {"type": "string"},
            "goal_en": {"type": "string"}, "topic_en": {"type": "string"},
            "questions_zh": {"type": "array", "items": {"type": "string"}},
            "vocabulary_zh": {"type": "array", "items": {"type": "string"}}},
            "required": ["goal_ru", "topic_ru", "goal_en", "topic_en", "questions_zh", "vocabulary_zh"]},
        "transcript_notes": {"type": "string"},
    },
    "required": ["title_ru", "title_en", "title_zh", "topic", "level", "summary_ru", "summary_en", "expressions",
                 "patterns",
                 "conversation"],
}

INSTRUCTIONS = """You are preparing a study module from a Mandarin comprehensible-input video for a learner of SPOKEN Mandarin.
Learner: native {native} speaker, reads English; level: {level} (knows pinyin and tones, roughly HSK 1–2 basics: greetings, 我是/我想/我会/我在, numbers, dates, simple questions with 吗/呢/什么/哪儿).

Video: "{title}" ({author}).

You get (1) the full ASR transcript with timestamps; (2) candidate clips: each is an exact time span of the ORIGINAL audio and its ASR text. Cards will play exactly that audio, so text must match it.

TASK: choose {n} candidates (allowed range {n_lo}–{n_hi}) most useful for this learner:
- short, complete, natural sentences or reusable chunks; everyday high-frequency vocabulary;
- constructions reusable in many situations; slightly above the learner's level (i+1);
- not near-duplicates of each other; not already in the learner's known expressions (list below);
- candidates repeated in the video (×N) are usually key phrases — prefer them;
- avoid fragments, filler, names, and anything whose ASR text looks wrong or garbled.
STRICT — never choose a candidate that:
- trails off or ends with a dangling word after a comma ("我刚刚起床，我", "喝水，喝") or starts with the tail of the previous sentence ("手机，现在我…");
- contains a stutter/self-repetition ("我，我正在…", "我用我用…");
- is a subordinate clause that only makes sense with a continuation ("我起床的时候" alone);
- is a bare noun / noun phrase / single word ("灰尘", "脏的衣服") — a card must be something one can SAY;
- glues two unrelated sentences ("我来擦镜子这是窗户", "欢迎来到我的频道这是镜子") — unless you trim it (below);
- is longer than ~20 characters or clearly above beginner level.
Never add "……" or other marks of incompleteness: if a candidate needs them, it is a fragment — skip it. Prefer a shorter candidate that covers just the complete sentence (several overlapping variants are usually offered).

TRIMMING: if a candidate contains one good complete sentence plus extra material (a second unrelated sentence, a leading word from the previous sentence like "右手，这是我的左手", a dangling tail), set trim_to to the exact contiguous part of the candidate's ASR text to keep (same characters as the ASR text); the audio will be re-cut to that part, and hanzi/pinyin/meanings must describe only that part. Otherwise trim_to = "".

For each chosen candidate:
- hanzi: the candidate text with ONLY obvious ASR errors fixed (wrong homophone characters), simplified, natural punctuation. Never paraphrase or add/remove words.
- pinyin: tone marks, words separated by spaces, sentence capitalised, punctuation kept (e.g. "Wǒ xiǎng hē kāfēi."). Citation tones (no sandhi marks); get polyphones right (了 le/liǎo, 还 hái/huán, 得 de/děi…).
- meaning_ru / meaning_en: natural translation of the whole phrase.
- note_ru: optional, ≤ 90 characters: what is useful to notice (a construction, a measure word). "" if nothing.
  note_en: the same note in English ("" if note_ru is "").
- key_words: 1–4 important words with pinyin and short meanings.
- shadow: true for about {s} phrases best for shadowing (clear speech, good rhythm, 2–6 s).
- situation_ru: for the 3–5 MOST reusable expressions only, one Russian sentence describing a real-life situation that should make the learner say this expression (e.g. "Друг спрашивает, что ты будешь пить утром. Скажи, что хочешь кофе."). "" for the rest. situation_en: same in English.

Also return:
- title_ru, title_en, title_zh: short module title ("Утренняя рутина" / "Morning routine" / "早上的习惯").
- topic: 1–3 English words. level: 1–5 difficulty for a beginner (1 easiest).
- summary_ru: 1–2 sentences about what happens in the video; summary_en: the same in English.
- patterns: 2–5 grammar constructions the video uses, each with meaning_ru and an example_zh from the video.
  pattern is written with Russian placeholders ("把 + предмет + глагол"); pattern_en is the same with English
  placeholders ("把 + object + verb"); meaning_en is meaning_ru in English.
- conversation: goal_ru (what the learner should be able to do in a 10-minute talk on this topic), topic_ru,
  goal_en / topic_en (the same in English),
  questions_zh: 6–8 simple questions a partner could ask the learner about their OWN life on this topic, using the video's vocabulary (each ≤ 12 characters),
  vocabulary_zh: 8–15 words from the video useful for that conversation.
- transcript_notes: brief note on transcript quality issues you noticed ("" if none).

Learner's known expressions (do not choose these again):
{known_exprs}

Learner's known words (from notes and earlier modules; new words outside this list are fine but keep 0–3 new words per phrase):
{known_words}

{slides}Reference subtitles from the uploader or user (may help to fix ASR errors; can be empty):
{reference}

FULL TRANSCRIPT:
{transcript}

CANDIDATES (id [clip length] ×times-in-video text | new words):
{candidates}
"""


def _fmt_t(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


def build_prompt(video: dict, tr: dict, cands: list[dict], known_words: list[str], known_exprs: list[str],
                 reference: str = "", vocab: dict | None = None) -> str:
    n = config.get("content", "expressions_per_video")
    lines = [f"[{_fmt_t(s['start'])}] {s['text']}" for s in tr["segments"]]
    cl = [f"{c['id']} [{c['clip_end'] - c['clip_start']:.1f}s] ×{c['count']} {c['text']}"
          + (f" | new: {' '.join(c['new_words'])}" if c["new_words"] else "") for c in cands]
    return INSTRUCTIONS.format(
        level=config.get("learner", "level"), title=video.get("title") or "", author=video.get("author") or "",
        n=n, n_lo=max(4, n - 2), n_hi=n + 2, s=config.get("content", "shadowing_per_module"),
        native=config.get("learner", "native_language") or "English",
        known_exprs="、".join(known_exprs[-200:]) or "(none yet)",
        known_words="、".join(known_words[:600]) or "(none)",
        reference=(reference or "")[:6000], transcript="\n".join(lines)[:20000], candidates="\n".join(cl),
        slides=slides_block(vocab))


def _vocab_words(vocab: dict | None, section: str | None = None) -> list[dict]:
    return [w for w in (vocab or {}).get("words") or [] if section is None or w.get("section") == section]


def missing_key_words(vocab: dict | None, phrases: list[str], spoken: str = "") -> list[dict]:
    """Core slide words that none of `phrases` uses (and, if `spoken` is given, that the video actually says)."""
    text = "".join(phrases)
    return [w for w in _vocab_words(vocab, "core") if w["hanzi"] not in text and (not spoken or w["hanzi"] in spoken)]


def slides_block(vocab: dict | None, covered: list[str] | None = None, only: bool = False) -> str:
    """Prompt section with the author's slide vocabulary (enrich: whole list; extras: core words still uncovered)."""
    if not vocab:
        return ""
    core, extra = _vocab_words(vocab, "core"), _vocab_words(vocab, "extra")
    fmt = lambda ws: "、".join(f"{w['hanzi']} ({w.get('meaning_en', '')})" for w in ws)
    if covered is not None:
        miss = missing_key_words(vocab, covered)
        if not miss:
            return ""
        if only:
            return ("THIS RUN IS ONLY ABOUT the author's KEY VOCABULARY (from the video's slides) that no module phrase "
                    "uses yet. Choose only phrases that use one of these words, and only if such a phrase is worth "
                    "learning by itself; choose nothing for a word whose phrases are all weak:\n"
                    f"{fmt(miss)}\n\n")
        return ("The author's KEY VOCABULARY slides list these core words that the core phrases do NOT use yet — "
                "prefer good phrases that use them (still only phrases that are worth learning by themselves):\n"
                f"{fmt(miss)}\n\n")
    out = ("The author ends the video with vocabulary slides. These are the episode's KEY words: together the "
           "chosen phrases should use as many of them as fits naturally (a phrase is still chosen for being useful "
           "and complete, not just for containing a key word).\n"
           f"Key vocabulary: {fmt(core)}\n")
    if extra:
        out += f"Extra vocabulary (lower priority): {fmt(extra)}\n"
    pats = vocab.get("patterns") or []
    if pats:
        out += "Key sentence patterns: " + "; ".join(p["pattern"] for p in pats) + "\n"
    return out + "\n"


def promote(cands: list[dict], vocab: dict | None, n: int, extra: int = 40) -> list[dict]:
    """Top-n candidates by score, plus up to `extra` lower-ranked ones that contain the author's key words."""
    top = cands[:n]
    keys = [w["hanzi"] for w in _vocab_words(vocab) if len(w["hanzi"]) >= 1]
    if not keys:
        return top
    more = [c for c in cands[n:] if any(k in c["text"] for k in keys)]
    return top + more[:extra]


def call_claude(prompt: str, schema: dict, timeout: int = 900, images: list[Path] | None = None) -> dict:
    """Headless `claude -p` with a JSON schema. `images`: files Claude may look at (only the Read tool is enabled,
    in a scratch folder holding copies of them; the prompt should name them by file name)."""
    exe = shutil.which(config.get("llm", "command")) or config.get("llm", "command")
    tools = ["--tools", "Read", "--allowedTools", "Read"] if images else ["--tools", ""]
    cmd = [exe, "-p", "--output-format", "json", *tools, "--no-session-persistence",
           "--json-schema", json.dumps(schema)]
    if config.get("llm", "model"):
        cmd += ["--model", config.get("llm", "model")]
    config.CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=config.CACHE) as d:
        for img in images or []:
            shutil.copy(img, Path(d) / Path(img).name)
        p = subprocess.run(cmd, creationflags=media.NO_WINDOW, input=prompt, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, cwd=d if images else str(config.CACHE))
    if p.returncode != 0:
        raise RuntimeError(f"claude -p failed ({p.returncode}): {(p.stderr or p.stdout)[-600:]}")
    out = json.loads(p.stdout)
    if isinstance(out, dict) and out.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(out.get('result'))[:600]}")
    for key in ("structured_output", "structuredOutput"):
        if isinstance(out, dict) and isinstance(out.get(key), dict):
            return out[key]
    res = out.get("result") if isinstance(out, dict) else out
    if isinstance(res, dict):
        return res
    text = str(res).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def known_lists(con, video_id: int | None = None) -> tuple[list[str], list[str]]:
    """Known words / expressions, excluding what only this very video introduced (so re-selection is unbiased)."""
    vid = video_id or -1
    words = [r["hanzi"] for r in con.execute(
        "SELECT hanzi FROM words w WHERE COALESCE(w.source,'') != 'module' OR w.first_seen_at IS NOT NULL "
        "OR EXISTS (SELECT 1 FROM expression_words ew JOIN clips c ON c.expression_id=ew.expression_id "
        "           WHERE ew.word_id=w.id AND c.video_id != ?) ORDER BY id", (vid,))]
    exprs = [r["hanzi"] for r in con.execute(
        "SELECT hanzi FROM expressions e WHERE NOT EXISTS "
        "(SELECT 1 FROM clips c WHERE c.expression_id=e.id AND c.video_id=?) ORDER BY id", (vid,))]
    return words, exprs


def _items_from(result_exprs: list[dict], by_id: dict, tr: dict | None = None, log=print) -> list[dict]:
    from . import candidates
    items = []
    seen = set()
    for e in result_exprs:
        c = by_id.get(e.get("candidate_id"))
        if not c or c["id"] in seen:
            continue
        seen.add(c["id"])
        hanzi = textutil.simplified(e.get("hanzi") or c["text"]).strip()
        span = {k: c[k] for k in ("start", "end", "clip_start", "clip_end")}
        text_asr = c["text"]
        keep = (e.get("trim_to") or "").strip()
        if keep and tr and textutil.norm(keep) != textutil.norm(c["text"]):
            t = candidates.trim_span(tr, c["start"], c["end"], keep)
            if t:
                span, text_asr = t, keep
                log(f"[select] trimmed {c['text']} -> {keep}")
            else:
                log(f"[select] can't trim {c['text']} -> {keep}; skipped")
                continue
        items.append({
            "candidate_id": c["id"], **span, "text_asr": text_asr, "asr_conf": c["conf"],
            "hanzi": hanzi, "pinyin": e.get("pinyin") or textutil.pinyin(hanzi),
            "meaning_ru": e.get("meaning_ru", ""), "meaning_en": e.get("meaning_en", ""),
            "note_ru": e.get("note_ru", ""), "note_en": e.get("note_en", ""), "key_words": e.get("key_words") or [],
            "shadow": bool(e.get("shadow")), "situation_ru": e.get("situation_ru", ""),
            "situation_en": e.get("situation_en", ""),
        })
    return items


POOL = 120  # candidates shown to Claude (sorted by heuristic score; useful phrases often rank 50–150)


def select(con, video: dict, tr: dict, cands: list[dict], reference: str = "", vocab: dict | None = None) -> dict:
    n = config.get("content", "expressions_per_video")
    by_id = {c["id"]: c for c in cands}
    words, exprs = known_lists(con, video.get("id"))
    sel = {"video_key": video["key"], "created_at": db.now(), "llm": False, "needs_review": True,
           "module": {}, "items": []}
    use_llm = config.get("llm", "enabled")
    if use_llm:
        pool = promote([c for c in cands if not c["known_expression"]], vocab, POOL)
        prompt = build_prompt(video, tr, pool, words, exprs, reference, vocab)
        try:
            print(f"[enrich] asking Claude to select from {len(pool)} candidates…", flush=True)
            res = call_claude(prompt, SCHEMA)
            sel["items"] = _items_from(res.get("expressions") or [], by_id, tr)
            sel["module"] = {k: res.get(k) for k in ("title_ru", "title_en", "title_zh", "topic", "level",
                                                     "summary_ru", "summary_en", "patterns", "conversation",
                                                     "transcript_notes")}
            sel["llm"] = True
            sel["needs_review"] = len(sel["items"]) < max(4, n - 4)
        except Exception as e:
            print(f"[enrich] LLM step failed, using heuristic selection: {e}", flush=True)
    if not sel["items"]:
        top = [c for c in cands if not c["known_expression"]][:n]
        sel["items"] = _items_from([{"candidate_id": c["id"], "shadow": i < config.get("content",
                                                                                        "shadowing_per_module")}
                                    for i, c in enumerate(top)], by_id)
        sel["module"] = {"title_en": video.get("title"), "title_ru": video.get("title"), "title_zh": "",
                         "topic": "", "level": video.get("level") or 1, "summary_ru": "", "patterns": [],
                         "conversation": {}}
    # make sure enough phrases are marked for shadowing
    want = config.get("content", "shadowing_per_module")
    marked = [i for i in sel["items"] if i["shadow"]]
    for it in sorted((i for i in sel["items"] if not i["shadow"]),
                     key=lambda i: abs((i["clip_end"] - i["clip_start"]) - 3.5)):
        if len(marked) >= want:
            break
        it["shadow"] = True
        marked.append(it)
    return sel


# ------------------------------------------------- English backfill ---

TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary_en": {"type": "string"},
        "notes": {"type": "array", "items": {"type": "object", "properties": {
            "i": {"type": "integer"}, "note_en": {"type": "string"}}, "required": ["i", "note_en"]}},
        "patterns": {"type": "array", "items": {"type": "object", "properties": {
            "i": {"type": "integer"}, "pattern_en": {"type": "string"}, "meaning_en": {"type": "string"}},
            "required": ["i", "pattern_en", "meaning_en"]}},
        "goal_en": {"type": "string"}, "topic_en": {"type": "string"},
    },
    "required": ["summary_en", "notes", "patterns", "goal_en", "topic_en"],
}

TRANSLATE_INSTRUCTIONS = """Translate the Russian texts of a Mandarin study module into natural, concise English for the
learner's dashboard. Keep all Chinese characters, pinyin and punctuation like 「」/«» content as is; translate only the
Russian. In `pattern` strings, replace Russian placeholders with English ones ("把 + предмет + глагол" →
"把 + object + verb"). Keep the same item index `i`.

{data}
"""


def needs_english(sel: dict) -> bool:
    m = sel.get("module") or {}
    return bool(m.get("summary_ru")) and not m.get("summary_en")


def translate_selection(sel: dict) -> None:
    """Add English versions of summary, notes, patterns and conversation goal/topic (in place)."""
    m = sel.setdefault("module", {})
    conv = m.get("conversation") or {}
    data = {
        "summary_ru": m.get("summary_ru", ""),
        "notes": [{"i": i, "note_ru": it["note_ru"]} for i, it in enumerate(sel["items"]) if it.get("note_ru")],
        "patterns": [{"i": i, "pattern": p.get("pattern", ""), "meaning_ru": p.get("meaning_ru", "")}
                     for i, p in enumerate(m.get("patterns") or [])],
        "goal_ru": conv.get("goal_ru", ""), "topic_ru": conv.get("topic_ru", ""),
    }
    res = call_claude(TRANSLATE_INSTRUCTIONS.format(data=json.dumps(data, ensure_ascii=False, indent=1)),
                      TRANSLATE_SCHEMA, timeout=300)
    m["summary_en"] = res.get("summary_en", "")
    for n in res.get("notes") or []:
        if 0 <= n.get("i", -1) < len(sel["items"]):
            sel["items"][n["i"]]["note_en"] = n.get("note_en", "")
    pats = m.get("patterns") or []
    for p in res.get("patterns") or []:
        if 0 <= p.get("i", -1) < len(pats):
            pats[p["i"]]["pattern_en"] = p.get("pattern_en", "")
            pats[p["i"]]["meaning_en"] = p.get("meaning_en", "")
    if conv:
        conv["goal_en"] = res.get("goal_en", "")
        conv["topic_en"] = res.get("topic_en", "")


# ------------------------------------------------------ extra phrases ---
# A second wave per module: 5–6 more phrases (up to 8 if more are genuinely important) that open after the
# first pass, so repeat passes bring new material instead of only the same 10 phrases.

EXTRA_SCHEMA = {
    "type": "object",
    "properties": {"expressions": SCHEMA["properties"]["expressions"]},
    "required": ["expressions"],
}

EXTRA_INSTRUCTIONS = """You are adding a SECOND WAVE of phrases to an existing study module built from a Mandarin comprehensible-input video.
Learner: native {native} speaker, reads English; level: {level}. The learner has already studied the module's core phrases (below);
the extra phrases open on the second pass through the same video.

Video: "{title}" ({author}).

TASK: choose {n_lo}–{n_mid} more candidates; choose up to {n_hi} only if there really are more phrases that are
important for everyday life. Priority:
1. everyday actions, states and needs central to the video's topic that the core set MISSED (e.g. in a morning
   routine: washing the face, lying in bed, being thirsty — "我会洗脸", "我躺在床上", "我很渴");
2. phrases with high-frequency words not covered yet (就是, 比较, 当然, 准备, 一般, 之前, 更, 好像…);
3. useful questions/answers and reusable constructions.
{slides}Must NOT repeat or nearly repeat a core phrase or a known expression (a shorter/longer variant of the same sentence
counts as a repeat). Same quality rules as the core set:
- short, complete, natural sentences one can SAY; ≤ ~20 characters; 0–3 new words;
- never: dangling words after a comma, stutters, bare subordinate clauses, bare nouns, two glued sentences
  (unless trimmed), filler about the channel ("我们下个视频见", "你的大脑会自动学习");
- prefer the cleanest of several overlapping variants; never add "……".
TRIMMING: if a candidate has one good complete sentence plus extra material, set trim_to to the exact contiguous
part of the ASR text to keep; hanzi/pinyin/meanings then describe only that part. Otherwise trim_to = "".

For each chosen candidate (same fields as the core set):
- hanzi: candidate text with ONLY obvious ASR errors fixed; simplified; natural punctuation; no paraphrasing.
- pinyin: tone marks, words separated by spaces, capitalised, punctuation kept; citation tones; polyphones right.
- meaning_ru / meaning_en; note_ru (≤ 90 chars, "" if nothing) and note_en; key_words: 1–4 words.
- shadow: true for at most 2 phrases best for shadowing.
- situation_ru / situation_en: only for 1–2 very reusable phrases, "" for the rest.

Core phrases of this module (already studied — don't repeat):
{core}

Learner's known expressions from other modules (don't repeat):
{known_exprs}

Learner's known words: {known_words}

FULL TRANSCRIPT:
{transcript}

CANDIDATES (id [clip length] ×times-in-video text | new words):
{candidates}
"""


THIRD_TASK = """You are adding a THIRD WAVE of phrases: they open on the third pass through the same video, only for listening and repeating
(no flashcards). The aim is that no useful phrase of the video is missed.

Video: "{title}" ({author}).

TASK: go through the whole transcript and choose EVERY remaining candidate that is worth knowing, up to {n_hi}. There is no
minimum: a video whose useful phrases are already taken gives 3–5, a rich one {n_hi}. Don't pad with weak ones.
Worth knowing:
1. sentences the learner could say or hear in everyday life: actions, states, wishes, questions, offers, short
   dialogue lines, reactions (你想喝这个吗？, 放回去, 早餐已经准备好了, 我感觉到有一点热);
2. reusable constructions (一边…一边…, 不够, 已经…了, 需要…, V一下…);
3. a different situation or verb for words that are already known.
Not worth it: "这是X / 这个是X" naming of a thing (unless X is a very common word no phrase has yet; at most 2),
counting, and variants of a phrase the learner already has with only the noun changed.
"""


def third_wave_size(video: dict) -> int:
    """Upper limit of the third wave: about one phrase per minute of video, 10–20."""
    return max(10, min(20, round((video.get("duration") or 600) / 60)))


def _overlaps(a: str, b: str) -> bool:
    return bool(a and b) and (a in b or b in a)


def select_extras(con, video: dict, tr: dict, cands: list[dict], sel: dict, log=print,
                  vocab: dict | None = None, topup: bool = False, third: bool = False) -> list[dict]:
    """Second-wave phrases for a module (not yet refined against the audio).
    third: the third wave instead (everything useful that the first two left).
    topup: keep the existing extras and only look for phrases with key slide words no phrase uses yet (1–3)."""
    if not config.get("llm", "enabled"):
        return []
    by_id = {c["id"]: c for c in cands}
    words, exprs = known_lists(con, video.get("id"))
    core = [it["hanzi"] for it in sel["items"] + (sel.get("extra_items") or [] if topup or third else [])]
    if topup:
        spoken = "".join(s["text"] for s in tr["segments"])
        if not missing_key_words(vocab, core, spoken):
            return []
        cands = [c for c in cands if any(w["hanzi"] in c["text"] for w in missing_key_words(vocab, core))]
    taken = {textutil.norm(h) for h in core} | {textutil.norm(e) for e in exprs}

    def repeats(k: str) -> bool:
        if third:  # a longer sentence that merely contains a known short one is new material
            return any(k in t or (t in k and len(k) - len(t) <= 2) for t in taken if len(t) >= 2)
        return any(_overlaps(k, t) for t in taken if len(t) >= 2)
    pool = promote([c for c in cands if not repeats(textutil.norm(c["text"]))], vocab, 400 if third else 150)
    if not pool:
        return []
    lines = [f"[{_fmt_t(s['start'])}] {s['text']}" for s in tr["segments"]]
    cl = [f"{c['id']} [{c['clip_end'] - c['clip_start']:.1f}s] ×{c['count']} {c['text']}"
          + (f" | new: {' '.join(c['new_words'])}" if c.get("new_words") else "") for c in pool]
    template, size = EXTRA_INSTRUCTIONS, {"n_lo": 5, "n_mid": 6, "n_hi": 8}
    if third:
        head, rest = template.split("You are adding a SECOND WAVE", 1)[0], template.split("{slides}Must NOT", 1)[1]
        template = (head + THIRD_TASK + "Learner: native {native} speaker, reads English; level: {level}.\n{slides}Must NOT"
                    + rest.replace("at most 2 phrases best for shadowing", "at most 5 phrases best for shadowing"))
        size = {"n_hi": third_wave_size(video)}
    prompt = template.format(
        native=config.get("learner", "native_language") or "English", level=config.get("learner", "level"),
        title=video.get("title") or "", author=video.get("author") or "",
        **({"n_lo": 0, "n_mid": 2, "n_hi": 3} if topup else size),
        core="\n".join(f"- {h}" for h in core), known_exprs="、".join(exprs[-250:]) or "(none)",
        known_words="、".join(words[:600]) or "(none)", transcript="\n".join(lines)[:20000], candidates="\n".join(cl),
        slides=slides_block(vocab, covered=core, only=topup))
    log(f"[extras] asking Claude for {'third-wave' if third else 'extra'} phrases from {len(pool)} candidates…")
    res = call_claude(prompt, EXTRA_SCHEMA)
    items = _items_from(res.get("expressions") or [], by_id, tr, log=log)
    # final guard against near-duplicates (also among the extras themselves)
    out = []
    for it in items:
        k = textutil.norm(it["hanzi"])
        if repeats(k):
            log(f"[extras] skipped near-duplicate: {it['hanzi']}")
            continue
        taken.add(k)
        out.append(it)
    return out[:3 if topup else size["n_hi"]]
