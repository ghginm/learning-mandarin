"""Attempts, steps, self-assessment, recommendations and progress statistics."""
from __future__ import annotations

import random
from datetime import datetime, timedelta

from . import config, db
from .i18n import LDict, tr

MODES = LDict(ru={
    "first": "Первое прохождение",
    "second": "Второе прохождение",
    "third": "Третье прохождение",
    "review": "Дополнительное повторение",
}, en={
    "first": "First pass",
    "second": "Second pass",
    "third": "Third pass",
    "review": "Extra review",
})
MODE_HINT = LDict(ru={
    "first": "Знакомство с видео и первичное понимание.",
    "second": "Повторное прослушивание с акцентом на ключевые выражения.",
    "third": "Минимум подсказок: проверка понимания и активация лексики.",
    "review": "Свободное повторение: всё, что считаете полезным.",
}, en={
    "first": "Getting to know the video and a first understanding.",
    "second": "Listening again with a focus on the key expressions.",
    "third": "Minimal hints: checking comprehension and activating vocabulary.",
    "review": "Free review: whatever you find useful.",
})
RATINGS = LDict(ru={
    "unclear": "Почти ничего не понятно",
    "partial": "Понятно частично",
    "mostly": "В основном понятно",
    "comfortable": "Комфортно",
}, en={
    "unclear": "Mostly unclear",
    "partial": "Partially understood",
    "mostly": "Mostly understood",
    "comfortable": "Comfortable",
})
STATUS = LDict(ru={"new": "не начато", "introduced": "знакомо", "learning": "учу", "familiar": "уверенно"},
               en={"new": "not started", "introduced": "introduced", "learning": "learning", "familiar": "confident"})
RATING_RANK = {"unclear": 0, "partial": 1, "mostly": 2, "comfortable": 3}

STEP_NAMES = LDict(ru={
    "watch": "Просмотр видео",
    "listen": "Аудирование",
    "shadow": "Shadowing",
    "build": "Собери фразу",
    "anki": "Повторение карточек",
    "speak": "Разговорная практика",
}, en={
    "watch": "Watch the video",
    "listen": "Focused listening",
    "shadow": "Shadowing",
    "build": "Build the sentence",
    "anki": "Card review",
    "speak": "Conversation practice",
})
STEP_ORDER = {
    "first": ["watch", "listen", "shadow", "anki", "speak"],
    "second": ["listen", "watch", "shadow", "build", "anki", "speak"],
    "third": ["watch", "listen", "shadow", "build", "speak", "anki"],
    "review": ["watch", "listen", "shadow", "build", "speak", "anki"],
}


def steps_for(con, attempt: dict) -> list[str]:
    """Steps of the attempt; "build" only when enough phrases for it have been met."""
    from . import syntax
    order = STEP_ORDER[attempt["mode"]]
    return order if "build" not in order or syntax.available(con) else [s for s in order if s != "build"]


