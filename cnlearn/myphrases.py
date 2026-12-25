"""The learner's own phrases: things they found useful outside the modules, grouped into blocks for practice.

Paste a table (hanzi / pinyin / translation [/ comment], tab- or space-separated, header lines are skipped) → Claude fills
missing pinyin/translations and sorts the phrases into logical blocks (existing ones or new). Without the LLM (the
hosted copy) the phrases go to the chosen block (or "Misc") with automatic pinyin and are marked `pending`;
`regroup_pending` (run by `cn remote sync` on the PC) sorts them later.

Phrases and blocks carry the learner's own comments (`note`: a construction, a usage tip), shown on the block
page and after the answer in the practice run. A comment pasted after the translation is split off by Claude.

Text only: there is no native audio for these phrases, and no synthetic Chinese voice is used (audio-first rule).
"""
from __future__ import annotations

import re

from . import config, db, textutil

HAN = re.compile(r"[㐀-鿿]")
CYR = re.compile(r"[А-Яа-яЁё]")
SENT_END = re.compile(r"[.!?。！？](?=\s)")
LAT = re.compile(r"[A-Za-zāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜü]")

SCHEMA = {"type": "object", "properties": {
    "new_sets": {"type": "array", "items": {"type": "object", "properties": {
        "key": {"type": "string"}, "title_ru": {"type": "string"}, "title_en": {"type": "string"}},
        "required": ["key", "title_ru", "title_en"]}},
    "items": {"type": "array", "items": {"type": "object", "properties": {
        "i": {"type": "integer"}, "pinyin": {"type": "string"}, "meaning_ru": {"type": "string"},
        "meaning_en": {"type": "string"}, "note": {"type": "string"}, "set": {"type": "string"}},
        "required": ["i", "pinyin", "meaning_ru", "meaning_en", "note", "set"]}}},
    "required": ["new_sets", "items"]}

PROMPT = """A beginner learner of spoken Mandarin (native {native}) collects useful phrases outside the course.
Prepare the new phrases below for practice.

For each phrase (by index i):
- pinyin: tone marks, words separated by spaces, capitalised first letter, as in "Wǒ hěn kě". If the learner gave
  pinyin, keep it unless it is wrong (fix tones/polyphones).
- meaning_ru, meaning_en: short natural translations. If the learner gave a translation, keep its meaning (fix only
  obvious mistakes) and translate it into the other language.
- note: if the learner's translation also carries a comment (a grammar explanation, a usage tip — e.g. "Это я
  приготовил. Конструкция 是……的 здесь подчёркивает…"), move that comment here verbatim and keep only the translation
  itself in meaning_ru/meaning_en. Otherwise "". Never write comments of your own.
- set: the logical block for practising it together — an existing block as "id:<id>" if it fits well, otherwise
  "new:<key>" with the block described in new_sets. Group by situation/meaning, so that one block is a natural
  mini-lesson of 3–12 related phrases (e.g. "Thirst and drinking", "Saying who made something"). Phrases the
  learner pasted together (same group number) usually belong together, but split a group if it mixes topics.
  Don't create a block for a single phrase if an existing block fits.
{forced}
Existing blocks:
{sets}

New phrases (i. [group] hanzi | learner's pinyin | learner's translation):
{items}
"""


def parse(text: str) -> list[dict]:
    """Rows of a pasted table → [{hanzi, pinyin, meaning, group}]. Header/empty lines start a new group."""
    out, group, gap = [], 0, True
    for line in (text or "").splitlines():
        cells = [c.strip() for c in re.split(r"\t+|\s{2,}|\s+[|—–]\s+|\s+-\s+", line.strip()) if c.strip() not in ("", "-", "—", "–")]
        han = [c for c in cells if HAN.search(c)]
        if not han:
            gap = True  # header ("Китайский Пиньинь Перевод") or blank line
            continue
        if gap:
            group += 1
            gap = False
        hanzi = han[0]
        rest = [c for c in cells if c is not hanzi]
        pinyin = next((c for c in rest if LAT.search(c) and not CYR.search(c)), "")
        other = [c for c in rest if c is not pinyin]
        meaning = other[0] if other else ""
        note = " ".join(other[1:])  # a 4th column = the learner's comment
        m = SENT_END.search(meaning)
        if m and HAN.search(meaning[m.end():]) and not HAN.search(meaning[:m.end()]):
            # "Это я приготовил. Конструкция 是……的 …": a comment glued to the translation
            meaning, note = meaning[:m.end()].strip(), " ".join(x for x in (meaning[m.end():].strip(), note) if x)
        out.append({"hanzi": hanzi, "pinyin": pinyin, "meaning": meaning, "note": note, "group": group})
    return out


