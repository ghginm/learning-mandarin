"""Reading practice (page /reading): recognise in writing what is already known by ear.

Only expressions the learner understands by ear (latest listening check = understood, or already reviewed in Anki)
and the words inside them are shown, without pinyin; the original clip answers. Nothing here creates Anki cards or
counts towards the weekly minutes.

`reading_checks` is a plain log of answers; the state of a card (box, due date) is derived from it. One step per
day at most: the first answer of a day moves the box, later ones only repeat. Recognised = box ≥ 2, i.e. recognised
on two different days.

`annotate()` (`cn words`, also after `cn prepare`) prepares the words with Claude: `unit` = 1 for a real vocabulary
item, 0 for a segmentation chunk (我会, 用水), plus pinyin and meaning as used in the learner's phrases.
"""
from __future__ import annotations

import json
import random
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from . import config, db, textutil

INTERVALS = (0, 1, 3, 7, 16, 35, 60)       # days until the next show, by box
RECOGNISED = 2
SESSION = 10
MAX_DUE_WORDS = 4                           # old cards must not crowd out new words
MAX_PHRASES = 3
ROW_SHARE = 0.3                             # of the word cards: the word stands in a row with 1–2 other known words
STEPS = (50, 100, 200, 300, 500, 800, 1200, 2000, 3000)

# the learner understands this expression by ear
KNOWN = ("(e.status IN ('learning','familiar') OR (SELECT cc.understood FROM clip_checks cc "
         "WHERE cc.expression_id = e.id ORDER BY cc.checked_at DESC LIMIT 1) = 1)")


# ------------------------------------------------------------ known items ---

def known_phrases(con) -> list[dict]:
    return db.rows(con, "SELECT e.id, e.hanzi, e.pinyin, e.meaning_ru, e.meaning_en, (SELECT c.audio_path FROM clips c "
                        f"WHERE c.expression_id=e.id ORDER BY c.id LIMIT 1) audio_path FROM expressions e WHERE {KNOWN} "
                        "ORDER BY e.first_seen_at, e.id")


def known_words(con) -> list[dict]:
    """Real words (not chunks) of the known phrases, the most frequent first; `phrases` = expression ids."""
    out: dict[int, dict] = {}
    for r in db.rows(con, "SELECT w.*, e.id ex_id FROM words w JOIN expression_words ew ON ew.word_id=w.id "
                          f"JOIN expressions e ON e.id=ew.expression_id WHERE {KNOWN} AND COALESCE(w.unit,1)=1 "
                          "ORDER BY w.id, LENGTH(e.hanzi)"):
        ex = r.pop("ex_id")
        out.setdefault(r["id"], {**r, "phrases": []})["phrases"].append(ex)
    return sorted(out.values(), key=lambda w: (-len(w["phrases"]), w["id"]))


# ------------------------------------------------------------------ state ---

def _advance(st: dict | None, ok: bool, day: date) -> dict:
    st = st or {"box": 0, "day": None}
    box = st["box"]
    if ok:
        if st["day"] != day:
            box = min(box + 1, len(INTERVALS) - 1)
        due = day + timedelta(days=max(1, INTERVALS[box]))
    else:
        box = max(0, min(box, 3) - 2)       # a slip costs the recognised mark, not the whole history
        due = day
    return {"box": box, "day": day, "due": due}


def states(con) -> dict[tuple[str, int], dict]:
    out: dict = {}
    for r in db.rows(con, "SELECT kind, item_id, ok, checked_at FROM reading_checks ORDER BY id"):
        k = (r["kind"], r["item_id"])
        out[k] = _advance(out.get(k), bool(r["ok"]), datetime.fromisoformat(r["checked_at"]).date())
    return out


def check(con, kind: str, item_id: int, ok: bool) -> bool:
    table = {"word": "words", "phrase": "expressions"}.get(kind)
    if not table or not con.execute(f"SELECT 1 FROM {table} WHERE id=?", (item_id,)).fetchone():
        return False
    con.execute("INSERT INTO reading_checks(kind,item_id,ok,checked_at) VALUES(?,?,?,?)",
                (kind, item_id, int(ok), db.now()))
    con.commit()
    return True


# ---------------------------------------------------------------- session ---