INSTRUCTIONS = {
    ("watch", "first"): ("Посмотрите видео целиком, без пауз и без перевода. Не нужно понимать или запоминать каждое "
                         "слово: следите за ситуацией, предметами и жестами. Субтитры лучше не читать.",
                         "Watch the whole video without pausing or translating. You don't need to understand or "
                         "remember every word: follow the situation, the objects and the gestures. Better not to read "
                         "subtitles."),
    ("watch", "second"): ("Пересмотрите видео. Вы уже знаете ключевые фразы: замечайте, когда они звучат, и "
                          "обращайте внимание на то, что стало понятнее, чем в первый раз.",
                          "Watch the video again. You already know the key phrases: notice when they come up and "
                          "what has become clearer than the first time."),
    ("watch", "third"): ("Смотрите без подсказок и пауз. Цель — проверить, насколько хорошо вы понимаете видео на слух.",
                         "Watch without hints or pauses. The goal is to check how well you understand the video by "
                         "ear."),
    ("watch", "review"): ("Пересмотрите видео целиком или выборочно — как удобно.",
                          "Rewatch the whole video or just parts of it — whatever suits you."),
    ("listen", "first"): ("Слушайте каждый фрагмент 2–3 раза, прежде чем открыть текст. Сначала попробуйте понять "
                          "смысл на слух, затем проверьте себя: иероглифы → пиньинь → перевод. Отметьте, поняли ли вы "
                          "фрагмент на слух.",
                          "Listen to each clip 2–3 times before opening the text. First try to get the meaning by "
                          "ear, then check yourself: characters → pinyin → translation. Mark whether you understood "
                          "the clip by ear."),
    ("listen", "second"): ("Сначала прослушайте ключевые фрагменты: контекст вам уже знаком. Старайтесь понять смысл "
                           "до того, как откроете текст. Отмечайте, что понятно на слух.",
                           "Listen to the key clips first: you already know the context. Try to get the meaning "
                           "before opening the text. Mark what you understand by ear."),
    ("listen", "third"): ("Проверка понимания: прослушайте фрагмент (можно 2 раза), отметьте «понял / не понял», и "
                          "только потом откройте текст для проверки.",
                          "Comprehension check: listen to the clip (twice is fine), mark \"got it / didn't get "
                          "it\", and only then open the text to check."),
    ("listen", "review"): ("Прослушайте фрагменты, отметьте понятые на слух, откройте текст только при необходимости.",
                           "Listen to the clips, mark the ones you understood by ear, open the text only if needed."),
    ("shadow", "first"): ("Для каждой фразы: прослушайте 2 раза, затем включите «Повтор с паузой» и повторяйте за "
                          "диктором в паузах. Копируйте тоны, ритм и интонацию, а не отдельные слова. Можно "
                          "записать себя и сравнить с оригиналом.",
                          "For each phrase: listen twice, then turn on \"Repeat with pauses\" and repeat after the "
                          "speaker in the pauses. Copy the tones, rhythm and intonation, not individual words. You "
                          "can record yourself and compare with the original."),
    ("shadow", "second"): ("Повторяйте одновременно с диктором (настоящий shadowing): сначала на замедленной "
                           "скорости, затем на обычной. По желанию запишите себя и сравните.",
                           "Speak along with the speaker (real shadowing): first at reduced speed, then at normal "
                           "speed. Optionally record yourself and compare."),
    ("shadow", "third"): ("Активация: посмотрите на перевод и попробуйте сказать фразу сами, затем прослушайте "
                          "оригинал и повторите за диктором.",
                          "Activation: look at the translation and try to say the phrase yourself, then listen to "
                          "the original and repeat after the speaker."),
    ("shadow", "review"): ("Повторяйте фразы за диктором или проговаривайте их по переводу — как полезнее.",
                           "Repeat the phrases after the speaker or say them from the translation — whichever "
                           "helps more."),
    ("build", None): ("Одна конструкция за проход, около 5 минут. Послушайте примеры, соберите фразы из слов, потом "
                      "скажите свои. Говорите вслух: порядок слов запоминается, когда строишь фразу сам.",
                      "One construction per pass, about 5 minutes. Listen to the examples, put the words in order, then "
                      "say your own phrases. Speak out loud: word order sticks when you build the sentence yourself."),
    ("anki", None): ("Карточки модуля находятся в колоде «{deck}». Пройдите сегодняшнее повторение в Anki на ПК или "
                     "на телефоне: сначала услышьте фразу, скажите вслух, что поняли, затем откройте ответ. "
                     "Не нужно выучивать всё сразу: Anki сам распределит повторения.",
                     "The module's cards are in the \"{deck}\" deck. Do today's review in Anki on your PC or "
                     "phone: first hear the phrase, say out loud what you understood, then reveal the answer. "
                     "No need to learn everything at once: Anki spaces the reviews for you."),
    ("speak", None): ("10 минут голосовой практики с ChatGPT Voice на фразах модуля. Скопируйте готовый контекст, "
                      "вставьте его в ChatGPT и включите голосовой режим. Для новичка это тренировка фраз на вашем "
                      "языке, а не свободный разговор на китайском: сложность растёт вместе с числом изученных фраз.",
                      "10 minutes of voice practice with ChatGPT Voice on the module's phrases. Copy the prepared "
                      "context, paste it into ChatGPT and switch on voice mode. For a beginner it is a phrase drill in "
                      "your language, not a free conversation in Chinese: it gets harder as you learn more phrases."),
}


