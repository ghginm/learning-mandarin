"""Content preparation pipeline: download → transcript → candidates → selection → module → Anki."""
from __future__ import annotations

import html
import json
import re
import zipfile
from pathlib import Path

from . import anki, asr, build, candidates, config, db, enrich, slides, sources, textutil

READY_FOR_PREP = ("queued", "downloaded", "transcribed", "selected")


def transcript_path(video: dict) -> Path:
    return config.TRANSCRIPTS / f"{sources.safe_key(video['key'])}.json"


def get_transcript(con, video: dict, media_path: Path, log=print, force: bool = False) -> tuple[dict, str]:
    """Returns (transcript, reference_text). Timed user subtitles are used as-is; otherwise Whisper."""
    out = transcript_path(video)
    reference = ""
    user = config.DATA / video["transcript_path"] if video.get("transcript_path") else None
    if user and user.suffix in (".txt", ".md"):
        reference = user.read_text(encoding="utf-8", errors="replace")
    up = sources.uploader_subtitles(video)
    if up and not reference:
        reference = asr.subtitles_text(up)
    if out.exists() and not force:
        return json.loads(out.read_text(encoding="utf-8")), reference
    if user and user.suffix in (".srt", ".vtt"):
        log(f"[transcript] using provided subtitles {user.name}")
        tr = asr.parse_subtitles(user)
        out.write_text(json.dumps(tr, ensure_ascii=False, indent=1), encoding="utf-8")
        return tr, reference
    log(f"[asr] transcribing with {config.get('asr', 'model')} …")
    tr = asr.transcribe(media_path, out, hint_text=reference or None)
    log(f"[asr] {len(tr['segments'])} segments, {tr.get('duration', 0):.0f}s audio in {tr.get('seconds')}s")
    return tr, reference


def vocab(video: dict, media_path=None, log=print) -> dict | None:
    """The author's slide vocabulary (extracted once per video; None if no slides or the LLM is off)."""
    try:
        return slides.ensure(video, media_path, log=log)
    except Exception as e:  # not essential: selection works without it
        log(f"[slides] skipped: {e}")
        return None


def add_extras(con, video: dict, tr: dict, cands: list[dict], sel: dict, media_path, log=print,
               topup: bool = False) -> int:
    """Second-wave phrases (open after the first pass): select, verify clip boundaries, keep the ones that match.
    topup: append phrases for key slide words that no phrase uses yet, keeping the existing extras."""
    try:
        extras = enrich.select_extras(con, video, tr, cands, sel, log=log, vocab=slides.load(video), topup=topup)
    except Exception as e:  # not essential for the module
        log(f"[extras] skipped: {e}")
        return 0
    asr.refine_items(media_path, extras, log=log)
    for it in [i for i in extras if i["verify"]["sim"] < 0.5]:
        extras.remove(it)
        log(f"[verify] dropped extra (audio doesn't match text): {it['hanzi']}")
    sel["extra_items"] = (sel.get("extra_items") or []) + extras if topup else extras
    log(f"[extras] {len(extras)} {'added' if topup else 'extra'} phrases: {' / '.join(i['hanzi'] for i in extras)}")
    return len(extras)


def add_third(con, video: dict, tr: dict, cands: list[dict], sel: dict, media_path, log=print,
              chosen: list[dict] | None = None) -> int:
    """Third-wave phrases (open after the second pass, no Anki cards unless asked for): everything useful that is
    left in the video. chosen: already selected, only the audio check remains."""
    if chosen is None:
        try:
            chosen = enrich.select_extras(con, video, tr, cands, sel, log=log, vocab=slides.load(video), third=True)
        except Exception as e:
            log(f"[third] skipped: {e}")
            return 0
    asr.refine_items(media_path, chosen, log=log)
    keep = [i for i in chosen if i["verify"]["sim"] >= 0.6]
    for it in chosen:
        if it not in keep:
            log(f"[verify] dropped (audio doesn't match text): {it['hanzi']}")
    sel["third_items"] = keep
    log(f"[third] {len(keep)} phrases: {' / '.join(i['hanzi'] for i in keep)}")
    return len(keep)


def rescore(con, video: dict, tr: dict) -> list[dict]:
    """Cut the transcript into candidates again (after a change of the segmentation) and save them."""
    kw, ke = enrich.known_lists(con, video["id"])
    cj = candidates.to_json(candidates.score(candidates.segment(tr), set(kw), {textutil.norm(e) for e in ke}))
    path = config.PREPARED / sources.safe_key(video["key"]) / "candidates.json"
    path.write_text(json.dumps(cj, ensure_ascii=False, indent=1), encoding="utf-8")
    return cj


def rebuild(con, video_ids: list[int], log=print) -> None:
    """Build modules from their edited selection.json + the annotations that `prepare` adds."""
    from . import grammar, reading
    for vid in video_ids:
        log(f"[build] module {build.build(con, vid)} rebuilt")
    for name, fn in (("grammar", grammar.tag), ("words", reading.annotate)):
        try:
            fn(con, log=log)
        except Exception as e:  # not essential: `cn grammar` / `cn words` fill the gaps later
            log(f"[{name}] skipped: {e}")


