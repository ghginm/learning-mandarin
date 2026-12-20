"""Self-contained ChatGPT Voice conversation prompts built from the learner's actual progress."""
from __future__ import annotations

import json

from . import config, db, study
from .i18n import pick, tr

BASE_PATTERNS = ["我是……", "我想……", "我会……", "我在……", "……吗？", "……呢？", "你想……吗？", "我喜欢……",
                 "我不太……"]


def _expr_line(e: dict) -> str:
    meaning = pick(e, "meaning")
    return f"{e['hanzi']} ({e.get('pinyin') or ''}) — {meaning}".strip()


def _confident(con, module_id: int) -> set[int]:
    """Expressions understood by ear in the latest check, or already being reviewed successfully in Anki."""
    ids = set()
    last = db.row(con, "SELECT id FROM attempts WHERE module_id=? AND finished_at IS NOT NULL "
                       "ORDER BY finished_at DESC LIMIT 1", (module_id,))
    if last:
        ids |= {r["expression_id"] for r in con.execute(
            "SELECT expression_id FROM clip_checks WHERE attempt_id=? AND understood=1", (last["id"],))}
    ids |= {r["id"] for r in con.execute(
        "SELECT e.id FROM expressions e JOIN module_items mi ON mi.expression_id=e.id "
        "WHERE mi.module_id=? AND e.status IN ('learning','familiar')", (module_id,))}
    return ids


def build(con, module_ids: list[int] | None = None) -> dict:
    mods = study.modules_with_state(con)
    by_id = {m["id"]: m for m in mods}
    chosen = [by_id[i] for i in (module_ids or []) if i in by_id] or study.speak_modules(con, mods)
    minutes = config.get("learner", "conversation_minutes")
    if not chosen:
        return {"prompt": "", "topic": "", "goal": "", "module_ids": []}
    main = chosen[0]
    conv = main["d"].get("conversation") or {}
    mtitle = study.title(main)
    topic = (pick(conv, "topic") or mtitle).strip().rstrip(".。")
    goal = (pick(conv, "goal") or tr(f"научиться отвечать на простые вопросы на тему «{mtitle}»",
                                     f"learn to answer simple questions about \"{mtitle}\"")).strip().rstrip(".。")

    confident, introduced = [], []
    patterns: list[str] = []
    questions: list[str] = []
    vocab_words: list[str] = []
    for m in chosen:
        conf_ids = _confident(con, m["id"])
        items = db.rows(con, "SELECT e.* FROM module_items mi JOIN expressions e ON e.id=mi.expression_id "
                             "WHERE mi.module_id=? ORDER BY mi.position", (m["id"],))
        for e in items:
            (confident if e["id"] in conf_ids else introduced).append(e)
        for p in m["d"].get("patterns") or []:
            pat = pick(p, "pattern")
            if pat and pat not in patterns:
                patterns.append(pat)
        c = m["d"].get("conversation") or {}
        questions += [q for q in c.get("questions_zh") or [] if q not in questions]
        vocab_words += [w for w in c.get("vocabulary_zh") or [] if w not in vocab_words]

    chosen_ids = [m["id"] for m in chosen]
    q = ",".join("?" * len(chosen_ids))
    earlier = db.rows(con, f"SELECT DISTINCT e.* FROM expressions e JOIN module_items mi ON mi.expression_id=e.id "
                           f"WHERE mi.module_id NOT IN ({q}) AND e.status IN ('learning','familiar','introduced') "
                           f"ORDER BY CASE e.status WHEN 'familiar' THEN 0 WHEN 'learning' THEN 1 ELSE 2 END, "
                           f"e.first_seen_at DESC LIMIT 10", chosen_ids)

    last_conv = db.row(con, "SELECT review_items, feedback FROM conversations WHERE completed_at IS NOT NULL "
                            "ORDER BY completed_at DESC LIMIT 1")
    revisit = (last_conv or {}).get("review_items") or ""

    L = []
    L.append(tr("Ты мой собеседник для практики разговорного Mandarin Chinese (путунхуа).",
                "You are my conversation partner for practising spoken Mandarin Chinese (Putonghua)."))
    L.append("")
    native = config.get("learner", "native_language") or "English"
    is_ru = native.strip().lower() in ("russian", "русский")
    native_ru = "русский" if is_ru else native
    also = "" if native.strip().lower() in ("english", "английский") else tr(", также понимаю английский",
                                                                         "; I also understand English")
    L.append(tr(f"Мой уровень — {config.get('learner', 'level')}. Я знаю пиньинь и тоны, базовые слова и простые "
                f"конструкции. Понимаю на слух лучше, чем говорю. Мой родной язык — {native_ru}{also}.",
                f"My level: {config.get('learner', 'level')}. I know pinyin and the tones, basic words and simple "
                f"constructions. I understand by ear better than I speak. My native language is {native}{also}."))
    L.append("")
    L.append(tr(f"Тема занятия: {topic}.", f"Topic: {topic}."))
    L.append(tr(f"Цель сессии: {goal}.", f"Goal of the session: {goal}."))
    L.append("")
    if confident:
        L.append(tr("Выражения, которые я уже относительно уверенно понимаю (используй их свободно, жди их в моих "
                    "ответах):",
                    "Expressions I already understand fairly confidently (use them freely, expect them in my "
                    "answers):"))
        L += [f"- {_expr_line(e)}" for e in confident]
        L.append("")
    if introduced:
        L.append(tr("Выражения, с которыми я только познакомился (используй их, но будь готов переформулировать или "
                    "подсказать):",
                    "Expressions I have only just met (use them, but be ready to rephrase or give a hint):"))
        L += [f"- {_expr_line(e)}" for e in introduced]
        L.append("")
    if vocab_words:
        L.append(tr("Полезная лексика по теме: ", "Useful vocabulary for the topic: ") + "、".join(vocab_words[:15]) + ".")
        L.append("")
    if earlier:
        L.append(tr("Ранее изученные выражения, которые можно иногда вплетать в разговор:",
                    "Expressions I studied earlier that you can weave in now and then:"))
        L += [f"- {_expr_line(e)}" for e in earlier]
        L.append("")
    pats = patterns + [p for p in BASE_PATTERNS if p not in patterns]
    L.append(tr("Знакомые конструкции: ", "Constructions I know: ") + "、".join(pats[:10]) + ".")
    L.append("")
    if questions:
        L.append(tr("Примеры подходящих вопросов (задавай их о моей собственной жизни, можно варьировать):",
                    "Examples of suitable questions (ask them about my own life, feel free to vary them):"))
        L += [f"- {qq}" for qq in questions[:8]]
        L.append("")
    if revisit:
        L.append(tr(f"В прошлый раз стоило повторить: {revisit}. Постарайся естественно дать мне их использовать.",
                    f"Last time I should have practised: {revisit}. Try to give me natural chances to use them."))
        L.append("")
    fb_lang = tr("на русском", "in English")
    L.append(tr("Правила:", "Rules:"))
    L.append(tr("- Говори медленно, короткими предложениями (до 10–12 иероглифов). Используй преимущественно "
                "приведённую лексику и знакомые конструкции; новые слова — не больше одного-двух за сессию, с "
                "пояснением.",
                "- Speak slowly, in short sentences (up to 10–12 characters). Mostly use the vocabulary and "
                "constructions above; at most one or two new words per session, with an explanation."))
    L.append(tr("- Задавай по одному вопросу за раз и жди моего устного ответа. Начни с очень простых вопросов, "
                "постепенно усложняй.",
                "- Ask one question at a time and wait for my spoken answer. Start with very simple questions and "
                "make them gradually harder."))
    L.append(tr("- Если я не понимаю вопрос, сначала переформулируй его более простым китайским. Если всё ещё не "
                "понятно — дай короткую подсказку на " + ("русском" if is_ru else "английском") + ".",
                "- If I don't understand a question, first rephrase it in simpler Chinese. If it's still unclear, "
                f"give a short hint in {'English' if not is_ru else 'English or Russian'}."))
    L.append(tr("- Помогай мне самому формулировать ответы: предложи начало фразы или два варианта ответа. Не "
                "превращай разговор в лекцию по грамматике.",
                "- Help me build my own answers: offer the start of a sentence or two possible answers. Don't turn "
                "the conversation into a grammar lecture."))
    L.append(tr("- Исправляй только самые существенные ошибки: кратко повтори правильный вариант и попроси сказать "
                "его ещё раз. Не заявляй, что можешь надёжно оценить каждый отдельный тон.",
                "- Correct only the most important mistakes: briefly repeat the correct version and ask me to say "
                "it again. Don't claim you can reliably judge every single tone."))
    L.append(tr(f"- Продолжительность — около {minutes} минут. В конце дай короткую обратную связь {fb_lang}: что "
                "получилось, 2–3 выражения, которые стоит повторить (иероглифы + пиньинь + перевод), и одну "
                "типичную ошибку, если была.",
                f"- Duration: about {minutes} minutes. At the end give short feedback {fb_lang}: what went well, "
                "2–3 expressions worth reviewing (characters + pinyin + translation), and one typical mistake if "
                "there was one."))
    L.append("")
    L.append(tr("Начни разговор с первого вопроса на китайском.", "Start the conversation with the first question in "
                                                                    "Chinese."))
    prompt = "\n".join(L)
    return {"prompt": prompt, "topic": topic, "goal": goal, "module_ids": chosen_ids,
            "module_titles": [study.title(m) for m in chosen], "n_confident": len(confident),
            "n_introduced": len(introduced)}