def title(m: dict) -> str:
    """Module title in the current UI language."""
    return tr(m["title"], (m.get("d") or db.module_data(m)).get("title_en") or m["title"])


def instruction(step: str, mode: str) -> str:
    t = INSTRUCTIONS.get((step, mode)) or INSTRUCTIONS.get((step, None))
    return tr(*t).format(deck=config.get("anki", "deck")) if t else ""


def step_minutes(step: str, mode: str, video_minutes: float, n_items: int, n_shadow: int) -> int:
    if step == "watch":
        return max(3, round(video_minutes + 2))
    if step == "listen":
        return max(5, round(n_items * (0.6 if mode in ("third", "review") else 1.0)))
    if step == "shadow":
        return max(5, round(n_shadow * (1.6 if mode == "first" else 1.0)))
    if step == "build":
        return 5
    if step == "anki":
        return 10
    return config.get("learner", "conversation_minutes")


# ------------------------------------------------------------- dates ---

def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def week_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now().astimezone()
    d = now - timedelta(days=now.weekday())
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def days_ago(s: str | None) -> float | None:
    d = _dt(s)
    return None if d is None else (datetime.now().astimezone() - d).total_seconds() / 86400


# ---------------------------------------------------------- attempts ---

def active_attempt(con, module_id: int | None = None) -> dict | None:
    q = "SELECT * FROM attempts WHERE finished_at IS NULL AND abandoned=0"
    p: tuple = ()
    if module_id:
        q += " AND module_id=?"
        p = (module_id,)
    return db.row(con, q + " ORDER BY started_at DESC LIMIT 1", p)


def finished_attempts(con, module_id: int) -> list[dict]:
    return db.rows(con, "SELECT * FROM attempts WHERE module_id=? AND finished_at IS NOT NULL ORDER BY finished_at",
                   (module_id,))


def suggested_mode(n_finished: int) -> str:
    return ["first", "second", "third"][n_finished] if n_finished < 3 else "review"


# Extra phrases (module_items.tier = 2) open once the module has a finished pass: the first pass stays light,
# repeat passes bring new material. SQL condition "this module item is open":
# (tier 3 = third wave, opens after two finished passes).
ITEM_OPEN = ("(mi.tier <= 1 AND EXISTS (SELECT 1 FROM attempts a WHERE a.module_id = mi.module_id)) OR "
             "(mi.tier >= 2 AND (SELECT COUNT(*) FROM attempts a WHERE a.module_id = mi.module_id "
             "AND a.finished_at IS NOT NULL AND a.abandoned = 0) >= mi.tier - 1)")


def open_tier(con, module_id: int) -> int:
    """Highest wave of phrases open in the module: 1 (core), 2 after the first finished pass, 3 after the second."""
    n = con.execute("SELECT COUNT(*) FROM attempts WHERE module_id=? AND finished_at IS NOT NULL AND abandoned=0",
                    (module_id,)).fetchone()[0]
    return min(n + 1, 3)


def practice_order(items: list[dict], attempt: dict, step: str, finished: list[dict]) -> list[dict]:
    """Phrases of a listening/shadowing step. First pass: video order. Repeat passes: shuffled, so that the learner
    recognises the phrase and not its place in the list. The order is fixed per attempt and step (a page reload
    keeps it). Phrases opened since the last finished pass are new: they stay a separate block (`fresh`) after the
    familiar ones, later everything is mixed."""
    last = max((_dt(a["finished_at"]) for a in finished), default=None)
    items = [{**i, "fresh": bool(last and (not i["first_seen_at"] or _dt(i["first_seen_at"]) >= last))} for i in items]
    if attempt["mode"] == "first" and not finished:
        return items
    rng = random.Random(f"{attempt['id']}:{step}")
    known = [i for i in items if not i["fresh"]]
    fresh = [i for i in items if i["fresh"]]
    rng.shuffle(known)
    rng.shuffle(fresh)
    return known + fresh


