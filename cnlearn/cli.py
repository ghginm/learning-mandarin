"""Command line: `cn <command>` (see AGENTS.md for the workflow)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config, db

ZHANGKAI = "https://www.youtube.com/@ZhangkaiChinese"
ZHANGKAI_FILTER = r"Level 1|Beginner Chinese.*EP\d|EP\d+ PLUS"


def _con():
    return db.init()


def cmd_init(a):
    con = _con()
    from . import pipeline, sources
    nf = config.get("learner", "notes_file")  # optional: your own vocabulary notes (.docx/.txt)
    notes = (config.ROOT / config.expand(nf)) if nf else None
    if notes and notes.exists() and not db.kv_get(con, "notes_imported"):
        r = pipeline.import_notes(con, notes)
        db.kv_set(con, "notes_imported", r)
        print(f"notes imported: {r}")
    sid = sources.add_channel(con, ZHANGKAI, ZHANGKAI_FILTER, "Zhangkai Chinese")
    if not a.offline:
        print(sources.refresh_channel(con, sid))
    print("ok")


def cmd_add_channel(a):
    from . import sources
    con = _con()
    sid = sources.add_channel(con, a.url, a.filter)
    print(sources.refresh_channel(con, sid))


def cmd_refresh(a):
    from . import sources
    con = _con()
    ids = [r["id"] for r in con.execute("SELECT id FROM sources WHERE kind='youtube_channel'")] \
        if a.source == "all" else [int(a.source)]
    for sid in ids:
        print(sources.refresh_channel(con, sid))


def cmd_add_video(a):
    from . import sources
    con = _con()
    vid = sources.add_video_url(con, a.url, a.title, sort_key=a.order)
    print(f"video id {vid} queued")


def cmd_add_local(a):
    from . import sources
    con = _con()
    vid = sources.add_local(con, a.path, a.title, a.author, a.level, a.order)
    if a.transcript:
        sources.attach_transcript(con, vid, a.transcript)
    print(f"video id {vid} queued")


def cmd_add_transcript(a):
    from . import sources
    con = _con()
    sources.attach_transcript(con, int(a.video_id), a.path)
    print("transcript attached; re-run: cn prepare --video", a.video_id, "--force-asr --reselect")


def cmd_prepare(a):
    from . import pipeline
    con = _con()
    db.backup("pre-prepare")
    if a.video:
        pipeline.prepare(con, int(a.video), force_asr=a.force_asr, reselect=a.reselect, sync_anki=not a.no_anki)
    else:
        done = pipeline.prepare_next(con, a.next)
        print(f"prepared modules: {done}")
        if not done:
            sys.exit(1)


def cmd_build(a):
    from . import anki, build
    con = _con()
    mid = build.build(con, int(a.video_id))
    print(f"module {mid} rebuilt")
    if not a.no_anki and anki.available():
        anki.sync_notes(con, mid)


def cmd_verify(a):
    from . import anki, asr, build, sources
    con = _con()
    v = db.row(con, "SELECT * FROM videos WHERE id=?", (int(a.video_id),))
    path = build.selection_path(v["key"])
    sel = json.loads(path.read_text(encoding="utf-8"))
    asr.refine_items(sources.media_file(v), sel["items"])
    path.write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
    mid = build.build(con, v["id"])
    if anki.available():
        anki.sync_notes(con, mid)


def cmd_third(a):
    """Third wave: cut the transcripts again, choose what the first two waves left, check it against the audio. Only
    writes selection.json; `cn remote sync --rebuild <ids>` (or `cn build <id>`) puts it into the modules."""
    from concurrent.futures import ThreadPoolExecutor
    from . import build, pipeline, enrich, slides, sources
    con = _con()
    ids = [int(x) for x in (a.video_id or "").split(",") if x]
    todo = []
    for v in db.rows(con, "SELECT * FROM videos WHERE status='built' ORDER BY sort_key"):
        if ids and v["id"] not in ids:
            continue
        path = build.selection_path(v["key"])
        sel = json.loads(path.read_text(encoding="utf-8"))
        if sel.get("third_items") and not a.force:
            print(f"{v['title']}: has a third wave, skipped (--force to redo)")
            continue
        tr = json.loads(pipeline.transcript_path(v).read_text(encoding="utf-8"))
        cj = pipeline.rescore(con, v, tr)
        print(f"{v['title']}: {len(cj)} candidates")
        todo.append((v, path, sel, tr, cj))

    def choose(t):
        v, _, sel, tr, cj = t
        c = db.connect()
        try:
            return enrich.select_extras(c, v, tr, cj, sel, vocab=slides.load(v), third=True)
        except Exception as e:
            print(f"{v['title']}: selection failed: {e}")
            return None
        finally:
            c.close()
    with ThreadPoolExecutor(3) as ex:  # Claude calls in parallel; the audio check below needs the GPU: one by one
        chosen = list(ex.map(choose, todo))
    done = []
    for (v, path, sel, tr, cj), items in zip(todo, chosen):
        if items is None:
            continue
        print(f"=== {v['title']}")
        if pipeline.add_third(con, v, tr, cj, sel, sources.media_file(v), chosen=items):
            path.write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
            done.append(str(v["id"]))
    if done:
        print("review selection.json, then: cn remote sync --rebuild " + ",".join(done))


def cmd_extras(a):
    """Add second-wave phrases (open after the first pass) to built modules that don't have them yet."""
    if a.third:
        return cmd_third(a)
    from . import anki, build, enrich, grammar, pipeline, sources
    con = _con()
    vids = db.rows(con, "SELECT * FROM videos WHERE status='built'" + (" AND id=?" if a.video_id else "")
                   + " ORDER BY sort_key", (int(a.video_id),) if a.video_id else ())
    for v in vids:
        path = build.selection_path(v["key"])
        sel = json.loads(path.read_text(encoding="utf-8"))
        if sel.get("extra_items") and not a.force and not a.keywords:
            print(f"{v['title']}: has {len(sel['extra_items'])} extras, skipped (--force to redo)")
            continue
        print(f"=== {v['title']}")
        tr = json.loads((config.TRANSCRIPTS / f"{sources.safe_key(v['key'])}.json").read_text(encoding="utf-8"))
        cj = json.loads((path.parent / "candidates.json").read_text(encoding="utf-8"))
        cj = cj.get("candidates", cj) if isinstance(cj, dict) else cj
        if not pipeline.add_extras(con, v, tr, cj, sel, sources.media_file(v), topup=a.keywords and not a.force):
            continue
        path.write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
        mid = build.build(con, v["id"])
        grammar.tag(con)
        if anki.available():
            anki.sync_notes(con, mid)


