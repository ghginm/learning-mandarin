"""AnkiConnect integration. Idempotent: notes are matched by the UID field, updates never touch scheduling."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

import requests

from . import config, db

MODEL = "CNL Expression"
FIELDS = ["UID", "Audio", "Hanzi", "Pinyin", "Meaning", "Meaning2", "Note", "Image", "Situation", "Source", "Link",
          "Module"]

CSS = """
.card { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; font-size: 20px;
  text-align: center; color: #1d1d1f; background: #fbfaf7; padding: 12px; }
.nightMode .card, .card.nightMode { color: #eee; background: #1e1e1e; }
.kind { font-size: 13px; letter-spacing: .08em; text-transform: uppercase; color: #8a8a8a; margin-bottom: 14px; }
.hint { font-size: 14px; color: #8a8a8a; margin-top: 14px; }
.hanzi { font-size: 38px; margin: 14px 0 4px; font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif; }
.pinyin { font-size: 21px; color: #b5432f; margin-bottom: 10px; }
.nightMode .pinyin { color: #f08a72; }
.meaning { font-size: 20px; }
.meaning2 { font-size: 15px; color: #777; margin-top: 4px; }
.note { font-size: 14px; color: #555; background: rgba(0,0,0,.04); border-radius: 8px; padding: 6px 10px;
  margin: 12px auto 0; max-width: 520px; }
.nightMode .note { color: #bbb; background: rgba(255,255,255,.06); }
.situation { font-size: 20px; max-width: 560px; margin: 10px auto; line-height: 1.45; }
.img img { max-width: 100%; max-height: 260px; border-radius: 10px; margin-top: 12px; }
.src { font-size: 12px; color: #999; margin-top: 14px; }
.src a { color: #999; }
"""

# card labels follow [ui] language (config); the Chinese part is always shown
LABELS = {
    "ru": {"listen": "Слушайте", "listen_hint": "Что сказано? Повторите вслух, потом откройте ответ.",
           "say": "Как сказать?", "say_hint": "Скажите вслух по-китайски."},
    "en": {"listen": "Listen", "listen_hint": "What was said? Repeat it out loud, then show the answer.",
           "say": "How do you say it?", "say_hint": "Say it out loud in Chinese."},
}

LISTEN_FRONT = """<div class="kind">{listen} · 听</div>
{{{{Audio}}}}
<div class="hint">{listen_hint}</div>"""

LISTEN_BACK = """{{FrontSide}}
<hr id="answer">
<div class="hanzi">{{Hanzi}}</div>
<div class="pinyin">{{Pinyin}}</div>
<div class="meaning">{{Meaning}}</div>
{{#Meaning2}}<div class="meaning2">{{Meaning2}}</div>{{/Meaning2}}
{{#Note}}<div class="note">{{Note}}</div>{{/Note}}
{{#Image}}<div class="img">{{Image}}</div>{{/Image}}
<div class="src">{{#Link}}<a href="{{Link}}">{{Source}}</a>{{/Link}}{{^Link}}{{Source}}{{/Link}}</div>"""

SITUATION_FRONT = """{{{{#Situation}}}}<div class="kind">{say} · 怎么说</div>
{{{{#Image}}}}<div class="img">{{{{Image}}}}</div>{{{{/Image}}}}
<div class="situation">{{{{Situation}}}}</div>
<div class="hint">{say_hint}</div>{{{{/Situation}}}}"""

SITUATION_BACK = """{{FrontSide}}
<hr id="answer">
<div class="hanzi">{{Hanzi}}</div>
<div class="pinyin">{{Pinyin}}</div>
<div class="meaning">{{Meaning}}</div>
{{Audio}}
<div class="src">{{#Link}}<a href="{{Link}}">{{Source}}</a>{{/Link}}{{^Link}}{{Source}}{{/Link}}</div>"""

def templates() -> dict:
    lab = LABELS.get(config.get("ui", "language"), LABELS["en"])
    return {
        "Listening": {"Front": LISTEN_FRONT.format(**lab), "Back": LISTEN_BACK},
        "Situation": {"Front": SITUATION_FRONT.format(**lab), "Back": SITUATION_BACK},
    }


class AnkiUnavailable(RuntimeError):
    pass


def invoke(action: str, timeout: float = 30, **params):
    try:
        r = requests.post(config.get("anki", "url"), json={"action": action, "version": 6, "params": params},
                          timeout=timeout)
    except requests.RequestException as e:
        raise AnkiUnavailable("Anki is not running or AnkiConnect is not installed") from e
    data = r.json()
    if data.get("error"):
        raise RuntimeError(f"AnkiConnect {action}: {data['error']}")
    return data.get("result")


def available() -> bool:
    try:
        invoke("version", timeout=2)
        return True
    except Exception:
        return False


def deck() -> str:
    return config.get("anki", "deck")


def ensure_setup() -> None:
    invoke("createDeck", deck=deck())
    if MODEL not in invoke("modelNames"):
        invoke("createModel", modelName=MODEL, inOrderFields=FIELDS, css=CSS, isCloze=False,
               cardTemplates=[{"Name": n, **t} for n, t in templates().items()])
    else:
        invoke("updateModelTemplates", model={"name": MODEL, "templates": templates()})
        invoke("updateModelStyling", model={"name": MODEL, "css": CSS})


def _fmt_t(t: float) -> str:
    return f"{int(t // 60)}:{int(t % 60):02d}"


def _tag(s: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_:" else "_" for ch in (s or "").strip().lower().replace(" ", "-"))


def note_payload(con, ex: dict) -> tuple[dict, list[str], list[tuple[str, Path]]]:
    """Fields, tags and media files for an expression (clip from the module that introduced it)."""
    clip = db.row(con, "SELECT c.*, v.url, v.title vtitle, v.author, v.series, v.episode, v.key vkey FROM clips c "
                       "JOIN videos v ON v.id=c.video_id JOIN module_items mi ON mi.clip_id=c.id "
                       "WHERE c.expression_id=? ORDER BY (mi.module_id = ?) DESC, c.id LIMIT 1",
                  (ex["id"], ex["first_module_id"]))
    mods = db.rows(con, "SELECT m.slug, m.topic, m.level, m.title, json_extract(m.data, '$.title_en') title_en "
                        "FROM module_items mi JOIN modules m "
                        "ON m.id=mi.module_id WHERE mi.expression_id=? ORDER BY m.seq", (ex["id"],))
    prim = config.get("content", "translation_primary")
    sec = config.get("content", "translation_secondary")
    meaning = ex.get(f"meaning_{prim}") or ex.get("meaning_en") or ""
    meaning2 = ex.get(f"meaning_{sec}") if sec else ""
    situation = ex.get(f"situation_{prim}") or ex.get("situation_en") or ""
    media_files: list[tuple[str, Path]] = []
    audio_field = image_field = source = link = ""
    if clip:
        a = config.DATA / clip["audio_path"]
        # content fingerprint in the name: phones re-download a changed clip only if its name changes
        fname = f"cnl_{ex['uid']}_{_fingerprint(a)}.mp3"
        media_files.append((fname, a))
        audio_field = f"[sound:{fname}]"
        if clip.get("frame_path") and (config.DATA / clip["frame_path"]).exists():
            iname = f"cnl_{ex['uid']}_{_fingerprint(config.DATA / clip['frame_path'])}.jpg"
            media_files.append((iname, config.DATA / clip["frame_path"]))
            image_field = f'<img src="{iname}">'
        ep = f" · EP{int(clip['episode']):02d}" if clip.get("episode") else ""
        source = f"{clip.get('author') or ''}{ep} · {_fmt_t(clip['start'])}".strip(" ·")
        if clip["vkey"].startswith("yt:"):
            link = f"https://youtu.be/{clip['vkey'][3:]}?t={int(clip['start'])}"
    fields = {"UID": ex["uid"], "Audio": audio_field, "Hanzi": ex["hanzi"], "Pinyin": ex.get("pinyin") or "",
              "Meaning": meaning, "Meaning2": meaning2 or "", "Note": ex.get("note") or "", "Image": image_field,
              "Situation": situation, "Source": source, "Link": link,
              "Module": ((mods[0]["title_en"] or mods[0]["title"]) if config.get("ui", "language") == "en"
                         else mods[0]["title"]) if mods else ""}
    tags = ["cnl"]
    for m in mods:
        tags.append(f"cnl::mod::{_tag(m['slug'])}")
        if m.get("topic"):
            tags.append(f"cnl::topic::{_tag(m['topic'])}")
        if m.get("level"):
            tags.append(f"cnl::level::{m['level']}")
    if clip and clip.get("author"):
        tags.append(f"cnl::src::{_tag(clip['author'])}")
    return fields, sorted(set(tags)), media_files


def _fingerprint(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()[:6] if p.exists() else "0"


def _media_names(fields: dict) -> set[str]:
    import re
    names = set()
    for v in fields.values():
        names |= set(re.findall(r"\[sound:(cnl_[^\]]+)\]", v)) | set(re.findall(r'src="(cnl_[^"]+)"', v))
    return names


def _hash(fields: dict, media_files) -> str:
    h = hashlib.sha1(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode())
    for name, p in media_files:
        st = p.stat() if p.exists() else None
        h.update(f"{name}:{st.st_size if st else 0}:{int(st.st_mtime) if st else 0}".encode())
    return h.hexdigest()


# Third-wave phrases (tier 3) get a card only when the learner asks for it, so the daily queue doesn't grow by itself.
# SQL condition on `expressions e`: has (or should have) a card.
WANTS_CARD = ("(COALESCE(e.anki_wanted, 0) = 1 "
              "OR EXISTS (SELECT 1 FROM module_items t WHERE t.expression_id = e.id AND t.tier <= 2) "
              "OR EXISTS (SELECT 1 FROM anki_notes n WHERE n.expression_id = e.id))")


def _module_started(con, ex: dict) -> bool:
    """The expression is open in some module: core phrase of a started module, or extra of a passed one."""
    from .study import ITEM_OPEN
    return bool(con.execute(f"SELECT 1 FROM module_items mi WHERE mi.expression_id=? AND ({ITEM_OPEN}) LIMIT 1",
                            (ex["id"],)).fetchone())


def retract_unused(con, log=print) -> int:
    """Delete notes for expressions that were dropped from every module (re-selection) while they were still
    waiting suspended: never activated, never studied, zero reviews in Anki. Anything with history is kept."""
    recs = db.rows(con, "SELECT an.*, e.hanzi FROM anki_notes an JOIN expressions e ON e.id=an.expression_id "
                        "WHERE an.activated=0 AND e.first_seen_at IS NULL AND COALESCE(e.anki_reps, 0)=0 "
                        "AND NOT EXISTS (SELECT 1 FROM module_items mi WHERE mi.expression_id=e.id)")
    n = 0
    for r in recs:
        if r["note_id"]:
            cards = invoke("findCards", query=f"nid:{r['note_id']}")
            info = invoke("cardsInfo", cards=cards) if cards else []
            if any(c.get("reps", 0) > 0 or c.get("queue", -1) != -1 for c in info):
                continue  # studied or unsuspended by the user: keep
            if cards:
                invoke("deleteNotes", notes=[r["note_id"]])
        con.execute("DELETE FROM anki_notes WHERE id=?", (r["id"],))
        log(f"[anki] retracted unused waiting note: {r['hanzi']}")
        n += 1
    return n


def sync_notes(con, module_id: int | None = None, log=print) -> dict:
    ensure_setup()
    if retract_unused(con, log):
        from . import build
        build.prune_unused(con)
        con.commit()
    q = ("SELECT DISTINCT e.* FROM expressions e JOIN module_items mi ON mi.expression_id=e.id"
         + f" WHERE {WANTS_CARD}" + (" AND mi.module_id=?" if module_id else "") + " ORDER BY e.id")
    exprs = db.rows(con, q, (module_id,) if module_id else ())
    stats = {"added": 0, "updated": 0, "unchanged": 0, "linked": 0}
    suspend_new = config.get("anki", "suspend_until_started")
    for ex in exprs:
        fields, tags, media_files = note_payload(con, ex)
        h = _hash(fields, media_files)
        rec = db.row(con, "SELECT * FROM anki_notes WHERE uid=?", (ex["uid"],))
        note_id = rec["note_id"] if rec else None
        old_media: set[str] = set()
        if note_id:
            info = invoke("notesInfo", notes=[note_id])[0]
            if not info.get("noteId"):
                note_id = None  # deleted in Anki by the user → look up again / re-add
            else:
                old_media = _media_names({k: v.get("value", "") for k, v in (info.get("fields") or {}).items()})
        if not note_id:
            found = invoke("findNotes", query=f'"UID:{ex["uid"]}"')
            if found:
                note_id = found[0]
                stats["linked"] += 1
        for name, p in media_files:
            if p.exists() and (not rec or rec["content_hash"] != h or not note_id):
                invoke("storeMediaFile", filename=name, path=str(p.resolve()))
        if note_id:
            if rec and rec["content_hash"] == h and rec["note_id"] == note_id:
                stats["unchanged"] += 1
            else:
                invoke("updateNoteFields", note={"id": note_id, "fields": fields})
                stats["updated"] += 1
                for stale in old_media - _media_names(fields):  # replaced clip/frame: drop the old file
                    invoke("deleteMediaFile", filename=stale)
            invoke("addTags", notes=[note_id], tags=" ".join(tags))
            activated = rec["activated"] if rec else int(_module_started(con, ex))
            if not activated and suspend_new:
                # a field update can generate a new card (e.g. Situation filled in): keep it waiting too
                fresh = invoke("findCards", query=f"nid:{note_id} is:new -is:suspended")
                if fresh:
                    invoke("suspend", cards=fresh)
        else:
            note_id = invoke("addNote", note={"deckName": deck(), "modelName": MODEL, "fields": fields, "tags": tags,
                                              "options": {"allowDuplicate": False, "duplicateScope": "collection"}})
            stats["added"] += 1
            activated = 1
            if suspend_new and not _module_started(con, ex):
                cards = invoke("findCards", query=f"nid:{note_id}")
                if cards:
                    invoke("suspend", cards=cards)
                activated = 0
        con.execute("INSERT INTO anki_notes(expression_id,card_kind,uid,note_id,content_hash,activated,synced_at) "
                    "VALUES(?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET note_id=excluded.note_id, "
                    "content_hash=excluded.content_hash, activated=excluded.activated, synced_at=excluded.synced_at",
                    (ex["id"], "note", ex["uid"], note_id, h, activated, db.now()))
        con.commit()
    log(f"[anki] {stats}")
    return stats


def activate_module(con, module_id: int) -> int:
    """Unsuspend cards that were suspended by us because the module hadn't been started."""
    from .study import ITEM_OPEN
    recs = db.rows(con, "SELECT DISTINCT an.* FROM anki_notes an JOIN module_items mi ON mi.expression_id=an.expression_id "
                        f"WHERE mi.module_id=? AND an.activated=0 AND an.note_id IS NOT NULL AND ({ITEM_OPEN})",
                   (module_id,))
    if not recs:
        return 0
    nids = ",".join(str(r["note_id"]) for r in recs)
    cards = invoke("findCards", query=f"nid:{nids}")
    if cards:
        invoke("unsuspend", cards=cards)
    con.executemany("UPDATE anki_notes SET activated=1 WHERE id=?", [(r["id"],) for r in recs])
    con.commit()
    return len(cards or [])


def module_card_state(con, module_id: int) -> dict:
    """Counts for the dashboard (works offline from the DB; live numbers when Anki is running)."""
    total = con.execute("SELECT COUNT(*) FROM module_items mi JOIN expressions e ON e.id=mi.expression_id "
                        f"WHERE mi.module_id=? AND {WANTS_CARD}", (module_id,)).fetchone()[0]
    recs = db.rows(con, "SELECT an.* FROM anki_notes an JOIN module_items mi ON mi.expression_id=an.expression_id "
                        "WHERE mi.module_id=?", (module_id,))
    return {"total": total, "synced": len(recs), "active": sum(r["activated"] for r in recs),
            "waiting": sum(1 for r in recs if not r["activated"])}


def refresh_status(con) -> int:
    """Pull interval/reps from Anki and derive each expression's learning status."""
    recs = db.rows(con, "SELECT an.note_id, an.expression_id FROM anki_notes an WHERE an.note_id IS NOT NULL")
    by_note: dict[int, dict] = {}
    for i in range(0, len(recs), 200):
        chunk = recs[i:i + 200]
        cards = invoke("findCards", query="nid:" + ",".join(str(r["note_id"]) for r in chunk))
        if not cards:
            continue
        for c in invoke("cardsInfo", cards=cards):
            agg = by_note.setdefault(c["note"], {"interval": 0, "reps": 0})
            agg["interval"] = max(agg["interval"], c.get("interval", 0))
            agg["reps"] += c.get("reps", 0)
    n = 0
    for r in recs:
        agg = by_note.get(r["note_id"])
        if not agg:
            continue
        con.execute("UPDATE expressions SET anki_interval=?, anki_reps=?, anki_checked_at=? WHERE id=?",
                    (agg["interval"], agg["reps"], db.now(), r["expression_id"]))
        n += 1
    con.commit()
    update_statuses(con)
    save_days(con, review_days())
    return n


def review_days() -> list[tuple[str, int, float]]:
    """(day, answers, minutes) from Anki's review log. Anki itself counts at most 60 s per answer."""
    out: dict[str, list] = {}
    for d in invoke("deckNames"):
        if not d.startswith(deck()):     # the deck, its subdecks and custom-study decks named after it
            continue
        for r in invoke("cardReviews", deck=d, startID=0):
            x = out.setdefault(datetime.fromtimestamp(r[0] / 1000).strftime("%Y-%m-%d"), [0, 0])
            x[0] += 1
            x[1] += r[7]
    return [(day, n, round(ms / 60000, 1)) for day, (n, ms) in sorted(out.items())]


def save_days(con, days: list) -> None:
    con.executemany("INSERT INTO anki_days(day,reviews,minutes) VALUES(?,?,?) ON CONFLICT(day) DO UPDATE SET "
                    "reviews=excluded.reviews, minutes=excluded.minutes WHERE excluded.reviews >= anki_days.reviews", days)
    con.commit()


def update_statuses(con) -> None:
    """new → introduced (module studied) → learning (reviewed in Anki) → familiar (interval ≥ 21 days)."""
    con.execute("""UPDATE expressions SET status = CASE
        WHEN first_seen_at IS NULL THEN 'new'
        WHEN COALESCE(anki_interval,0) >= 21 THEN 'familiar'
        WHEN COALESCE(anki_reps,0) > 0 THEN 'learning'
        ELSE 'introduced' END""")
    con.commit()


def due_counts() -> dict:
    d = deck()
    return {"due": len(invoke("findCards", query=f'"deck:{d}" is:due')),
            "new": len(invoke("findCards", query=f'"deck:{d}" is:new -is:suspended')),
            "reviewed_today": invoke("getNumCardsReviewedToday")}


def reviewing() -> bool:
    """Is a card open in Anki on this PC right now? (a sync would throw the learner out of the review)"""
    try:
        return bool(invoke("guiCurrentCard"))
    except Exception:
        return False


def sync_ankiweb() -> None:
    invoke("sync", timeout=120)


def open_review() -> None:
    invoke("guiDeckReview", name=deck())


def browse(query: str) -> None:
    invoke("guiBrowse", query=query)


def anki_exe() -> Path | None:
    cands = [config.get("anki", "exe"),
             os.path.expandvars(r"%LOCALAPPDATA%\Programs\Anki\anki.exe"),
             r"C:\Program Files\Anki\anki.exe"]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    return None


def launch() -> bool:
    exe = anki_exe()
    if not exe:
        return False
    subprocess.Popen([str(exe)], creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_PROCESS_GROUP
    return True