# Shadowing: how many phrases are on the page at once; the other open phrases are behind a button.
SHADOW_SHOWN = {"first": 8, "second": 12, "third": 15, "review": 15}


def shadow_split(items: list[dict], mode: str) -> int:
    """Mark the phrases beyond SHADOW_SHOWN as `later`; returns their number. Shown first: those picked for shadowing
    when the module was prepared, then newly opened ones, then the rest; long ones last."""
    def rank(i: dict):
        long = (i["end"] or 0) - (i["start"] or 0) > 6 or len(i["hanzi"]) > 16
        return (not i["shadow"], long, not i["fresh"])
    late = sorted(items, key=rank)[SHADOW_SHOWN[mode]:]
    for i in late:
        i["later"] = True
    return len(late)


def _mark_seen(con, module_id: int) -> None:
    """Expressions/words of the module's open items count as met (status introduced)."""
    con.execute(f"UPDATE expressions SET first_seen_at=? WHERE first_seen_at IS NULL AND id IN "
                f"(SELECT expression_id FROM module_items mi WHERE mi.module_id=? AND ({ITEM_OPEN}))",
                (db.now(), module_id))
    con.execute(f"UPDATE words SET first_seen_at=? WHERE first_seen_at IS NULL AND id IN (SELECT ew.word_id FROM "
                f"expression_words ew JOIN module_items mi ON mi.expression_id=ew.expression_id "
                f"WHERE mi.module_id=? AND ({ITEM_OPEN}))", (db.now(), module_id))
    con.commit()


def unlock_extras(con, module_id: int) -> int:
    """Open the module's extra phrases if it is past its first pass: mark them met, activate their Anki cards."""
    if open_tier(con, module_id) < 2 or not con.execute(
            "SELECT 1 FROM module_items WHERE module_id=? AND tier >= 2", (module_id,)).fetchone():
        return 0
    _mark_seen(con, module_id)
    from . import anki
    anki.update_statuses(con)
    try:
        if anki.available():
            return anki.activate_module(con, module_id)
    except Exception as e:  # never block studying because of Anki
        print(f"[anki] activation skipped: {e}")
    return 0


def start_attempt(con, module_id: int, mode: str | None = None) -> int:
    act = active_attempt(con, module_id)
    if act:
        return act["id"]
    mode = mode or suggested_mode(len(finished_attempts(con, module_id)))
    cur = con.execute("INSERT INTO attempts(module_id,mode,started_at) VALUES(?,?,?)", (module_id, mode, db.now()))
    con.commit()
    _mark_seen(con, module_id)
    from . import anki
    anki.update_statuses(con)
    try:
        if anki.available():
            anki.activate_module(con, module_id)
    except Exception as e:  # never block studying because of Anki
        print(f"[anki] activation skipped: {e}")
    return cur.lastrowid


def steps_done(con, attempt_id: int) -> dict[str, dict]:
    return {r["step"]: r for r in db.rows(con, "SELECT * FROM attempt_steps WHERE attempt_id=?", (attempt_id,))}


def complete_step(con, attempt_id: int, step: str, seconds: int = 0) -> None:
    con.execute("INSERT INTO attempt_steps(attempt_id,step,completed_at,seconds) VALUES(?,?,?,?) "
                "ON CONFLICT(attempt_id,step) DO UPDATE SET seconds=attempt_steps.seconds+excluded.seconds",
                (attempt_id, step, db.now(), max(0, int(seconds))))
    con.commit()


def uncomplete_step(con, attempt_id: int, step: str) -> None:
    con.execute("DELETE FROM attempt_steps WHERE attempt_id=? AND step=?", (attempt_id, step))
    con.commit()