def _word_audio() -> dict[str, str]:
    """The author's pronunciation of single words (slides.word_clips), only clips with nothing but the word in
    them; for the others the card plays the whole phrase."""
    out: dict[str, str] = {}
    for p in sorted(config.PREPARED.glob("*/vocab.json")):
        try:
            words = json.loads(p.read_text(encoding="utf-8")).get("words") or []
        except (OSError, ValueError):
            continue
        for w in words:
            if w.get("audio") and w.get("clean"):
                out.setdefault(textutil.norm(w["hanzi"]), config.media_url(w["audio"]))
    return out


def _media(path: str | None) -> str | None:
    return config.media_url(path.split("/", 1)[1]) if path else None


def _neighbours(w: dict, words: list[dict], seen: set[int]) -> list[str]:
    """1–2 other known words to stand next to `w`: sharing a character first, then already shown in reading."""
    pool = [x for x in words if x["hanzi"] != w["hanzi"]]
    random.shuffle(pool)
    pool.sort(key=lambda x: (not set(x["hanzi"]) & set(w["hanzi"]), x["id"] not in seen))
    n = random.choice((1, 2))
    near = pool[:1] if pool and set(pool[0]["hanzi"]) & set(w["hanzi"]) else []
    rest = [x for x in pool if x not in near and x["id"] in seen] or [x for x in pool if x not in near]
    return [x["hanzi"] for x in (near + random.sample(rest, min(2, len(rest))))[:n]]


def session(con, today: date | None = None, size: int = SESSION) -> dict:
    """Cards of one sitting: mostly words (due ones, then new ones) plus a few phrases whose words were already
    shown (due ones, then new ones); free places are filled with whatever else is due or new."""
    today = today or datetime.now().date()
    st = states(con)
    phrases = {p["id"]: p for p in known_phrases(con)}
    words = known_words(con)
    by_phrase: dict[int, list[int]] = {}
    for w in words:
        for e in w["phrases"]:
            by_phrase.setdefault(e, []).append(w["id"])
    items = {("word", w["id"]): w for w in words if w["card_ru"] or w["card_en"] or w["meaning_ru"] or w["meaning_en"]}
    items |= {("phrase", i): p for i, p in phrases.items()}

    due = sorted((k for k in items if k in st and st[k]["due"] <= today), key=lambda k: (st[k]["due"], st[k]["box"]))
    due_words, due_phrases = ([k for k in due if k[0] == kind] for kind in ("word", "phrase"))
    new_words = [k for k in items if k[0] == "word" and k not in st]
    picked = due_words[:MAX_DUE_WORDS]
    picked += new_words[:size - MAX_PHRASES - len(picked)]
    shown = {k[1] for k in st if k[0] == "word"} | {k[1] for k in picked}

    def share(i: int) -> float:
        ws = by_phrase.get(i) or []
        return sum(w in shown for w in ws) / len(ws) if ws else 0.0

    ready = sorted((i for i in phrases if ("phrase", i) not in st and share(i) >= 0.5), key=lambda i: -share(i))
    some_phrases = due_phrases + [("phrase", i) for i in ready]
    picked += some_phrases[:MAX_PHRASES]
    for k in due_words + new_words + some_phrases:
        if len(picked) >= size:
            break
        if k not in picked:
            picked.append(k)

    random.shuffle(picked)
    picked.sort(key=lambda k: k[0] == "phrase")   # words first, then the phrases they live in
    audio = _word_audio()
    cards = []
    for kind, i in picked:
        x = items[(kind, i)]
        if kind == "phrase":
            cards.append({"kind": kind, "id": i, "hanzi": x["hanzi"], "pinyin": x["pinyin"] or "",
                          "ru": x["meaning_ru"], "en": x["meaning_en"], "audio": _media(x["audio_path"])})
            continue
        ex = phrases[x["phrases"][0]]
        cards.append({"kind": kind, "id": i, "hanzi": x["hanzi"], "pinyin": x["card_pinyin"] or x["pinyin"] or "",
                      "ru": x["card_ru"] or x["meaning_ru"], "en": x["card_en"] or x["meaning_en"],
                      "audio": audio.get(textutil.norm(x["hanzi"])),
                      "ex": {"hanzi": ex["hanzi"], "pinyin": ex["pinyin"] or "", "ru": ex["meaning_ru"],
                             "en": ex["meaning_en"], "audio": _media(ex["audio_path"])}})
    # some words are to be found among others, not only on their own; better not at the very first meeting
    ws = [c for c in cards if c["kind"] == "word"]
    ws.sort(key=lambda c: (("word", c["id"]) not in st, random.random()))
    for c in ws[:round(len(ws) * ROW_SHARE)]:
        row = _neighbours(c, words, shown)
        if row:
            c["at"] = random.randint(0, len(row))
            c["row"] = row[:c["at"]] + [c["hanzi"]] + row[c["at"]:]
    later = [s["due"] for k, s in st.items() if k in items and s["due"] > today]
    return {"cards": cards, "next_due": min(later).isoformat() if later else None, "n_known": len(items)}