def cmd_slides(a):
    """Read the author's vocabulary slides of built videos and show how many key words the module phrases cover."""
    from . import build, slides, sources
    con = _con()
    vids = db.rows(con, "SELECT * FROM videos WHERE status='built'" + (" AND id=?" if a.video_id else "")
                   + " ORDER BY sort_key", (int(a.video_id),) if a.video_id else ())
    for v in vids:
        print(f"=== {v['title']}")
        voc = slides.ensure(v, force=a.force)
        if not voc:
            continue
        slides.translate(v)
        slides.word_clips(v, force=a.force)
        sel = json.loads(build.selection_path(v["key"]).read_text(encoding="utf-8"))
        tr = (config.TRANSCRIPTS / f"{sources.safe_key(v['key'])}.json").read_text(encoding="utf-8")
        core = "".join(i["hanzi"] for i in sel["items"])
        extra = "".join(i["hanzi"] for i in sel.get("extra_items") or [])
        kw = [w["hanzi"] for w in voc["words"] if w.get("section") == "core"]
        in_core = [w for w in kw if w in core]
        in_extra = [w for w in kw if w not in core and w in extra]
        miss = [w for w in kw if w not in core + extra]
        print(f"key words: {len(kw)} · in core phrases {len(in_core)} · in extras {len(in_extra)} · missing {len(miss)}"
              + (f": {' '.join(w + ('' if w in tr else '(not spoken)') for w in miss)}" if miss else ""))


def cmd_words(a):
    """Prepare the words of the expressions for reading practice and the word counters; --force redoes all."""
    from . import reading
    print(f"words prepared: {reading.annotate(_con(), force=a.force)}")


def cmd_grammar(a):
    """Tag expressions with grammar constructions (grammar map); --force re-tags all."""
    from . import grammar
    if a.notes:
        print(f"notes written: {grammar.write_notes(force=a.force)}")
        return
    con = _con()
    print(f"tagged: {grammar.tag(con, force=a.force)}")


