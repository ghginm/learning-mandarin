"""Data quality checks (`cn check`). Errors = must fix; warnings = worth a look."""
from __future__ import annotations

from collections import Counter

from . import anki, config, db, media, textutil


def run(con, deep: bool = False, with_anki: bool = True) -> dict:
    errors: list[str] = []
    warns: list[str] = []
    min_d = config.get("content", "clip_min_sec")
    max_d = config.get("content", "clip_max_sec")

    # expressions & clips
    exprs = db.rows(con, "SELECT * FROM expressions")
    for e in exprs:
        tag = f"[{e['uid']} {e['hanzi']}]"
        if not e["pinyin"]:
            errors.append(f"{tag} no pinyin")
        if not (e["meaning_ru"] or e["meaning_en"]):
            warns.append(f"{tag} no translation")
        if textutil.norm(e["hanzi"]) != e["hanzi_norm"]:
            warns.append(f"{tag} hanzi edited since creation (uid kept: OK)")
    clips = db.rows(con, "SELECT c.*, e.hanzi, e.uid FROM clips c JOIN expressions e ON e.id=c.expression_id")
    for c in clips:
        tag = f"[{c['uid']} {c['hanzi']}]"
        p = config.DATA / c["audio_path"]
        if not p.exists():
            errors.append(f"{tag} audio file missing: {c['audio_path']}")
            continue
        d = c["end"] - c["start"]
        if d < min_d - 0.2 or d > max_d + 0.6:
            warns.append(f"{tag} clip length {d:.1f}s outside {min_d}–{max_d}s")
        if c.get("verify_sim") is not None and c["verify_sim"] < 0.75:
            warns.append(f"{tag} audio re-check similarity {c['verify_sim']:.2f} — text may not match clip")
        if c["asr_conf"] is not None and c["asr_conf"] < 0.6:
            warns.append(f"{tag} low ASR confidence {c['asr_conf']:.2f} — check text against audio")
        if deep:
            tail = media.decode_16k(p)[-2400:]
            if len(tail) and float(abs(tail).max()) > 0.01:  # cut_clip always ends with 0.3 s of silence
                errors.append(f"{tag} clip breaks off without its silent tail (stale file? delete it and run cn build)")
            v = media.volume_stats(p)
            if v["mean"] is not None and v["mean"] < -35:
                errors.append(f"{tag} nearly silent clip (mean {v['mean']} dB)")
            if v["max"] is not None and v["max"] >= 0.0:
                warns.append(f"{tag} clipping (max {v['max']} dB)")
        if c["frame_path"] and not (config.DATA / c["frame_path"]).exists():
            warns.append(f"{tag} frame file missing")

    # near-duplicates: one expression contained in another
    norms = [(e["hanzi_norm"], e["hanzi"]) for e in exprs]
    for i, (a, ha) in enumerate(norms):
        for b, hb in norms[i + 1:]:
            if len(a) >= 3 and len(b) >= 3 and (a in b or b in a):
                warns.append(f"near-duplicate expressions: {ha} / {hb}")

    # modules
    for m in db.rows(con, "SELECT * FROM modules WHERE status != 'archived'"):
        n = con.execute("SELECT COUNT(*) FROM module_items WHERE module_id=? AND tier <= 1", (m["id"],)).fetchone()[0]
        s = con.execute("SELECT COUNT(*) FROM module_items WHERE module_id=? AND shadow=1", (m["id"],)).fetchone()[0]
        if n < 6 or n > 14:
            warns.append(f"module {m['slug']}: {n} expressions (target 8–12)")
        if s < 3:
            warns.append(f"module {m['slug']}: only {s} shadowing phrases")
        if m["status"] == "draft":
            warns.append(f"module {m['slug']}: draft — needs review (translations / selection)")
        if not db.module_data(m).get("conversation"):
            warns.append(f"module {m['slug']}: no conversation context")

    for v in db.rows(con, "SELECT key, title, status_detail FROM videos WHERE status='failed'"):
        warns.append(f"video failed: {v['key']} {v['title']}: {(v['status_detail'] or '')[:160]}")

    # Anki consistency
    anki_info = "skipped"
    if with_anki and anki.available():
        recs = db.rows(con, "SELECT * FROM anki_notes")
        missing = [e for e in db.rows(con, "SELECT DISTINCT e.uid, e.hanzi FROM expressions e JOIN module_items mi "
                                           f"ON mi.expression_id=e.id WHERE {anki.WANTS_CARD}") if e["uid"] not in {r["uid"] for r in recs}]
        for e in missing:
            warns.append(f"[{e['uid']} {e['hanzi']}] not in Anki yet (cn anki sync)")
        all_notes = anki.invoke("findNotes", query="tag:cnl")
        uids = Counter()
        if all_notes:
            for info in anki.invoke("notesInfo", notes=all_notes):
                uid = info["fields"].get("UID", {}).get("value")
                uids[uid] += 1
        for uid, n in uids.items():
            if n > 1:
                errors.append(f"duplicate Anki notes for {uid}: {n}")
        known = {r["note_id"] for r in recs} | {r["note_id"] for r in con.execute("SELECT note_id FROM word_cards")}
        orphans = [n for n in all_notes or [] if n not in known]
        if orphans:
            warns.append(f"{len(orphans)} Anki notes tagged cnl are not linked in the DB")
        gone = [r for r in recs if r["note_id"] and r["note_id"] not in set(all_notes or [])]
        for r in gone:
            warns.append(f"[{r['uid']}] note {r['note_id']} no longer in Anki (deleted?) — sync will re-add")
        anki_info = f"{len(all_notes or [])} notes checked"
    elif with_anki:
        anki_info = "Anki not running — Anki checks skipped"
    # copies of the hosted progress on this PC
    if config.get("remote", "host") and config.get("server", "role") != "remote":
        from datetime import datetime
        f = config.BACKUPS / "server" / "last_ok.txt"
        age = (datetime.now().timestamp() - f.stat().st_mtime) / 86400 if f.exists() else None
        if age is None or age > 3:
            warns.append("no copy of the site's database " + ("yet" if age is None else f"for {age:.0f} days")
                         + " — run `cn remote backup`, check the scheduled task")

    return {"errors": errors, "warnings": warns, "anki": anki_info, "expressions": len(exprs), "clips": len(clips)}