def prepare(con, video_id: int, log=print, force_asr: bool = False, reselect: bool = False,
            sync_anki: bool = True) -> int:
    video = db.row(con, "SELECT * FROM videos WHERE id=?", (video_id,))
    log(f"=== {video['title']} ({video['key']})")
    try:
        media_path = sources.media_file(video)
        if video["status"] == "queued":
            sources.set_status(con, video_id, "downloaded")
        # metadata may only become available at download time (e.g. video added during a bot check)
        con.execute("UPDATE videos SET title=CASE WHEN title IS NULL OR title=url THEN ? ELSE title END, "
                    "author=COALESCE(author,?), duration=COALESCE(duration,?) WHERE id=?",
                    (video.get("title"), video.get("author"), video.get("duration"), video_id))
        con.commit()
        tr, reference = get_transcript(con, video, media_path, log, force=force_asr)
        sources.set_status(con, video_id, "transcribed")

        # what only this very video introduced doesn't count as "known" (re-selection)
        kw, ke = enrich.known_lists(con, video_id)
        cands = candidates.score(candidates.segment(tr), set(kw), {textutil.norm(e) for e in ke})
        cdir = config.PREPARED / sources.safe_key(video["key"])
        cdir.mkdir(parents=True, exist_ok=True)
        cj = candidates.to_json(cands)
        (cdir / "candidates.json").write_text(json.dumps(cj, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"[candidates] {len(cands)} scored candidates")

        sel_path = build.selection_path(video["key"])
        if sel_path.exists() and not reselect:
            log("[select] keeping existing selection.json (use --reselect to redo)")
        else:
            sel = enrich.select(con, video, tr, cj, reference, vocab=vocab(video, media_path, log))
            asr.refine_items(media_path, sel["items"], log=log)  # fix clipped first/last syllables
            n_min = max(6, config.get("content", "expressions_per_video") - 3)
            bad = sorted((i for i in sel["items"] if i["verify"]["sim"] < 0.5), key=lambda i: i["verify"]["sim"])
            for it in bad:
                if len(sel["items"]) <= n_min:
                    break
                sel["items"].remove(it)
                log(f"[verify] dropped (audio doesn't match text): {it['hanzi']}")
            add_extras(con, video, tr, cj, sel, media_path, log)
            add_third(con, video, tr, cj, sel, media_path, log)
            sel_path.write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"[select] {len(sel['items'])} expressions (llm={sel['llm']}, needs_review={sel['needs_review']})")
        sources.set_status(con, video_id, "selected")

        mod_id = build.build(con, video_id)
        log(f"[build] module {mod_id} ready")
        try:
            slides.word_clips(video, media_path, log=log)  # "Words of the episode" on the module page
        except Exception as e:
            log(f"[slides] word clips skipped: {e}")
        if config.get("llm", "enabled"):
            try:
                from . import grammar
                grammar.tag(con, log=log)  # grammar map tags for the new expressions
            except Exception as e:  # not essential: `cn grammar` fills the gaps later
                log(f"[grammar] skipped: {e}")
            try:
                from . import reading
                reading.annotate(con, log=log)  # words for reading practice; `cn words` fills the gaps later
            except Exception as e:
                log(f"[words] skipped: {e}")
        if sync_anki:
            if anki.available():
                anki.sync_notes(con, mod_id, log=log)
            else:
                log("[anki] Anki not running — cards will be synced later (cn anki sync)")
        return mod_id
    except sources.YouTubeBlocked as e:
        sources.set_status(con, video_id, "failed", str(e))
        log(f"[error] {e}")
        raise
    except Exception as e:
        sources.set_status(con, video_id, "failed", f"{type(e).__name__}: {e}"[:500])
        raise


def next_videos(con, count: int) -> list[dict]:
    q = ",".join("?" * len(READY_FOR_PREP))
    return db.rows(con, f"SELECT * FROM videos WHERE status IN ({q}) ORDER BY COALESCE(sort_key, 1e9), id LIMIT ?",
                   (*READY_FOR_PREP, count))


def prepare_next(con, count: int = 1, log=print) -> list[int]:
    done = []
    for v in next_videos(con, count):
        try:
            done.append(prepare(con, v["id"], log=log))
        except sources.YouTubeBlocked:
            break  # same problem for every video; stop early
        except Exception as e:
            log(f"[error] {v['key']}: {e}")
    return done


# ------------------------------------------------------- notes import ---

VOCAB_LINE = re.compile(r"^\s*([㐀-鿿]{1,8})\s*[/／]\s*([^/／]+?)\s*[/／]\s*(.+?)\s*$")


def docx_paragraphs(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    out = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S):
        t = "".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", p, flags=re.S))
        if t.strip():
            out.append(html.unescape(t))
    return out


def import_notes(con, path: Path) -> dict:
    """Seed the vocabulary registry with words from the learner's own notes (status: known from notes)."""
    paras = docx_paragraphs(path) if path.suffix == ".docx" else path.read_text(encoding="utf-8").splitlines()
    added = with_meaning = 0
    for line in paras:
        m = VOCAB_LINE.match(line)
        if m:
            w, py, meaning = m.group(1), m.group(2), m.group(3)
            cur = con.execute("INSERT OR IGNORE INTO words(hanzi,pinyin,meaning_en,source,first_seen_at,created_at) "
                              "VALUES(?,?,?,?,?,?)", (w, py, meaning, "notes", db.now(), db.now()))
            if cur.rowcount == 0:
                con.execute("UPDATE words SET meaning_en=COALESCE(meaning_en,?) WHERE hanzi=?", (meaning, w))
            added += cur.rowcount
            with_meaning += 1
            continue
        if textutil.HAN.search(line):
            for w in textutil.cut(line):
                cur = con.execute("INSERT OR IGNORE INTO words(hanzi,pinyin,source,first_seen_at,created_at) "
                                  "VALUES(?,?,?,?,?)", (w, textutil.pinyin(w), "notes", db.now(), db.now()))
                added += cur.rowcount
    con.commit()
    return {"paragraphs": len(paras), "words_added": added, "vocab_lines": with_meaning}