def cmd_i18n_zh(a):
    from . import i18n_zh
    i18n_zh.run(force=a.force)


def cmd_translate(a):
    """Backfill English texts (summary, notes, patterns, conversation) for the dashboard's EN mode."""
    from . import build, enrich
    con = _con()
    vids = db.rows(con, "SELECT * FROM videos WHERE status='built'" + (" AND id=?" if a.video_id else "")
                   + " ORDER BY sort_key", (int(a.video_id),) if a.video_id else ())
    for v in vids:
        path = build.selection_path(v["key"])
        if not path.exists():
            continue
        sel = json.loads(path.read_text(encoding="utf-8"))
        if not a.force and not enrich.needs_english(sel):
            continue
        print(f"[translate] {v['title']}", flush=True)
        enrich.translate_selection(sel)
        path.write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
        build.build(con, v["id"])


def cmd_anki(a):
    from . import anki
    con = _con()
    if a.action == "sync":
        anki.sync_notes(con, a.module)
        anki.refresh_status(con)
        if not a.no_web:
            try:
                anki.sync_ankiweb()
                print("AnkiWeb sync done")
            except anki.AnkiUnavailable:
                print("AnkiWeb sync: Anki did not answer in time — probably a dialog is open in Anki "
                      "(login or 'upload/download' choice on first sync). Answer it in Anki.")
    elif a.action == "status":
        print("available:", anki.available())
        if anki.available():
            print(anki.due_counts())
            print("models:", [m for m in anki.invoke("modelNames") if m.startswith("CNL")])
    elif a.action == "refresh":
        print(f"updated {anki.refresh_status(con)} expressions")
    elif a.action == "ankiweb":
        anki.sync_ankiweb()
    elif a.action == "activate":
        print(anki.activate_module(con, a.module))


def cmd_check(a):
    from . import check
    con = _con()
    r = check.run(con, deep=a.deep)
    for e in r["errors"]:
        print("ERROR  ", e)
    for w in r["warnings"]:
        print("warn   ", w)
    print(f"\n{r['expressions']} expressions, {r['clips']} clips; anki: {r['anki']}; "
          f"{len(r['errors'])} errors, {len(r['warnings'])} warnings")
    if r["errors"]:
        sys.exit(1)


def cmd_status(a):
    from . import status
    con = _con()
    text = status.render(con)
    if a.write:
        (config.ROOT / "STATUS.md").write_text(text, encoding="utf-8")
        print("STATUS.md written")
    else:
        print(text)


def cmd_import_notes(a):
    from . import pipeline
    con = _con()
    r = pipeline.import_notes(con, Path(a.path))
    db.kv_set(con, "notes_imported", r)
    print(r)


def cmd_serve(a):
    import uvicorn
    uvicorn.run("cnlearn.web.app:app", host="127.0.0.1", port=a.port or config.get("server", "port"),
                reload=a.reload, reload_dirs=[str(config.ROOT / "cnlearn")] if a.reload else None)


def cmd_open(a):
    from . import launch
    if config.get("remote", "url") and not a.local:  # the hosted copy is the main one
        import webbrowser
        webbrowser.open(config.get("remote", "url"))
        return
    launch.main()


def cmd_remote(a):
    """The hosted copy (remote.py): setup | deploy | sync | status."""
    from . import remote
    try:
        if a.action == "setup":
            pw = remote.setup(password=a.password or "")
            print("site password saved in the server's config.local.toml; also stored here as [remote] password")
            _set_local_password(pw)
        elif a.action == "deploy":
            remote.deploy()
            if a.unit:
                remote.install_unit()
        elif a.action == "anki":  # also run by the scheduled task (pythonw: no console) → log to a file
            logf = config.LOCAL / "logs" / "remote-anki.log"

            def log(msg):
                print(msg)
                logf.parent.mkdir(parents=True, exist_ok=True)
                with logf.open("a", encoding="utf-8") as f:
                    f.write(f"{db.now()} {msg}\n")
            try:
                remote.anki_light(log=log)
            except Exception as e:
                log(f"[anki] light sync failed: {e}")
                raise
        elif a.action == "backup":  # hourly scheduled task (pythonw) → log to a file
            logf = config.LOCAL / "logs" / "remote-backup.log"
            logf.parent.mkdir(parents=True, exist_ok=True)

            def blog(msg):
                print(msg)
                with logf.open("a", encoding="utf-8") as f:
                    f.write(f"{db.now()} {msg}\n")
            try:
                remote.backup(log=blog)
            except Exception as e:
                blog(f"[backup] failed: {e}")
                raise
        elif a.action == "restore":
            remote.restore(a.file or "", pc_only=a.pc_only)
        elif a.action == "sync":
            remote.sync(prepare=a.prepare, prefer=a.prefer or "",
                        rebuild=[int(x) for x in (a.rebuild or "").split(",") if x],
                        words=[w for w in (a.words or "").replace("，", ",").split(",") if w.strip()])
        elif a.action == "status":
            print("server DB hash:", remote.remote_hash(), "| PC DB hash:", remote.db_hash(),
                  "| last sync:", remote._state())
    except remote.RemoteError as e:
        print(f"[remote] {e}")
        sys.exit(1)


