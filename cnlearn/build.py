"""Build (or rebuild) a module from data/prepared/<video>/selection.json. Idempotent.

Rules that protect learning history:
- an expression is identified by its normalized hanzi; its `uid` (used in Anki) is never recomputed;
- re-running never deletes expressions, clips' history, attempts or Anki notes;
- fields of an expression are updated only by the module that introduced it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config, db, media, sources, textutil


def selection_path(video_key: str) -> Path:
    return config.PREPARED / sources.safe_key(video_key) / "selection.json"


def _slugify(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return s[:40] or "module"


def module_slug(video: dict, sel: dict) -> str:
    topic = _slugify(sel["module"].get("topic") or sel["module"].get("title_en") or "")
    if video.get("episode") and video.get("level"):
        author = _slugify((video.get("author") or "src").split()[0])[:10]
        ep = video["episode"]
        ep_s = f"{int(ep):02d}" + ("p" if ep % 1 else "")
        return f"{author}-l{video['level']}-ep{ep_s}-{topic}"
    return f"{sources.safe_key(video['key']).replace('_', '-')[:20]}-{topic}"


def build(con, video_id: int) -> int:
    video = db.row(con, "SELECT * FROM videos WHERE id=?", (video_id,))
    sel = json.loads(selection_path(video["key"]).read_text(encoding="utf-8"))
    m = sel["module"]
    src_media = sources.media_file(video)
    with_video = media.has_video(src_media)

    existing = db.row(con, "SELECT m.* FROM modules m JOIN module_videos mv ON mv.module_id=m.id "
                           "WHERE mv.video_id=?", (video_id,))
    data = {"summary_ru": m.get("summary_ru", ""), "summary_en": m.get("summary_en", ""),
            "title_ru": m.get("title_ru"), "title_en": m.get("title_en"),
            "patterns": m.get("patterns") or [], "conversation": m.get("conversation") or {},
            "transcript_notes": m.get("transcript_notes", ""), "needs_review": sel.get("needs_review", False),
            "llm": sel.get("llm", False)}
    title = m.get("title_ru") or m.get("title_en") or video["title"]
    status = "draft" if sel.get("needs_review") else "ready"
    level = m.get("level") or video.get("level") or 1
    seq = video.get("sort_key") or (1_000_000 + video_id)
    if existing:
        mod_id = existing["id"]
        old = db.module_data(existing)
        old.update(data)
        con.execute("UPDATE modules SET title=?, title_zh=?, topic=?, level=?, seq=?, summary=?, data=?, status=?, "
                    "updated_at=? WHERE id=?",
                    (title, m.get("title_zh"), m.get("topic"), level, seq, m.get("summary_ru"),
                     json.dumps(old, ensure_ascii=False), status, db.now(), mod_id))
    else:
        slug = module_slug(video, sel)
        base, i = slug, 2
        while con.execute("SELECT 1 FROM modules WHERE slug=?", (slug,)).fetchone():
            slug, i = f"{base}-{i}", i + 1
        cur = con.execute(
            "INSERT INTO modules(slug,title,title_zh,topic,level,seq,summary,data,status,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (slug, title, m.get("title_zh"), m.get("topic"), level, seq, m.get("summary_ru"),
             json.dumps(data, ensure_ascii=False), status, db.now(), db.now()))
        mod_id = cur.lastrowid
        con.execute("INSERT INTO module_videos(module_id,video_id,position) VALUES(?,?,0)", (mod_id, video_id))
    if m.get("topic") and not video.get("topic"):
        con.execute("UPDATE videos SET topic=? WHERE id=?", (m.get("topic"), video_id))

    out_dir = config.MEDIA / sources.safe_key(video["key"])
    keep_expr_ids = []
    # core phrases (tier 1) + second-wave phrases that open after the first pass (tier 2)
    tiered = [(1, it) for it in sel["items"]] + [(2, it) for it in sel.get("extra_items") or []]
    # third wave: opens after the second pass, no Anki cards by default
    tiered += [(3, it) for it in sel.get("third_items") or []]
    for pos, (tier, it) in enumerate(tiered):
        hanzi = textutil.simplified(it["hanzi"]).strip()
        key = textutil.norm(hanzi)
        if not key:
            continue
        ex = db.row(con, "SELECT * FROM expressions WHERE hanzi_norm=?", (key,))
        if ex is None:
            uid = textutil.uid_for(hanzi)
            cur = con.execute(
                "INSERT INTO expressions(uid,hanzi,hanzi_norm,pinyin,meaning_ru,meaning_en,note,situation_ru,"
                "situation_en,kind,first_module_id,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uid, hanzi, key, it.get("pinyin") or textutil.pinyin(hanzi), it.get("meaning_ru"),
                 it.get("meaning_en"), it.get("note_ru"), it.get("situation_ru") or None,
                 it.get("situation_en") or None, "sentence" if textutil.han_count(hanzi) > 4 else "phrase",
                 mod_id, "new", db.now(), db.now()))
            ex_id, is_new = cur.lastrowid, 1
        else:
            ex_id = ex["id"]
            is_new = 1 if ex["first_module_id"] in (None, mod_id) else 0
            if ex["first_module_id"] in (None, mod_id):
                con.execute(
                    "UPDATE expressions SET hanzi=?, pinyin=?, meaning_ru=?, meaning_en=?, note=?, situation_ru=?, "
                    "situation_en=?, first_module_id=?, updated_at=? WHERE id=?",
                    (hanzi, it.get("pinyin") or ex["pinyin"], it.get("meaning_ru") or ex["meaning_ru"],
                     it.get("meaning_en") or ex["meaning_en"], it.get("note_ru") or ex["note"],
                     it.get("situation_ru") or ex["situation_ru"], it.get("situation_en") or ex["situation_en"],
                     mod_id, db.now(), ex_id))
        if it.get("note_en") and (ex is None or ex["first_module_id"] in (None, mod_id)):
            con.execute("UPDATE expressions SET note_en=? WHERE id=?", (it["note_en"], ex_id))
        keep_expr_ids.append(ex_id)
        uid = db.row(con, "SELECT uid FROM expressions WHERE id=?", (ex_id,))["uid"]

        # clip + frame (re-cut only when boundaries changed or files are missing)
        start, end = float(it["clip_start"]), float(it["clip_end"])
        audio = out_dir / f"{uid}.mp3"
        frame = out_dir / f"{uid}.jpg"
        clip = db.row(con, "SELECT * FROM clips WHERE video_id=? AND expression_id=?", (video_id, ex_id))
        moved = clip is None or abs(clip["start"] - start) > 0.01 or abs(clip["end"] - end) > 0.01
        if moved or not audio.exists():
            media.cut_clip(src_media, start, end, audio)
        has_frame = frame.exists()
        if with_video and (moved or not has_frame):
            has_frame = media.grab_frame(src_media, (it["start"] + it["end"]) / 2, frame)
        if clip is None:
            cur = con.execute(
                "INSERT INTO clips(expression_id,video_id,start,end,audio_path,frame_path,text_asr,asr_conf,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (ex_id, video_id, start, end, config.rel_data(audio), config.rel_data(frame) if has_frame else None,
                 it.get("text_asr"), it.get("asr_conf"), db.now()))
            clip_id = cur.lastrowid
        else:
            clip_id = clip["id"]
            con.execute("UPDATE clips SET start=?, end=?, audio_path=?, frame_path=?, text_asr=?, asr_conf=? "
                        "WHERE id=?", (start, end, config.rel_data(audio),
                                       config.rel_data(frame) if has_frame else None, it.get("text_asr"),
                                       it.get("asr_conf"), clip_id))
        if it.get("verify"):
            con.execute("UPDATE clips SET verify_sim=? WHERE id=?", (it["verify"].get("sim"), clip_id))
        con.execute(
            "INSERT INTO module_items(module_id,expression_id,clip_id,position,shadow,situation,is_new,tier) "
            "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(module_id,expression_id) DO UPDATE SET clip_id=excluded.clip_id, "
            "position=excluded.position, shadow=excluded.shadow, situation=excluded.situation, "
            "is_new=excluded.is_new, tier=excluded.tier",
            (mod_id, ex_id, clip_id, pos, int(bool(it.get("shadow"))), int(bool(it.get("situation_ru"))), is_new,
             tier))

        # vocabulary: key words (with meanings) + every segmented word (for novelty tracking)
        kws = {k["hanzi"]: k for k in it.get("key_words") or [] if k.get("hanzi")}
        for w in set(textutil.cut(hanzi)) | set(kws):
            k = kws.get(w, {})
            con.execute("INSERT OR IGNORE INTO words(hanzi,pinyin,meaning_ru,meaning_en,source,created_at) "
                        "VALUES(?,?,?,?,?,?)", (w, k.get("pinyin") or textutil.pinyin(w), k.get("meaning_ru"),
                                                 k.get("meaning_en"), "module", db.now()))
            if k:
                con.execute("UPDATE words SET pinyin=COALESCE(pinyin,?), meaning_ru=COALESCE(meaning_ru,?), "
                            "meaning_en=COALESCE(meaning_en,?) WHERE hanzi=?",
                            (k.get("pinyin"), k.get("meaning_ru"), k.get("meaning_en"), w))
            wid = con.execute("SELECT id FROM words WHERE hanzi=?", (w,)).fetchone()["id"]
            con.execute("INSERT OR IGNORE INTO expression_words(expression_id,word_id) VALUES(?,?)", (ex_id, wid))

    # items removed from the selection leave the module (expression, clip and Anki note are kept)
    if keep_expr_ids:
        q = ",".join("?" * len(keep_expr_ids))
        con.execute(f"DELETE FROM module_items WHERE module_id=? AND expression_id NOT IN ({q})",
                    (mod_id, *keep_expr_ids))
    prune_unused(con)
    con.commit()
    sources.set_status(con, video_id, "built", f"module {mod_id}, {len(keep_expr_ids)} expressions")
    from . import study
    study.unlock_extras(con, mod_id)  # module already past its first pass → extras open right away
    return mod_id


def prune_unused(con) -> int:
    """Drop expressions that left every module before ever being studied or sent to Anki (e.g. after reselect)."""
    orphans = db.rows(con, "SELECT e.id FROM expressions e WHERE e.first_seen_at IS NULL "
                           "AND NOT EXISTS (SELECT 1 FROM module_items mi WHERE mi.expression_id=e.id) "
                           "AND NOT EXISTS (SELECT 1 FROM anki_notes an WHERE an.expression_id=e.id)")
    for o in orphans:
        for c in db.rows(con, "SELECT * FROM clips WHERE expression_id=?", (o["id"],)):
            for p in (c["audio_path"], c["frame_path"]):
                if p:
                    (config.DATA / p).unlink(missing_ok=True)
        con.execute("DELETE FROM clips WHERE expression_id=?", (o["id"],))
        con.execute("DELETE FROM expression_words WHERE expression_id=?", (o["id"],))
        con.execute("DELETE FROM expressions WHERE id=?", (o["id"],))
    return len(orphans)
