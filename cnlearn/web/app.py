"""Local Learning Dashboard (FastAPI + Jinja2, no build step)."""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import anki, config, db, grammar, i18n, listen, myphrases, prompts, reading, schemes, slides, study, syntax, trends
from ..i18n import tr

HERE = Path(__file__).parent
app = FastAPI(title="Chinese Learning Workspace")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


class MediaFiles(StaticFiles):
    """Clips and frames: links carry a version (config.media_url), so a versioned file may be kept by the browser;
    `private` keeps the login-protected files out of Cloudflare's shared cache."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        resp = super().file_response(full_path, stat_result, scope, status_code)
        versioned = b"v=" in scope.get("query_string", b"")
        resp.headers["Cache-Control"] = "private, max-age=2592000" if versioned else "private, no-cache"
        return resp


app.mount("/media", MediaFiles(directory=config.MEDIA), name="media")
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["sch"] = schemes.coloured
templates.env.globals.update(MODES=study.MODES, RATINGS=study.RATINGS, STEP_NAMES=study.STEP_NAMES,
                             MODE_HINT=study.MODE_HINT, STATUS=study.STATUS, cfg=config.settings(),
                             T=tr, pick=i18n.pick, lang=i18n.lang, zh_js=i18n.zh_js, mtitle=study.title,
                             REMOTE=config.get("server", "role") == "remote",
                             SITE_URL=config.get("server", "role") != "remote" and config.get("remote", "url"))

MAINTENANCE = config.DATA / "MAINTENANCE"  # present while the PC syncs with the hosted copy (remote.py)
PUBLIC = ("/login", "/static/", "/health", "/lang/", "/guest/")
GUEST_ALLOWED = ("/login", "/lang/")  # the only non-GET requests a guest may make


def _auth_token() -> str | None:
    """Cookie value proving the login (derived from the password: changing the password logs everyone out)."""
    pw = config.get("server", "password")
    return hmac.new(pw.encode(), b"cnlearn-login", "sha256").hexdigest() if pw else None


def _guest_token() -> str | None:
    """Cookie value of a read-only visitor who came by the share link /guest/<guest_key> (new key = link revoked)."""
    key = config.get("server", "guest_key")
    return hmac.new(key.encode(), b"cnlearn-guest", "sha256").hexdigest() if key and _auth_token() else None


def _guest_refusal(request: Request):
    if request.headers.get("sec-fetch-mode") == "navigate" or "form" in request.headers.get("content-type", ""):
        back = request.headers.get("referer") or "/"
        return HTMLResponse(
            f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, '
            f'initial-scale=1"><link rel="stylesheet" href="/static/app.css"></head><body><main class="wrap">'
            f'<div class="card" style="margin-top:40px"><h3>中文 · {tr("Режим просмотра", "View-only mode")}</h3><p>'
            f'{tr("Это демо-доступ: смотреть можно всё, но изменения не сохраняются.", "This is a demo access: you can look at everything, but changes are not saved.")}'
            f'</p><p><a class="btn" href="{back}">{tr("← Назад", "← Back")}</a></p></div></main></body></html>',
            status_code=403)
    return JSONResponse({"error": "view-only"}, status_code=403)


def _maintenance_page(post: bool) -> HTMLResponse:
    msg = (tr("Сайт синхронизируется с компьютером. Данные этой формы не сохранились — вернитесь назад и "
              "отправьте её ещё раз через минуту.", "The site is syncing with the computer. This form was not saved — "
              "go back and submit it again in a minute.") if post else
           tr("Сайт синхронизируется с компьютером, это займёт около минуты. Страница обновится сама.",
              "The site is syncing with the computer; this takes about a minute. The page will reload by itself."))
    refresh = "" if post else '<meta http-equiv="refresh" content="15">'
    return HTMLResponse(f'<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" '
                        f'content="width=device-width, initial-scale=1">{refresh}<link rel="stylesheet" '
                        f'href="/static/app.css"></head><body><main class="wrap"><div class="card" '
                        f'style="margin-top:40px"><h3>中文 · {tr("Синхронизация", "Syncing")}</h3><p>{msg}</p>'
                        f'</div></main></body></html>', status_code=503, headers={"Retry-After": "30"})


@app.middleware("http")
async def _gate(request: Request, call_next):
    i18n.from_request(request)
    path = request.url.path
    if MAINTENANCE.exists() and not path.startswith(("/static/", "/health")):
        return _maintenance_page(request.method != "GET")
    tok, gtok = _auth_token(), _guest_token()
    cookie = request.cookies.get("auth", "")
    host = (request.headers.get("host") or "").split(":")[0].lower()
    request.state.demo_host = bool(config.get("server", "guest_host")) and host == config.get("server", "guest_host").lower()
    # the demo host (its own DNS name) is always view-only, for everyone, without a password
    request.state.guest = request.state.demo_host or bool(gtok and hmac.compare_digest(cookie, gtok))
    if request.state.guest:
        if request.method not in ("GET", "HEAD") and not path.startswith(GUEST_ALLOWED):
            return _guest_refusal(request)
    elif tok and not path.startswith(PUBLIC) and not hmac.compare_digest(cookie, tok):
        if request.method == "GET":
            nxt = path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/login?next={quote(nxt)}", status_code=303)
        return JSONResponse({"error": "login required"}, status_code=401)
    t0 = time.monotonic()
    resp = await call_next(request)
    dt = time.monotonic() - t0
    if dt > 1.5:
        print(f"[slow] {request.method} {path} {dt:.1f}s", flush=True)
    return resp


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", bad: int = 0):
    return render(request, "login.html", next=next, bad=bad, active="")


@app.post("/login")
async def login(request: Request, password: str = Form(...), next: str = Form("/")):
    tok = _auth_token()
    dest = next if next.startswith("/") and not next.startswith("//") else "/"
    if not tok or not hmac.compare_digest(_auth_token_for(password), tok):
        await asyncio.sleep(1.5)  # slows down guessing
        return RedirectResponse(f"/login?bad=1&next={quote(dest)}", status_code=303)
    resp = RedirectResponse(dest, status_code=303)
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie("auth", tok, max_age=365 * 86400, httponly=True, samesite="lax", secure=secure)
    return resp


@app.get("/guest/{key}")
def guest_login(request: Request, key: str):
    """Share link: opens the site in view-only mode (no password, nothing can be changed)."""
    gk = config.get("server", "guest_key")
    if not gk or not _auth_token() or not hmac.compare_digest(key, gk):
        raise HTTPException(404)
    resp = RedirectResponse("/", status_code=303)
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie("auth", _guest_token(), max_age=30 * 86400, httponly=True, samesite="lax", secure=secure)
    return resp


def _auth_token_for(password: str) -> str:
    return hmac.new(password.encode(), b"cnlearn-login", "sha256").hexdigest()


@app.get("/lang/{code}")
def set_language(request: Request, code: str, next: str = ""):
    back = next if next.startswith("/") and not next.startswith("//") else request.headers.get("referer") or "/"
    resp = RedirectResponse(back, status_code=303)
    resp.set_cookie("lang", code if code in i18n.LANGS else i18n.lang(), max_age=10 * 365 * 86400,
                    samesite="lax")
    return resp


def _fmt_minutes(m):
    m = int(round(m or 0))
    h, mi = tr("ч", "h"), tr("мин", "min")
    return f"{m // 60} {h} {m % 60:02d} {mi}" if m >= 60 else f"{m} {mi}"


def _fmt_date(s):
    if not s:
        return ""
    from datetime import datetime
    return datetime.fromisoformat(s).strftime("%d.%m.%Y")


def _fmt_ts(t):
    t = float(t or 0)
    return f"{int(t // 60)}:{int(t % 60):02d}"


templates.env.filters.update(minutes=_fmt_minutes, date=_fmt_date, ts=_fmt_ts)


def con():
    c = db.init()
    return c


@app.on_event("startup")
def _startup():
    db.init().close()
    try:
        db.daily_backup()
    except Exception as e:
        print(f"[backup] skipped: {e}")


def render(request: Request, name: str, **ctx):
    i18n.from_request(request)
    ctx.setdefault("active", name.split(".")[0])
    ctx.setdefault("guest", getattr(request.state, "guest", False))
    ctx.setdefault("demo_host", getattr(request.state, "demo_host", False))
    return templates.TemplateResponse(request, name, ctx)


def anki_live() -> dict:
    try:
        if anki.available():
            return {"ok": True, **anki.due_counts()}
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": False}


# --------------------------------------------------------------- home ---

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    c = con()
    rec = study.recommend(c)
    current = None
    if rec["kind"] == "continue":
        att = rec["attempt"]
        done = study.steps_done(c, att["id"])
        m = rec["module"]
        current = {"module": m, "attempt": att, "steps": [
            {"key": s, "name": study.STEP_NAMES[s], "done": s in done, "next": s == rec["step"],
             "optional": s == "build" or (s == "speak" and att["mode"] == "first" and not m["state"]["eligible_speak"])}
            for s in study.steps_for(c, att)]}
    mods = study.modules_with_state(c)
    repeat = [m for m in mods if m["state"]["needs_repeat"]]
    week = study.week_summary(c)
    speak_mods = study.speak_modules(c, mods)
    conv_due = study.conversation_due(c, mods)
    ready_new = sum(1 for m in mods if not m["state"]["started"])
    return render(request, "home.html", rec=rec, current=current, repeat=repeat, week=week, anki=anki_live(),
                  speak_mods=speak_mods, conv_due=conv_due, ready_new=ready_new, n_modules=len(mods),
                  tr=trends.overview(c))


# ------------------------------------------------------------ modules ---

def module_items(c, module_id: int) -> list[dict]:
    items = db.rows(c, "SELECT mi.*, e.uid, e.hanzi, e.pinyin, e.meaning_ru, e.meaning_en, e.note, e.note_en, e.situation_ru, "
                       "e.status, e.grammar, e.first_seen_at, e.anki_wanted, (SELECT COUNT(*) FROM anki_notes n "
                       "WHERE n.expression_id=e.id) has_card, c.audio_path, c.frame_path, c.start, c.end, c.video_id "
                       "FROM module_items mi JOIN expressions e ON e.id=mi.expression_id "
                       "LEFT JOIN clips c ON c.id=mi.clip_id WHERE mi.module_id=? ORDER BY mi.position", (module_id,))
    for it in items:
        it["audio_url"] = config.media_url(it["audio_path"].split("/", 1)[1]) if it.get("audio_path") else None
        it["scheme"] = schemes.link(it)
        it["frame_url"] = config.media_url(it["frame_path"].split("/", 1)[1]) if it.get("frame_path") else None
    return items


@app.get("/modules", response_class=HTMLResponse)
def modules_page(request: Request):
    c = con()
    mods = study.modules_with_state(c)
    for m in mods:
        m["cards"] = anki.module_card_state(c, m["id"])
        m["n_items"] = m["cards"]["total"]
    return render(request, "modules.html", mods=mods)


@app.get("/module/{module_id}", response_class=HTMLResponse)
def module_page(request: Request, module_id: int, step: str | None = None):
    c = con()
    m = db.row(c, "SELECT * FROM modules WHERE id=?", (module_id,))
    if not m:
        raise HTTPException(404)
    m["d"] = db.module_data(m)
    m["state"] = study.module_state(c, m)
    videos = db.rows(c, "SELECT v.* FROM videos v JOIN module_videos mv ON mv.video_id=v.id WHERE mv.module_id=? "
                        "ORDER BY mv.position", (module_id,))
    for v in videos:
        v["yt"] = v["key"][3:] if v["key"].startswith("yt:") else None
    all_items = module_items(c, module_id)
    open_tier = study.open_tier(c, module_id)
    items = [i for i in all_items if i["tier"] <= open_tier]  # waves 2 and 3 open after the 1st and 2nd pass
    locked = {t: sum(1 for i in all_items if i["tier"] == t) for t in (2, 3) if t > open_tier}
    att = m["state"]["active"]
    steps = []
    checks = {}
    build = None
    if att:
        finished = study.finished_attempts(c, module_id)
        done = study.steps_done(c, att["id"])
        nxt = study.next_step(c, att, m["state"]["eligible_speak"])
        vmin = sum((v.get("duration") or 600) for v in videos) / 60
        order = study.steps_for(c, att)
        if "build" in order:
            build = syntax.practice(c, att)
        for s in order:
            phrases = study.practice_order(items, att, s, finished)
            later = study.shadow_split(phrases, att["mode"]) if s == "shadow" else 0
            steps.append({"key": s, "name": study.STEP_NAMES[s], "done": s in done,
                          "seconds": done.get(s, {}).get("seconds", 0),
                          "open": (step == s) if step else (s == nxt),
                          "minutes": study.step_minutes(s, att["mode"], vmin, len(items), len(phrases) - later),
                          "instruction": study.instruction(s, att["mode"]),
                          "phrases": phrases, "later": later,
                          "optional": s == "build" or (s == "speak" and not m["state"]["eligible_speak"])})
        checks = {r["expression_id"]: r["understood"] for r in
                  db.rows(c, "SELECT * FROM clip_checks WHERE attempt_id=?", (att["id"],))}
    history = db.rows(c, "SELECT a.*, (SELECT COALESCE(SUM(seconds),0) FROM attempt_steps s WHERE s.attempt_id=a.id) "
                         "secs, (SELECT GROUP_CONCAT(step) FROM attempt_steps s WHERE s.attempt_id=a.id) steps "
                         "FROM attempts a WHERE a.module_id=? AND a.abandoned=0 ORDER BY a.started_at DESC",
                      (module_id,))
    understood = db.rows(c, "SELECT a.id attempt_id, SUM(cc.understood) ok, COUNT(*) n FROM clip_checks cc "
                            "JOIN attempts a ON a.id=cc.attempt_id WHERE a.module_id=? GROUP BY a.id", (module_id,))
    und = {u["attempt_id"]: u for u in understood}
    for h in history:
        h["und"] = und.get(h["id"])
        done_steps = set((h["steps"] or "").split(","))
        h["steps_list"] = [study.STEP_NAMES[s] for s in study.STEP_ORDER[h["mode"]] if s in done_steps]
    cards = anki.module_card_state(c, module_id)
    rec_after = study.recommend(c) if request.query_params.get("finished") else None
    words = slides.module_words(c, module_id, [i["hanzi"] for i in items])
    return render(request, "module.html", m=m, videos=videos, items=items, att=att, steps=steps, checks=checks, build=build,
                  words=words, locked=locked, n_extra=sum(1 for i in items if i["tier"] >= 2),
                  history=history, cards=cards, rec_after=rec_after, active="modules")


@app.post("/module/{module_id}/start")
def module_start(module_id: int, mode: str = Form(None)):
    c = con()
    study.start_attempt(c, module_id, mode if mode in study.MODES else None)
    return RedirectResponse(f"/module/{module_id}", status_code=303)


@app.post("/attempt/{attempt_id}/step/{step}")
def attempt_step(attempt_id: int, step: str, seconds: int = Form(0)):
    c = con()
    study.complete_step(c, attempt_id, step, seconds)
    a = db.row(c, "SELECT module_id FROM attempts WHERE id=?", (attempt_id,))
    if step == "anki":
        try:
            if anki.available():
                anki.activate_module(c, a["module_id"])
        except Exception:
            pass
    return JSONResponse({"ok": True})


@app.post("/attempt/{attempt_id}/unstep/{step}")
def attempt_unstep(attempt_id: int, step: str):
    study.uncomplete_step(con(), attempt_id, step)
    return JSONResponse({"ok": True})


@app.post("/attempt/{attempt_id}/finish")
def attempt_finish(attempt_id: int, rating: str = Form(...), notes: str = Form("")):
    c = con()
    study.finish_attempt(c, attempt_id, rating, notes)
    a = db.row(c, "SELECT module_id FROM attempts WHERE id=?", (attempt_id,))
    return RedirectResponse(f"/module/{a['module_id']}?finished=1", status_code=303)


@app.post("/attempt/{attempt_id}/abandon")
def attempt_abandon(attempt_id: int):
    c = con()
    a = db.row(c, "SELECT module_id FROM attempts WHERE id=?", (attempt_id,))
    study.abandon_attempt(c, attempt_id)
    return RedirectResponse(f"/module/{a['module_id']}", status_code=303)


@app.post("/api/ankiwant")
def api_ankiwant(expression_id: int = Form(...), on: int = Form(...)):
    """A card for a third-wave phrase: created at the next sync on the PC. A card that exists is never removed."""
    c = con()
    c.execute("UPDATE expressions SET anki_wanted=? WHERE id=?", (1 if on else None, expression_id))
    c.commit()
    return JSONResponse({"ok": True})


@app.post("/api/clipcheck")
def api_clipcheck(attempt_id: int = Form(...), expression_id: int = Form(...), understood: int = Form(...)):
    study.clip_check(con(), attempt_id, expression_id, bool(understood))
    return JSONResponse({"ok": True})


@app.post("/api/ordercheck")
def api_ordercheck(attempt_id: int = Form(...), topic: str = Form(...), kind: str = Form(...), item: str = Form(...),
                   ok: int = Form(...)):
    if not syntax.check(con(), attempt_id, topic, kind, item, bool(ok)):
        raise HTTPException(400)
    return JSONResponse({"ok": True})


@app.get("/video/{video_id}")
def local_video(video_id: int):
    v = db.row(con(), "SELECT * FROM videos WHERE id=?", (video_id,))
    if not v:
        raise HTTPException(404)
    from .. import sources
    if v.get("local_path"):
        p = Path(v["local_path"])
    else:
        folder = config.DOWNLOADS / v["key"].split(":", 1)[1]
        files = [f for f in folder.glob("video.*") if f.suffix in (".mp4", ".webm", ".mkv")]
        if not files:
            raise HTTPException(404)
        p = files[0]
    return FileResponse(p)


# ------------------------------------------------------------- speak ---

@app.get("/speak", response_class=HTMLResponse)
def speak_page(request: Request, modules: str | None = None, attempt: int | None = None):
    c = con()
    ids = [int(x) for x in modules.split(",") if x.strip().isdigit()] if modules else None
    p = prompts.build(c, ids)
    conv_id = prompts.start_session(c, ids) if p["prompt"] and not request.state.guest else None
    history = db.rows(c, "SELECT * FROM conversations WHERE completed_at IS NOT NULL ORDER BY completed_at DESC LIMIT 10")
    mods = study.modules_with_state(c)
    return render(request, "speak.html", active="extra", p=p, conv_id=conv_id, history=history, attempt=attempt,
                  week_done=len(study.conversations_this_week(c)), mods=[m for m in mods if m["state"]["finished"]],
                  selected=p["module_ids"], due=study.conversation_due(c, mods))


@app.post("/speak/{conv_id}/complete")
def speak_complete(conv_id: int, minutes: int = Form(10), self_rating: str = Form(""), feedback: str = Form(""),
                   review_items: str = Form(""), attempt: str = Form("")):
    c = con()
    att = int(attempt) if attempt.isdigit() else None
    prompts.complete_session(c, conv_id, minutes, self_rating, feedback, review_items, att)
    if att:
        a = db.row(c, "SELECT module_id FROM attempts WHERE id=?", (att,))
        return RedirectResponse(f"/module/{a['module_id']}", status_code=303)
    return RedirectResponse("/?spoke=1", status_code=303)


# ----------------------------------------------------------- library ---

# ------------------------------------------------------------ extras ---

@app.get("/extra", response_class=HTMLResponse)
def extra_page(request: Request):
    """Hub for optional activities: practice, background listening, reference pages."""
    c = con()
    mods = study.modules_with_state(c)
    gm = grammar.grammar_map(c)
    return render(request, "extra.html", mods_done=sum(1 for m in mods if m["state"]["finished"]),
                  week_done=len(study.conversations_this_week(c)), due=study.conversation_due(c, mods),
                  n_listen=len(listen.modules(c)), phrase_sets=myphrases.sets(c), rp=reading.progress(c),
                  n_met=c.execute("SELECT COUNT(*) FROM expressions WHERE status!='new'").fetchone()[0], gm_met=sum(1 for g in gm if g["met"]), gm_total=len(gm))


# ------------------------------------------------------- my phrases ---

@app.get("/phrases", response_class=HTMLResponse)
def phrases_page(request: Request):
    c = con()
    return render(request, "phrases.html", active="extra", sets=myphrases.sets(c),
                  n_pending=(db.row(c, "SELECT COUNT(*) n FROM my_phrases WHERE pending=1") or {}).get("n", 0))


@app.post("/phrases/add")
def phrases_add(text: str = Form(...), target: str = Form("auto"), new_title: str = Form("")):
    c = con()
    r = myphrases.add(c, text, target, new_title)
    msg = tr("Добавлено фраз: {n}", "Phrases added: {n}").format(n=r["added"])
    if r["duplicates"]:
        msg += tr(" · уже были: {n}", " · already there: {n}").format(n=r["duplicates"])
    dest = f"/phrases/{r['sets'][0]}" if len(r["sets"]) == 1 else "/phrases"
    return RedirectResponse(f"{dest}?msg={quote(msg)}", status_code=303)


@app.get("/phrases/{set_id}", response_class=HTMLResponse)
def phrase_set_page(request: Request, set_id: int):
    c = con()
    s = db.row(c, "SELECT * FROM phrase_sets WHERE id=?", (set_id,))
    if not s:
        raise HTTPException(404)
    return render(request, "phrase_set.html", active="extra", s=s, items=myphrases.phrases(c, set_id),
                  sets=myphrases.sets(c))


@app.post("/phrases/{set_id}/done")
def phrase_set_done(set_id: int):
    myphrases.practiced(con(), set_id)
    return {"ok": True}


@app.post("/phrases/{set_id}/rename")
def phrase_set_rename(set_id: int, title_ru: str = Form(...), title_en: str = Form("")):
    myphrases.rename_set(con(), set_id, title_ru, title_en)
    return RedirectResponse(f"/phrases/{set_id}", status_code=303)


@app.post("/phrases/{set_id}/note")
def phrase_set_note(set_id: int, note: str = Form("")):
    myphrases.set_note(con(), set_id, note)
    return RedirectResponse(f"/phrases/{set_id}", status_code=303)


@app.post("/phrases/{set_id}/delete")
def phrase_set_delete(set_id: int):
    myphrases.delete_set(con(), set_id)
    return RedirectResponse("/phrases", status_code=303)


@app.post("/phrase/{phrase_id}/edit")
def phrase_edit(phrase_id: int, hanzi: str = Form(...), pinyin: str = Form(""), meaning_ru: str = Form(""),
                meaning_en: str = Form(""), note: str = Form(""), set_id: int = Form(...)):
    c = con()
    old = db.row(c, "SELECT set_id FROM my_phrases WHERE id=?", (phrase_id,))
    myphrases.update(c, phrase_id, hanzi=hanzi.strip(), pinyin=pinyin.strip(), meaning_ru=meaning_ru.strip(),
                     meaning_en=meaning_en.strip(), note=note.strip(), set_id=set_id)
    return RedirectResponse(f"/phrases/{old['set_id'] if old else set_id}", status_code=303)


@app.post("/phrase/{phrase_id}/delete")
def phrase_delete(phrase_id: int):
    c = con()
    old = db.row(c, "SELECT set_id FROM my_phrases WHERE id=?", (phrase_id,))
    myphrases.delete(c, phrase_id)
    return RedirectResponse(f"/phrases/{old['set_id']}" if old else "/phrases", status_code=303)


# ------------------------------------------------------- grammar map ---

@app.get("/grammar", response_class=HTMLResponse)
def grammar_page(request: Request):
    i18n.from_request(request)
    gm = grammar.grammar_map(con())
    for g in gm:
        for e in g["met"] + g["upcoming"]:
            e["audio_url"] = config.media_url(e["audio_path"].split("/", 1)[1]) if e.get("audio_path") else None
    blocks = [{**b, "schemes": schemes.for_block(b["key"], gm)} for b in grammar.blocks(gm)]
    return render(request, "grammar.html", active="extra", blocks=blocks,
                  n_met=sum(1 for g in gm if g["met"]), n_total=len(gm),
                  max_met=max([len(g["met"]) for g in gm] + [1]))


@app.post("/grammar/{gid}/note")
def grammar_note(gid: str, note: str = Form("")):
    if gid not in grammar.IDS:
        raise HTTPException(404)
    grammar.set_user_note(con(), gid, note)
    return RedirectResponse(f"/grammar#g-{gid}", status_code=303)


# ------------------------------------------------- reading practice ---

@app.get("/reading", response_class=HTMLResponse)
def reading_page(request: Request):
    c = con()
    return render(request, "reading.html", active="extra", s=reading.session(c), rp=reading.progress(c))


@app.post("/api/reading")
def api_reading(kind: str = Form(...), item_id: int = Form(...), ok: int = Form(...)):
    if not reading.check(con(), kind, item_id, bool(ok)):
        raise HTTPException(404)
    return {"ok": True}


# ------------------------------------------------------- my vocabulary ---

@app.get("/vocab", response_class=HTMLResponse)
def vocab_page(request: Request, all: int = 0):
    c = con()
    exprs = db.rows(c, "SELECT e.*, m.title mtitle, json_extract(m.data, '$.title_en') mtitle_en, "
                       "(SELECT cl.audio_path FROM clips cl WHERE cl.expression_id=e.id ORDER BY cl.id LIMIT 1) audio_path "
                       "FROM expressions e LEFT JOIN modules m ON m.id=e.first_module_id "
                       "ORDER BY e.first_seen_at IS NULL, e.first_seen_at DESC, e.id")
    n_met = sum(1 for e in exprs if e["status"] != "new")
    n_all = len(exprs)
    if not all:
        exprs = [e for e in exprs if e["status"] != "new"]
    for e in exprs:
        e["audio_url"] = config.media_url(e["audio_path"].split("/", 1)[1]) if e["audio_path"] else None
    return render(request, "vocab.html", active="extra", exprs=exprs, n_met=n_met, n_all=n_all, show_all=bool(all))


# ------------------------------------------------- background listening ---

@app.get("/listen", response_class=HTMLResponse)
def listen_page(request: Request, mode: str = "zh-en-zh", module: int | None = None):
    mode = mode if mode in listen.MODES else listen.MODES[0]
    c = con()
    mods = listen.modules(c)
    for m in mods:
        m["d"] = {"title_en": m["title_en"]}
    ids = [m["id"] for m in mods]
    if module not in ids:  # default: the most recently finished module
        module = max(mods, key=lambda m: m["finished_at"] or "")["id"] if mods else None
    t = listen.track(c, module, mode) if module else None
    return render(request, "listen.html", active="extra", mode=mode, t=t, mods=mods, cur=module)


@app.get("/listen/{module_id}/{mode}.mp3")
def listen_audio(module_id: int, mode: str):
    t = listen.track(con(), module_id, mode)
    if not t:
        raise HTTPException(404)
    return FileResponse(t["mp3"], media_type="audio/mpeg", filename=f"chinese-m{module_id}-{t['mode']}.mp3",
                        content_disposition_type="inline", headers={"Cache-Control": "no-cache"})


@app.get("/library", response_class=HTMLResponse)
def library(request: Request):
    c = con()
    srcs = db.rows(c, "SELECT s.*, (SELECT COUNT(*) FROM videos v WHERE v.source_id=s.id) n FROM sources s ORDER BY id")
    vids = db.rows(c, "SELECT v.*, (SELECT m.id FROM module_videos mv JOIN modules m ON m.id=mv.module_id "
                      "WHERE mv.video_id=v.id) module_id FROM videos v "
                      "ORDER BY CASE v.status WHEN 'built' THEN 2 WHEN 'new' THEN 3 WHEN 'skipped' THEN 4 ELSE 1 END, "
                      "COALESCE(v.sort_key, 1e9), v.id")
    jobs = db.rows(c, "SELECT * FROM jobs ORDER BY id DESC LIMIT 6")
    for j in jobs:
        _refresh_job(c, j)
    cookies = config.expand(config.get("youtube", "cookies_file"))
    counts = {}
    for v in vids:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    return render(request, "library.html", srcs=srcs, vids=vids, jobs=jobs, counts=counts,
                  cookies_ok=cookies.exists(), cookies_path=str(cookies))


def _job(kind: str, args: list[str]) -> int:
    c = con()
    log = config.LOGS / f"job-{db.now().replace(':', '').replace('+', '_')}-{kind}.log"
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    with open(log, "w", encoding="utf-8") as f:
        p = subprocess.Popen([sys.executable, "-m", "cnlearn.cli", *args, "--job-log"], stdout=f,
                             stderr=subprocess.STDOUT, cwd=str(config.ROOT), env=env,
                             creationflags=0x08000000)  # CREATE_NO_WINDOW
    cur = c.execute("INSERT INTO jobs(kind,args,status,pid,log_path,started_at) VALUES(?,?,?,?,?,?)",
                    (kind, json.dumps(args), "running", p.pid, str(log), db.now()))
    c.commit()
    return cur.lastrowid


def _refresh_job(c, j: dict) -> None:
    if j["status"] != "running":
        return
    try:
        text = Path(j["log_path"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    if "[job] exit=" in text:
        ok = "[job] exit=0" in text
        j["status"] = "done" if ok else "failed"
        c.execute("UPDATE jobs SET status=?, finished_at=? WHERE id=?", (j["status"], db.now(), j["id"]))
        c.commit()


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(request: Request, job_id: int):
    c = con()
    j = db.row(c, "SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j:
        raise HTTPException(404)
    _refresh_job(c, j)
    try:
        log = Path(j["log_path"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        log = ""
    return render(request, "job.html", j=j, log=log[-20000:], active="library")


@app.post("/library/prepare")
def library_prepare(count: int = Form(1), video_id: str = Form("")):
    if video_id.isdigit():
        jid = _job("prepare", ["prepare", "--video", video_id])
    else:
        jid = _job("prepare", ["prepare", "--next", str(max(1, min(count, 10)))])
    return RedirectResponse(f"/jobs/{jid}", status_code=303)


@app.post("/library/add")
def library_add(kind: str = Form(...), value: str = Form(...), extra: str = Form("")):
    value = value.strip().strip('"')
    if kind == "channel":
        args = ["add-channel", value] + (["--filter", extra] if extra.strip() else [])
    elif kind == "video":
        args = ["add-video", value]
    elif kind == "local":
        args = ["add-local", value] + (["--title", extra] if extra.strip() else [])
    elif kind == "transcript":
        args = ["add-transcript", extra.strip(), value]
    else:
        raise HTTPException(400)
    jid = _job(f"add-{kind}", args)
    return RedirectResponse(f"/jobs/{jid}", status_code=303)


@app.post("/library/source/{source_id}/refresh")
def library_refresh(source_id: int):
    jid = _job("refresh", ["refresh", str(source_id)])
    return RedirectResponse(f"/jobs/{jid}", status_code=303)


@app.post("/library/video/{video_id}/status")
def library_video_status(video_id: int, status: str = Form(...)):
    if status not in ("queued", "skipped", "new"):
        raise HTTPException(400)
    c = con()
    c.execute("UPDATE videos SET status=?, status_detail=NULL, updated_at=? WHERE id=?", (status, db.now(), video_id))
    c.commit()
    return RedirectResponse("/library", status_code=303)


# ---------------------------------------------------------- progress ---

@app.get("/progress", response_class=HTMLResponse)
def progress(request: Request):
    c = con()
    mods = study.modules_with_state(c)
    for m in mods:
        m["secs"] = c.execute("SELECT COALESCE(SUM(s.seconds),0) FROM attempt_steps s JOIN attempts a "
                              "ON a.id=s.attempt_id WHERE a.module_id=?", (m["id"],)).fetchone()[0]
    hist = study.weekly_history(c, min(26, max(8, trends.weeks_since_start(c))))
    mx = max([h["minutes"] for h in hist] + [config.get("learner", "weekly_minutes_target")])
    convs = db.rows(c, "SELECT * FROM conversations WHERE completed_at IS NOT NULL ORDER BY completed_at DESC")
    total_minutes = (c.execute("SELECT COALESCE(SUM(seconds),0) FROM attempt_steps").fetchone()[0] / 60
                     + c.execute("SELECT COALESCE(SUM(minutes),0) FROM conversations").fetchone()[0])
    return render(request, "progress.html", mods=mods, hist=hist, hist_max=mx or 1, rp=reading.progress(c),
                  convs=convs, week=study.week_summary(c), total_minutes=total_minutes)


# -------------------------------------------------------------- anki ---

def _back(request: Request, fallback="/"):
    return RedirectResponse(request.headers.get("referer") or fallback, status_code=303)


@app.post("/anki/{action}")
def anki_action(request: Request, action: str, module_id: str = Form("")):
    c = con()
    msg = ""
    try:
        if action == "launch":
            msg = tr("Anki запускается…", "Starting Anki…") if anki.launch() else \
                tr("Anki не найден — укажите путь в config.toml", "Anki not found — set its path in config.toml")
        elif action == "review":
            if module_id.isdigit():
                anki.activate_module(c, int(module_id))
            anki.open_review()
            msg = tr("Открыто повторение в Anki", "Review opened in Anki")
        elif action == "activate" and module_id.isdigit():
            msg = tr("Активировано карточек: ", "Cards activated: ") + str(anki.activate_module(c, int(module_id)))
        elif action == "sync":
            st = anki.sync_notes(c, int(module_id) if module_id.isdigit() else None)
            anki.refresh_status(c)
            anki.sync_ankiweb()
            msg = tr("Карточки: +{a}, обновлено {u}; синхронизация с AnkiWeb запущена",
                     "Cards: +{a}, updated {u}; AnkiWeb sync started").format(a=st["added"], u=st["updated"])
        elif action == "ankiweb":
            anki.sync_ankiweb()
            msg = tr("Синхронизация с AnkiWeb запущена", "AnkiWeb sync started")
        elif action == "browse" and module_id.isdigit():
            m = db.row(c, "SELECT slug FROM modules WHERE id=?", (int(module_id),))
            anki.browse(f"tag:cnl::mod::{m['slug']}")
            msg = tr("Открыт браузер карточек", "Card browser opened")
        else:
            raise HTTPException(400)
    except anki.AnkiUnavailable:
        msg = tr("Anki не запущен (или не установлен AnkiConnect). Запустите Anki и повторите.",
                 "Anki is not running (or AnkiConnect is not installed). Start Anki and try again.")
    except HTTPException:
        raise
    except Exception as e:
        msg = tr("Ошибка Anki: ", "Anki error: ") + str(e)
    ref = request.headers.get("referer") or "/"
    sep = "&" if "?" in ref else "?"
    ref = ref.split("#")[0]
    return RedirectResponse(f"{ref}{sep}msg={quote(msg)}", status_code=303)


@app.get("/health")
def health():
    return {"ok": True}