def sets(con) -> list[dict]:
    return db.rows(con, "SELECT s.*, (SELECT COUNT(*) FROM my_phrases p WHERE p.set_id = s.id) n "
                        "FROM phrase_sets s ORDER BY s.position, s.id")


def phrases(con, set_id: int) -> list[dict]:
    return db.rows(con, "SELECT * FROM my_phrases WHERE set_id = ? ORDER BY position, id", (set_id,))


def _new_set(con, title_ru: str, title_en: str = "") -> int:
    pos = (db.row(con, "SELECT MAX(position) m FROM phrase_sets") or {}).get("m") or 0
    cur = con.execute("INSERT INTO phrase_sets(title_ru, title_en, position, created_at) VALUES(?,?,?,?)",
                      (title_ru.strip() or "—", (title_en or title_ru).strip(), pos + 1, db.now()))
    return cur.lastrowid


def _insert(con, set_id: int, it: dict, pending: bool = False) -> None:
    pos = (db.row(con, "SELECT MAX(position) m FROM my_phrases WHERE set_id=?", (set_id,)) or {}).get("m") or 0
    con.execute("INSERT INTO my_phrases(set_id, hanzi, pinyin, meaning_ru, meaning_en, note, position, created_at, "
                "pending) VALUES(?,?,?,?,?,?,?,?,?)",
                (set_id, it["hanzi"], it.get("pinyin") or "", it.get("meaning_ru") or "", it.get("meaning_en") or "",
                 it.get("note") or "", pos + 1, db.now(), int(pending)))


def add(con, text: str, target: str = "auto", new_title: str = "") -> dict:
    """Add pasted phrases. target: "auto" (Claude sorts into blocks), "<set id>", or "new" (+ new_title)."""
    items = parse(text)
    have = {textutil.norm(r["hanzi"]) for r in db.rows(con, "SELECT hanzi FROM my_phrases")}
    fresh, seen = [], set()
    for it in items:
        k = textutil.norm(it["hanzi"])
        if k and k not in have and k not in seen:
            seen.add(k)
            fresh.append(it)
    res = {"added": 0, "duplicates": len(items) - len(fresh), "sets": []}
    if not fresh:
        return res
    forced_id = None
    if target == "new":
        forced_id = _new_set(con, new_title or "Новый блок", new_title)
    elif target.isdigit() and db.row(con, "SELECT id FROM phrase_sets WHERE id=?", (int(target),)):
        forced_id = int(target)

    llm = None
    if config.get("llm", "enabled"):
        from . import enrich
        ex = sets(con)
        prompt = PROMPT.format(
            native=config.get("learner", "native_language") or "English",
            forced=(f"All phrases go to block id:{forced_id} (set = \"id:{forced_id}\").\n" if forced_id else ""),
            sets="\n".join(f"id:{s['id']} {s['title_en'] or s['title_ru']} — "
                           + "、".join(p["hanzi"] for p in phrases(con, s["id"])[:8]) for s in ex) or "(none)",
            items="\n".join(f"{i}. [{it['group']}] {it['hanzi']} | {it['pinyin']} | {it['meaning']}"
                            for i, it in enumerate(fresh)))
        try:
            llm = enrich.call_claude(prompt, SCHEMA, timeout=300)
        except Exception as e:  # fall back to the plain import below
            print(f"[phrases] LLM step failed: {e}", flush=True)

    new_ids: dict[str, int] = {}
    if llm:
        for ns in llm.get("new_sets") or []:
            if not forced_id:
                new_ids[ns["key"]] = _new_set(con, ns["title_ru"], ns["title_en"])
        by_i = {r["i"]: r for r in llm.get("items") or []}
    else:
        by_i = {}
    fallback = None
    for i, it in enumerate(fresh):
        r = by_i.get(i) or {}
        sid = forced_id
        if not sid:
            ref = r.get("set") or ""
            if ref.startswith("id:") and ref[3:].isdigit():
                sid = int(ref[3:])
            elif ref.startswith("new:") and ref[4:] in new_ids:
                sid = new_ids[ref[4:]]
        if not sid:
            fallback = fallback or _new_set(con, "Разное", "Misc")
            sid = fallback
        cyr = bool(CYR.search(it["meaning"]))
        own, note = it["meaning"], it.get("note") or ""
        if (r.get("note") or "").strip():  # Claude split a comment off the learner's translation
            own = r.get("meaning_ru" if cyr else "meaning_en") or own
            note = " ".join(x for x in (r["note"].strip(), note) if x)
        _insert(con, sid, {
            "hanzi": it["hanzi"],
            "pinyin": r.get("pinyin") or it["pinyin"] or textutil.pinyin(it["hanzi"]),
            # the learner's own translation is kept verbatim; Claude only fills the other language
            "meaning_ru": (own if cyr and own else r.get("meaning_ru") or ""),
            "meaning_en": (own if not cyr and own else r.get("meaning_en") or ""),
            "note": note},
            pending=llm is None and target == "auto")
        res["added"] += 1
        if sid not in res["sets"]:
            res["sets"].append(sid)
    # drop blocks Claude proposed but didn't use
    for sid in new_ids.values():
        if not db.row(con, "SELECT 1 x FROM my_phrases WHERE set_id=?", (sid,)):
            con.execute("DELETE FROM phrase_sets WHERE id=?", (sid,))
    con.commit()
    return res


