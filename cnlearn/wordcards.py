"""Anki cards for single words the learner keeps missing by ear (chosen by the learner, a few per week).

The word is never cut out of speech: the front plays 2-3 short native phrases that share it ("which word repeats?"),
the back shows the word and the phrases with the word highlighted. Examples come from the learner's phrases (already
met first, then the shortest) and from `data/word_examples.json`, extra phrases of the library picked by the agent:
  {"地方": [{"video": "yt_…", "start": 48.99, "end": 51.67, "hanzi": …, "pinyin": …, "meaning_ru": …, "meaning_en": …}]}
The examples are fixed when the card is made (`word_cards`), so a card doesn't change while it is being learned.
"""
from __future__ import annotations

import hashlib
import html
import json

from . import anki, config, db, media

MODEL = "CNL Word"
FIELDS = ["UID", "Word", "Audio", "Pinyin", "Meaning", "Meaning2", "Examples"]
EXTRA = config.DATA / "word_examples.json"
MIN_EXAMPLES, MAX_EXAMPLES = 2, 3

LABELS = {
    "ru": ("Слово на слух", "Какое важное слово повторяется во всех фразах? Что оно значит?"),
    "en": ("Word by ear", "Which key word is repeated in all the phrases? What does it mean?"),
}
CSS = anki.CSS + """
.ex { font-size: 17px; margin: 12px auto 0; max-width: 520px; }
.ex .zh { font-size: 23px; }
.ex b { color: #b5432f; }
.nightMode .ex b { color: #f08a72; }
.ex .tr { font-size: 14px; color: #8a8a8a; }
"""
FRONT = """<div class="kind">{kind} · 听词</div>
{{{{Audio}}}}
<div class="hint">{hint}</div>"""
BACK = """{{FrontSide}}
<hr id="answer">
<div class="hanzi">{{Word}}</div>
<div class="pinyin">{{Pinyin}}</div>
<div class="meaning">{{Meaning}}</div>
{{#Meaning2}}<div class="meaning2">{{Meaning2}}</div>{{/Meaning2}}
{{Examples}}"""


def _extra_examples(con, word: str, log=print) -> list[dict]:
    """Phrases from word_examples.json, cut from the video and checked like module clips."""
    from . import asr, sources
    out = []
    specs = json.loads(EXTRA.read_text(encoding="utf-8")).get(word, []) if EXTRA.exists() else []
    for s in specs:
        video = db.row(con, "SELECT * FROM videos WHERE key=?", (s["video"].replace("_", ":", 1),))
        if not video or word not in s["hanzi"]:
            log(f"[word] {word}: bad example skipped: {s['hanzi']}")
            continue
        it = {**s, "clip_start": max(0.0, s["start"] - 0.04), "clip_end": s["end"] + 0.04}
        src = sources.media_file(video)
        asr.refine_items(src, [it], log=log)
        v = it["verify"]
        if v["sim"] < 0.8 or v["head"] != "ok" or v["tail"] != "ok":
            log(f"[word] {word}: the clip doesn't match its text, skipped: {s['hanzi']}")
            continue
        name = hashlib.sha1(f"{s['video']}:{s['start']}:{s['hanzi']}".encode()).hexdigest()[:10]
        dest = config.MEDIA / s["video"] / "words" / f"{name}.mp3"
        media.cut_clip(src, it["clip_start"], it["clip_end"], dest)
        out.append({"key": f"w-{name}", "audio": config.rel_data(dest),
                    **{k: s.get(k) or "" for k in ("hanzi", "pinyin", "meaning_ru", "meaning_en")}})
    return out


def _examples(con, word: str, log=print) -> list[dict]:
    rows = db.rows(con, "SELECT e.*, MIN(c.audio_path) audio, c.end - c.start dur FROM expressions e "
                        "JOIN clips c ON c.expression_id=e.id JOIN module_items mi ON mi.clip_id=c.id "
                        "WHERE instr(e.hanzi, ?) > 0 GROUP BY e.id ORDER BY dur", (word,))
    rows = [r for r in rows if (config.DATA / r["audio"]).exists()]
    own = [{"expression_id": r["id"], "met": bool(r["first_seen_at"]),
            **{k: r[k] or "" for k in ("hanzi", "pinyin", "meaning_ru", "meaning_en")}} for r in rows]
    met = [e for e in own if e["met"]][:MAX_EXAMPLES]
    extra = _extra_examples(con, word, log) if len(met) < MAX_EXAMPLES else []
    out = (met + extra + [e for e in own if not e["met"]])[:MAX_EXAMPLES]
    return [{k: v for k, v in e.items() if k != "met"} for e in out]