def finish_attempt(con, attempt_id: int, rating: str, notes: str = "") -> None:
    con.execute("UPDATE attempts SET finished_at=?, rating=?, notes=? WHERE id=?",
                (db.now(), rating if rating in RATINGS else None, notes or None, attempt_id))
    con.commit()
    mid = con.execute("SELECT module_id FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if mid:
        unlock_extras(con, mid[0])


def abandon_attempt(con, attempt_id: int) -> None:
    con.execute("UPDATE attempts SET abandoned=1 WHERE id=?", (attempt_id,))
    con.commit()


def clip_check(con, attempt_id: int, expression_id: int, understood: bool) -> None:
    con.execute("INSERT INTO clip_checks(attempt_id,expression_id,understood,checked_at) VALUES(?,?,?,?) "
                "ON CONFLICT(attempt_id,expression_id) DO UPDATE SET understood=excluded.understood, "
                "checked_at=excluded.checked_at", (attempt_id, expression_id, int(understood), db.now()))
    con.commit()


# ------------------------------------------------------ module state ---

def module_state(con, mod: dict) -> dict:
    fin = finished_attempts(con, mod["id"])
    act = active_attempt(con, mod["id"])
    last = fin[-1] if fin else None
    rating = last["rating"] if last else None
    rank = RATING_RANK.get(rating, -1)
    since = days_ago(last["finished_at"]) if last else None
    n = len(fin)
    if not fin:
        need, why = False, ""
    elif rank <= 0:
        need, why = True, tr("материал пока почти непонятен", "the material is still mostly unclear")
    elif rank == 1:
        need, why = True, tr("понятно частично", "partially understood")
    elif rank == 2 and n < 3 and (since or 0) >= 4:
        need, why = True, tr("закрепить третьим прохождением", "consolidate with a third pass")
    elif rank == 3 and (since or 0) >= 30:
        need, why = True, tr("давно не повторяли", "not reviewed for a long time")
    else:
        need, why = False, ""
    eligible_speak = (n >= 2 and rank >= 1) or (n >= 1 and rank >= 2)
    return {"finished": n, "attempts": fin, "active": act, "last_rating": rating,
            "last_rating_label": RATINGS.get(rating, ""), "days_since": since, "needs_repeat": need,
            "repeat_reason": why, "eligible_speak": eligible_speak, "suggested_mode": suggested_mode(n),
            "started": bool(fin or act)}


def modules_with_state(con, include_archived=False) -> list[dict]:
    q = "SELECT * FROM modules" + ("" if include_archived else " WHERE status != 'archived'") + " ORDER BY seq, id"
    out = []
    for m in db.rows(con, q):
        m["state"] = module_state(con, m)
        m["d"] = db.module_data(m)
        out.append(m)
    return out


def next_step(con, attempt: dict, eligible_speak: bool = True) -> str | None:
    done = steps_done(con, attempt["id"])
    for s in steps_for(con, attempt):
        if s == "speak" and not eligible_speak and attempt["mode"] == "first":
            continue
        if s not in done:
            return s
    return None


# ------------------------------------------------------ conversation ---

def conversations_this_week(con) -> list[dict]:
    return db.rows(con, "SELECT * FROM conversations WHERE completed_at >= ? ORDER BY completed_at",
                   (week_start().isoformat(),))


def conversation_due(con, mods: list[dict]) -> bool:
    if not any(m["state"]["eligible_speak"] for m in mods):
        return False
    done = conversations_this_week(con)
    target = config.get("learner", "conversations_per_week")
    if len(done) >= target:
        return False
    last = db.row(con, "SELECT completed_at FROM conversations WHERE completed_at IS NOT NULL "
                       "ORDER BY completed_at DESC LIMIT 1")
    gap = days_ago(last["completed_at"]) if last else None
    days_left = 7 - datetime.now().weekday()
    return gap is None or gap >= 2 or (target - len(done)) >= days_left


def speak_modules(con, mods: list[dict] | None = None, limit: int = 2) -> list[dict]:
    """Modules to base a conversation on: eligible ones, most recently studied first."""
    mods = mods if mods is not None else modules_with_state(con)
    el = [m for m in mods if m["state"]["eligible_speak"]]
    el.sort(key=lambda m: m["state"]["attempts"][-1]["finished_at"] if m["state"]["attempts"] else "", reverse=True)
    if not el:  # fall back to whatever was studied most recently
        el = [m for m in mods if m["state"]["finished"]]
        el.sort(key=lambda m: m["state"]["attempts"][-1]["finished_at"], reverse=True)
    return el[:limit]


# ---------------------------------------------------- recommendation ---

def recommend(con) -> dict:
    """The single answer to "What should I do today?" plus alternatives (never a hard restriction)."""
    mods = modules_with_state(con)
    by_id = {m["id"]: m for m in mods}
    alts: list[dict] = []

    act = active_attempt(con)
    if act and act["module_id"] in by_id:
        m = by_id[act["module_id"]]
        nxt = next_step(con, act, m["state"]["eligible_speak"])
        return {"kind": "continue", "module": m, "attempt": act, "step": nxt,
                "title": tr("Продолжить: ", "Continue: ") + title(m),
                "subtitle": f"{MODES[act['mode']]} · " + (tr("следующий шаг — ", "next step — ") + STEP_NAMES[nxt] if nxt
                                                          else tr("все шаги пройдены, оцените понимание",
                                                                  "all steps done, rate your understanding")),
                "url": f"/module/{m['id']}" + (f"?step={nxt}" if nxt else "#finish"), "alts": alts}

    finished = [m for m in mods if m["state"]["finished"]]
    finished.sort(key=lambda m: m["state"]["attempts"][-1]["finished_at"], reverse=True)
    new_mods = [m for m in mods if not m["state"]["started"]]
    repeat = [m for m in finished if m["state"]["needs_repeat"]]

    def rep(m):
        return {"kind": "repeat", "module": m, "title": tr("Повторить: ", "Review: ") + title(m),
                "subtitle": f"{MODES[m['state']['suggested_mode']]} · {m['state']['repeat_reason']}",
                "url": f"/module/{m['id']}"}

    def new(m):
        return {"kind": "new", "module": m, "title": tr("Новый модуль: ", "New module: ") + title(m),
                "subtitle": f"{MODES['first']} · {m.get('topic') or ''}".strip(" ·"), "url": f"/module/{m['id']}"}

    speak = {"kind": "speak", "title": tr("Разговорная практика с ChatGPT", "Conversation practice with ChatGPT"),
             "subtitle": f"{config.get('learner', 'conversation_minutes')} "
                         + tr("минут · контекст уже подготовлен", "minutes · the context is ready"),
             "url": "/speak"}

    order: list[dict] = []
    if finished and finished[0]["state"]["last_rating"] == "unclear":
        order.append(rep(finished[0]))
    if conversation_due(con, mods):
        order.append(speak)
    order += [rep(m) for m in repeat if m["state"]["last_rating"] in ("unclear", "partial")]
    order += [new(m) for m in new_mods[:2]]
    order += [rep(m) for m in repeat if m["state"]["last_rating"] not in ("unclear", "partial")]
    seen, uniq = set(), []
    for o in order:
        k = (o["kind"], o.get("module", {}).get("id"))
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    if not uniq:
        return {"kind": "prepare", "title": tr("Подготовить новый материал", "Prepare new material"),
                "subtitle": tr("Все готовые модули пройдены — запустите подготовку следующих видео.",
                               "All prepared modules are done — start preparing the next videos."),
                "url": "/library", "alts": []}
    first = uniq[0]
    first["alts"] = uniq[1:4]
    return first


# ---------------------------------------------------------- progress ---

MAX_STEP = 90 * 60   # seconds one step can count for: more means the page was left open, not studied


def day_minutes(con) -> dict[str, float]:
    """Minutes of study per day ("YYYY-MM-DD"). Cards count by Anki's own log; the page timer of the Anki step (cards are
    reviewed on the phone, not on the page) is used only for days Anki knows nothing about."""
    return {r["day"]: r["m"] or 0 for r in db.rows(con, f"""
        SELECT day, SUM(m) m FROM (
            SELECT substr(completed_at,1,10) day, MIN(seconds,{MAX_STEP})/60.0 m FROM attempt_steps
            WHERE step <> 'anki' OR substr(completed_at,1,10) NOT IN (SELECT day FROM anki_days)
            UNION ALL SELECT substr(completed_at,1,10), minutes FROM conversations WHERE completed_at IS NOT NULL
            UNION ALL SELECT day, minutes FROM anki_days) GROUP BY day ORDER BY day""")}


def week_minutes(con, start: datetime, end: datetime) -> float:
    a, b = start.date().isoformat(), end.date().isoformat()
    return sum(m for d, m in day_minutes(con).items() if a <= d < b)


def anki_step_minutes(con) -> int:
    """What a day of cards really takes: the average of the last 7 days with reviews, to 5 minutes."""
    m = [r["minutes"] for r in db.rows(con, "SELECT minutes FROM anki_days WHERE day < ? ORDER BY day DESC LIMIT 7",
                                      (datetime.now().date().isoformat(),))]
    return max(5, 5 * round(sum(m) / len(m) / 5)) if m else step_minutes("anki", "first", 0, 0, 0)


def week_summary(con) -> dict:
    ws = week_start()
    we = ws + timedelta(days=7)
    steps = con.execute("SELECT COUNT(*) FROM attempt_steps WHERE completed_at >= ?", (ws.isoformat(),)).fetchone()[0]
    fin = con.execute("SELECT COUNT(*) FROM attempts WHERE finished_at >= ?", (ws.isoformat(),)).fetchone()[0]
    convs = len(conversations_this_week(con))
    minutes = round(week_minutes(con, ws, we))
    cards = con.execute("SELECT COALESCE(SUM(minutes),0) FROM anki_days WHERE day >= ?", (ws.date().isoformat(),)).fetchone()[0]
    target = config.get("learner", "weekly_minutes_target")
    scale = max(minutes, target) or 1  # past the goal the bar keeps growing: goal part + extra part
    return {"minutes": minutes, "cards": round(cards), "target": target, "pct": min(100, round(100 * minutes / target)) if target else 0,
            "met": bool(target) and minutes >= target, "over": max(0, minutes - target) if target else 0,
            "ratio": round(minutes / target, 1) if target else 0,
            "bar_goal": round(100 * min(minutes, target) / scale), "bar_over": round(100 * max(0, minutes - target) / scale),
            "goal_mark": round(100 * target / scale), "streak": goal_streak(con),
            "steps": steps, "attempts_finished": fin, "conversations": convs,
            "conversations_target": config.get("learner", "conversations_per_week")}


def goal_streak(con) -> int:
    """Weeks in a row with the weekly goal met: the current week counts once met, otherwise from last week back."""
    target = config.get("learner", "weekly_minutes_target")
    if not target:
        return 0
    ws, n = week_start(), 0
    if week_minutes(con, ws, ws + timedelta(days=7)) >= target:
        n = 1
    for i in range(1, 104):
        s = ws - timedelta(days=7 * i)
        if week_minutes(con, s, s + timedelta(days=7)) < target:
            break
        n += 1
    return n


def weekly_history(con, weeks: int = 8) -> list[dict]:
    ws = week_start()
    target = config.get("learner", "weekly_minutes_target")
    out = []
    for i in range(weeks - 1, -1, -1):
        s = ws - timedelta(days=7 * i)
        m = round(week_minutes(con, s, s + timedelta(days=7)))
        out.append({"label": s.strftime("%d.%m"), "minutes": m, "met": bool(target) and m >= target,
                    # share of the bar (from the bottom) that is within the goal; above it is extra
                    "goal_frac": round(100 * target / m) if target and m > target else 100})
    return out


def vocab_counts(con) -> dict:
    out = {r["status"]: r["n"] for r in db.rows(con, "SELECT status, COUNT(*) n FROM expressions GROUP BY status")}
    out["words_known_from_notes"] = con.execute("SELECT COUNT(*) FROM words WHERE source='notes'").fetchone()[0]
    out["words_with_meaning"] = con.execute(
        "SELECT COUNT(*) FROM words WHERE meaning_ru IS NOT NULL OR meaning_en IS NOT NULL").fetchone()[0]
    return out