# --------------------------------------------------------------- progress ---

def _goal(n: int) -> int:
    return next((s for s in STEPS if s > n), n + 1000)


def progress(con) -> dict:
    """The three bars of the Progress page."""
    words = known_words(con)
    st = states(con)
    ph = known_phrases(con)
    read = sum(1 for w in words if st.get(("word", w["id"]), {}).get("box", 0) >= RECOGNISED)
    tried = sum(1 for w in words if ("word", w["id"]) in st)
    solid = con.execute("SELECT COUNT(*) FROM expressions WHERE status='familiar'").fetchone()[0]
    return {"heard": len(words), "heard_goal": _goal(len(words)), "read": read, "read_started": tried - read,
            "solid": solid, "phrases": len(ph)}


# ------------------------------------------------------------- annotation ---

SCHEMA = {"type": "object", "properties": {"words": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "integer"}, "unit": {"type": "boolean"}, "pinyin": {"type": "string"}, "ru": {"type": "string"},
    "en": {"type": "string"}}, "required": ["id", "unit", "pinyin", "ru", "en"]}}}, "required": ["words"]}

PROMPT = """Prepare word cards for a beginner learning Mandarin. Each line: id, a string cut out by automatic word
segmentation, and example phrases it comes from.

For every line return:
- unit: true if the string is one vocabulary item a learner would learn and count as a word: a word, a set compound
  or verb-object verb (起床, 刷牙, 洗脸, 热水), a particle, a measure word. false if it is merely a free combination
  of words that are items on their own (我会, 我要, 我用, 用水, 很渴, 要去, 坐在, 放在, 在哪里, 一杯, 喝完, 看手机,
  做早餐), a personal name, a number or a cut-off fragment.
- pinyin: tone marks, one word written together, neutral tones as in standard speech (dōngxi, chuānghu).
- ru, en: short translation (1-4 words) of the meaning it has in the example phrases; for particles a brief function.
  Several clearly different meanings in the examples: separate them with ";".

Return every id.

{items}
"""


def annotate(con, force: bool = False, log=print, batch: int = 100) -> int:
    """Fill unit/card_* of the words used in expressions (only new ones unless force). Returns the number done."""
    from . import enrich
    rows = db.rows(con, "SELECT w.id, w.hanzi, GROUP_CONCAT(e.hanzi, ' / ') ex FROM words w JOIN expression_words ew "
                        "ON ew.word_id=w.id JOIN expressions e ON e.id=ew.expression_id "
                        f"{'' if force else 'WHERE w.unit IS NULL'} GROUP BY w.id ORDER BY w.id")
    parts = [rows[i:i + batch] for i in range(0, len(rows), batch)]

    def ask(part: list[dict]) -> dict:
        return enrich.call_claude(PROMPT.format(items="\n".join(
            f"{r['id']}: {r['hanzi']} — {' / '.join(r['ex'].split(' / ')[:4])}" for r in part)), SCHEMA)

    n = 0
    with ThreadPoolExecutor(max_workers=3) as pool:   # the DB is only touched by this thread
        for k, (part, res) in enumerate(zip(parts, pool.map(ask, parts)), 1):
            ids = {r["id"] for r in part}
            for w in res.get("words") or []:
                if w["id"] in ids:
                    con.execute("UPDATE words SET unit=?, card_pinyin=?, card_ru=?, card_en=? WHERE id=?",
                                (int(w["unit"]), w["pinyin"].strip(), w["ru"].strip(), w["en"].strip(), w["id"]))
                    n += 1
            con.commit()
            log(f"[words] {k}/{len(parts)}")
    return n