def add(con, words: list[str], log=print) -> int:
    """Choose the examples of each word and store its card; the note itself is made by `sync`."""
    n = 0
    for word in dict.fromkeys(w.strip() for w in words if w.strip()):
        if db.row(con, "SELECT 1 FROM word_cards WHERE hanzi=?", (word,)):
            log(f"[word] {word}: the card exists already")
            continue
        w = db.row(con, "SELECT * FROM words WHERE hanzi=?", (word,))
        if not w:
            log(f"[word] {word}: not among the words of the modules, no card")
            continue
        ex = _examples(con, word, log)
        if len(ex) < MIN_EXAMPLES:
            log(f"[word] {word}: only {len(ex)} example(s), {MIN_EXAMPLES} needed — add some to {EXTRA.name}")
            continue
        con.execute("INSERT INTO word_cards(uid,hanzi,pinyin,meaning_ru,meaning_en,examples,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    ("cnlw-" + hashlib.sha1(word.encode()).hexdigest()[:10], word, w["card_pinyin"] or w["pinyin"],
                     w["card_ru"] or w["meaning_ru"], w["card_en"] or w["meaning_en"],
                     json.dumps(ex, ensure_ascii=False), db.now()))
        con.commit()
        log(f"[word] {word}: " + " | ".join(e["hanzi"] for e in ex))
        n += 1
    return n


def _ensure_model() -> None:
    kind, hint = LABELS.get(config.get("ui", "language"), LABELS["en"])
    tpl = {"Word": {"Front": FRONT.format(kind=kind, hint=hint), "Back": BACK}}
    if MODEL not in anki.invoke("modelNames"):
        anki.invoke("createModel", modelName=MODEL, inOrderFields=FIELDS, css=CSS, isCloze=False,
                    cardTemplates=[{"Name": n, **t} for n, t in tpl.items()])
    else:
        anki.invoke("updateModelTemplates", model={"name": MODEL, "templates": tpl})
        anki.invoke("updateModelStyling", model={"name": MODEL, "css": CSS})


def _payload(con, rec: dict) -> tuple[dict, list]:
    prim = config.get("content", "translation_primary")
    sec = config.get("content", "translation_secondary")
    files, blocks = [], []
    for e in json.loads(rec["examples"]):
        audio, key = e.get("audio"), e.get("key")
        if e.get("expression_id"):  # the current clip of the phrase (a module rebuild may have moved it)
            c = db.row(con, "SELECT c.audio_path, x.uid FROM clips c JOIN expressions x ON x.id=c.expression_id "
                            "WHERE x.id=? ORDER BY c.id LIMIT 1", (e["expression_id"],))
            if not c:
                continue
            audio, key = c["audio_path"], f"w-{c['uid']}"
        p = config.DATA / audio
        if not p.exists():
            continue
        # own copies of the media: replacing a phrase's clip deletes the old file of the phrase card
        files.append((f"cnl_{key}_{anki._fingerprint(p)}.mp3", p))
        zh = html.escape(e["hanzi"]).replace(rec["hanzi"], f"<b>{rec['hanzi']}</b>")
        tr = html.escape(e.get(f"meaning_{prim}") or e.get("meaning_en") or "")
        blocks.append(f'<div class="ex"><div class="zh">{zh}</div><div>{html.escape(e["pinyin"])}</div>'
                      f'<div class="tr">{tr}</div></div>')
    fields = {"UID": rec["uid"], "Word": rec["hanzi"], "Audio": "".join(f"[sound:{n}]" for n, _ in files),
              "Pinyin": rec["pinyin"] or "", "Meaning": rec[f"meaning_{prim}"] or rec["meaning_en"] or "",
              "Meaning2": (rec[f"meaning_{sec}"] or "") if sec else "", "Examples": "".join(blocks)}
    return fields, files


def sync(con, log=print) -> None:
    """Create or update the notes. Scheduling is never touched; a note deleted in Anki is not made again."""
    recs = db.rows(con, "SELECT * FROM word_cards ORDER BY id")
    if not recs:
        return
    _ensure_model()
    added = updated = 0
    for rec in recs:
        fields, files = _payload(con, rec)
        h = anki._hash(fields, files)
        if rec["note_id"] and rec["content_hash"] == h:
            continue
        note_id = rec["note_id"]
        if note_id and not anki.invoke("notesInfo", notes=[note_id])[0].get("noteId"):
            continue  # deleted by the learner
        note_id = note_id or next(iter(anki.invoke("findNotes", query=f'"UID:{rec["uid"]}"')), None)
        for name, p in files:
            anki.invoke("storeMediaFile", filename=name, path=str(p.resolve()))
        if note_id:
            anki.invoke("updateNoteFields", note={"id": note_id, "fields": fields})
            updated += 1
        else:
            note_id = anki.invoke("addNote", note={
                "deckName": anki.deck(), "modelName": MODEL, "fields": fields, "tags": ["cnl", "cnl::word"],
                "options": {"allowDuplicate": False, "duplicateScope": "collection"}})
            added += 1
        con.execute("UPDATE word_cards SET note_id=?, content_hash=?, synced_at=? WHERE id=?",
                    (note_id, h, db.now(), rec["id"]))
        con.commit()
    log(f"[anki] word cards: {added} added, {updated} updated, {len(recs)} in all")