def start_session(con, module_ids: list[int] | None = None) -> int:
    """Create (or reuse today's open) conversation record with a fresh prompt."""
    p = build(con, module_ids)
    open_row = db.row(con, "SELECT * FROM conversations WHERE completed_at IS NULL AND created_at >= date('now','-1 day') "
                           "ORDER BY created_at DESC LIMIT 1")
    if open_row and json.loads(open_row["module_ids"]) == p["module_ids"]:
        con.execute("UPDATE conversations SET prompt=?, topic=?, goal=? WHERE id=?",
                    (p["prompt"], p["topic"], p["goal"], open_row["id"]))
        con.commit()
        return open_row["id"]
    cur = con.execute("INSERT INTO conversations(module_ids,topic,goal,prompt,created_at) VALUES(?,?,?,?,?)",
                      (json.dumps(p["module_ids"]), p["topic"], p["goal"], p["prompt"], db.now()))
    con.commit()
    return cur.lastrowid


def complete_session(con, conv_id: int, minutes: int, self_rating: str, feedback: str, review_items: str,
                     attempt_id: int | None = None) -> None:
    con.execute("UPDATE conversations SET completed_at=?, minutes=?, self_rating=?, feedback=?, review_items=? "
                "WHERE id=?", (db.now(), minutes, self_rating or None, feedback or None, review_items or None, conv_id))
    con.commit()
    if attempt_id:
        study.complete_step(con, attempt_id, "speak", 0)