def _set_local_password(pw: str) -> None:
    """Keep the site password in the PC's config.local.toml ([remote] password) so it can be looked up."""
    p = config.ROOT / "config.local.toml"
    s = p.read_text(encoding="utf-8") if p.exists() else ""
    import re
    if re.search(r"(?m)^password\s*=", s):
        s = re.sub(r'(?m)^password\s*=.*$', f'password = "{pw}"', s)
    elif "[remote]" in s:
        s = s.replace("[remote]", f'[remote]\npassword = "{pw}"', 1)
    else:
        s += f'\n[remote]\npassword = "{pw}"\n'
    p.write_text(s, encoding="utf-8")


def cmd_backup(a):
    print(db.backup(a.tag or "manual"))


def cmd_prompt(a):
    from . import prompts
    con = _con()
    p = prompts.build(con, [int(x) for x in a.modules.split(",")] if a.modules else None)
    print(p["prompt"] or "(no studied modules yet)")


def main(argv=None):
    p = argparse.ArgumentParser(prog="cn", description="Chinese Learning Workspace")
    p.add_argument("--job-log", action="store_true", help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create DB, import vocabulary notes ([learner] notes_file), add the Zhangkai channel")
    s.add_argument("--offline", action="store_true")
    s.set_defaults(f=cmd_init)

    s = sub.add_parser("add-channel", help="add a YouTube channel; --filter = regex of titles to queue")
    s.add_argument("url"); s.add_argument("--filter")
    s.set_defaults(f=cmd_add_channel)

    s = sub.add_parser("refresh", help="refresh video lists of channels")
    s.add_argument("source", nargs="?", default="all")
    s.set_defaults(f=cmd_refresh)

    s = sub.add_parser("add-video", help="add a single YouTube video by URL")
    s.add_argument("url"); s.add_argument("--title"); s.add_argument("--order", type=float)
    s.set_defaults(f=cmd_add_video)

    s = sub.add_parser("add-local", help="add a local video/audio file")
    s.add_argument("path"); s.add_argument("--title"); s.add_argument("--author"); s.add_argument("--level", type=int)
    s.add_argument("--order", type=float); s.add_argument("--transcript")
    s.set_defaults(f=cmd_add_local)

    s = sub.add_parser("add-transcript", help="attach an existing transcript (.srt/.vtt/.txt) to a video")
    s.add_argument("video_id"); s.add_argument("path")
    s.set_defaults(f=cmd_add_transcript)

    s = sub.add_parser("prepare", help="prepare modules: --next N (queue order) or --video ID")
    s.add_argument("--next", type=int, default=1); s.add_argument("--video")
    s.add_argument("--reselect", action="store_true", help="redo expression selection (LLM)")
    s.add_argument("--force-asr", action="store_true", help="re-run speech recognition")
    s.add_argument("--no-anki", action="store_true")
    s.set_defaults(f=cmd_prepare)

    s = sub.add_parser("build", help="rebuild a module from its (edited) selection.json")
    s.add_argument("video_id"); s.add_argument("--no-anki", action="store_true")
    s.set_defaults(f=cmd_build)

    s = sub.add_parser("verify", help="re-check clip boundaries of a module (re-recognition) and rebuild")
    s.add_argument("video_id")
    s.set_defaults(f=cmd_verify)

    s = sub.add_parser("translate", help="add English texts to built modules (dashboard EN mode)")
    s.add_argument("video_id", nargs="?"); s.add_argument("--force", action="store_true")
    s.set_defaults(f=cmd_translate)
    s = sub.add_parser("extras", help="add second-wave phrases (open after the 1st pass) to built modules")
    s.add_argument("video_id", nargs="?"); s.add_argument("--force", action="store_true")
    s.add_argument("--keywords", action="store_true", help="keep existing extras, add phrases for missing slide key words")
    s.add_argument("--third", action="store_true", help="third wave (after the 2nd pass); video_id may be a list: 15,16")
    s.set_defaults(f=cmd_extras)
    s = sub.add_parser("slides", help="read the author's vocabulary slides and show key-word coverage")
    s.add_argument("video_id", nargs="?"); s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_slides)
    s = sub.add_parser("words", help="mark real words and fill their meanings (reading practice, word counters)")
    s.add_argument("--force", action="store_true")
    s.set_defaults(f=cmd_words)
    s = sub.add_parser("grammar", help="tag expressions with grammar constructions for the grammar map")
    s.add_argument("--force", action="store_true")
    s.add_argument("--notes", action="store_true", help="write explanations of the constructions (grammar_notes.json)")
    s.set_defaults(f=cmd_grammar)

    s = sub.add_parser("i18n-zh", help="translate new interface strings into Chinese (cnlearn/i18n_zh.json)")
    s.add_argument("--force", action="store_true"); s.set_defaults(f=cmd_i18n_zh)

    s = sub.add_parser("anki", help="sync | status | refresh | ankiweb | activate")
    s.add_argument("action", choices=["sync", "status", "refresh", "ankiweb", "activate"])
    s.add_argument("--module", type=int); s.add_argument("--no-web", action="store_true")
    s.set_defaults(f=cmd_anki)

    s = sub.add_parser("check", help="data quality checks"); s.add_argument("--deep", action="store_true")
    s.set_defaults(f=cmd_check)

    s = sub.add_parser("status", help="print project status; --write updates STATUS.md")
    s.add_argument("--write", action="store_true")
    s.set_defaults(f=cmd_status)

    s = sub.add_parser("import-notes", help="import known vocabulary from a .docx/.txt of your notes")
    s.add_argument("path")
    s.set_defaults(f=cmd_import_notes)

    s = sub.add_parser("serve", help="run the dashboard in the foreground")
    s.add_argument("--port", type=int); s.add_argument("--reload", action="store_true")
    s.set_defaults(f=cmd_serve)

    s = sub.add_parser("remote", help="hosted copy: setup | deploy [--unit] | sync [--prepare N] [--prefer remote|local] | status | anki | backup | restore [FILE] [--pc-only]")
    s.add_argument("action", choices=["setup", "deploy", "sync", "status", "anki", "backup", "restore"])
    s.add_argument("file", nargs="?", help="restore: a saved .db (default: the newest copy of the server's)")
    s.add_argument("--pc-only", action="store_true", help="restore: only the PC's database, don't touch the server")
    s.add_argument("--unit", action="store_true", help="deploy: also rewrite the systemd unit")
    s.add_argument("--prepare", type=int, default=0, help="sync: also prepare the next N modules")
    s.add_argument("--rebuild", help="sync: also rebuild modules from selection.json (video ids: 15,16)")
    s.add_argument("--words", help="sync: also make Anki cards for single words hard to catch by ear (卧室,地方)")
    s.add_argument("--prefer", choices=["remote", "local"], help="sync: which side wins if both changed")
    s.add_argument("--password", help="setup: site password (default: generated)")
    s.set_defaults(f=cmd_remote)

    s = sub.add_parser("open", help="start the dashboard in the background (if needed) and open the browser")
    s.add_argument("--local", action="store_true", help="the local dashboard even if a hosted copy is configured")
    s.set_defaults(f=cmd_open)

    s = sub.add_parser("backup", help="backup the DB"); s.add_argument("--tag")
    s.set_defaults(f=cmd_backup)

    s = sub.add_parser("prompt", help="print the current conversation prompt"); s.add_argument("--modules")
    s.set_defaults(f=cmd_prompt)

    a = p.parse_args(argv)
    code = 0
    try:
        a.f(a)
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        code = 1
    finally:
        if a.job_log:
            print(f"[job] exit={code}", flush=True)
    sys.exit(code)


if __name__ == "__main__":
    main()