def update(con, phrase_id: int, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("hanzi", "pinyin", "meaning_ru", "meaning_en", "note", "set_id")}
    if allowed:
        con.execute(f"UPDATE my_phrases SET {', '.join(k + '=?' for k in allowed)} WHERE id=?",
                    (*allowed.values(), phrase_id))
        con.commit()


def delete(con, phrase_id: int) -> None:
    con.execute("DELETE FROM my_phrases WHERE id=?", (phrase_id,))
    con.commit()


def rename_set(con, set_id: int, title_ru: str, title_en: str = "") -> None:
    con.execute("UPDATE phrase_sets SET title_ru=?, title_en=? WHERE id=?",
                (title_ru.strip(), (title_en or title_ru).strip(), set_id))
    con.commit()


def set_note(con, set_id: int, note: str) -> None:
    con.execute("UPDATE phrase_sets SET note=? WHERE id=?", ((note or "").strip(), set_id))
    con.commit()


def delete_set(con, set_id: int) -> None:
    con.execute("DELETE FROM my_phrases WHERE set_id=?", (set_id,))
    con.execute("DELETE FROM phrase_sets WHERE id=?", (set_id,))
    con.commit()


def practiced(con, set_id: int) -> None:
    con.execute("UPDATE phrase_sets SET practiced_at=?, times_practiced=times_practiced+1 WHERE id=?",
                (db.now(), set_id))
    con.commit()


def regroup_pending(con, log=print) -> int:
    """Phrases added without Claude (on the hosted copy): sort them into blocks now. Returns how many."""
    rows = db.rows(con, "SELECT * FROM my_phrases WHERE pending = 1 ORDER BY id")
    if not rows or not config.get("llm", "enabled"):
        return 0
    text = "\n".join("\t".join([r["hanzi"], r["pinyin"] or "-", r["meaning_ru"] or r["meaning_en"] or "-"]
                               + ([r["note"]] if r["note"] else [])) for r in rows)
    old_sets = {r["set_id"] for r in rows}
    con.execute(f"DELETE FROM my_phrases WHERE id IN ({','.join(str(r['id']) for r in rows)})")
    res = add(con, text, "auto")
    if not res["added"]:  # Claude failed: put them back as they were
        for r in rows:
            _insert(con, r["set_id"], dict(r), pending=True)
        con.commit()
        return 0
    for sid in old_sets:  # the "Misc" block they waited in, if now empty
        if not db.row(con, "SELECT 1 x FROM my_phrases WHERE set_id=?", (sid,)):
            con.execute("DELETE FROM phrase_sets WHERE id=?", (sid,))
    con.commit()
    log(f"[phrases] sorted {res['added']} phrase(s) added on the site")
    return res["added"]
