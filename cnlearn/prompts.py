"""Self-contained ChatGPT Voice conversation prompts built from the learner's actual progress."""
from __future__ import annotations

import json
import re
from difflib import SequenceMatcher

from . import config, db, study, syntax, textutil
from .i18n import pick, tr

BASE_PATTERNS = ["我是……", "我想……", "我会……", "我在……", "……吗？", "……呢？", "你想……吗？", "我喜欢……",
                 "我不太……"]


def _expr_line(e: dict) -> str:
    meaning = pick(e, "meaning")
    return f"{e['hanzi']} ({e.get('pinyin') or ''}) — {meaning}".strip()


REVIEW_CUE = re.compile(r"повтор|review|practi[cs]e|work on|стоит", re.I)


def review_from_feedback(con, feedback: str | None) -> list[str]:
    """Learner's expressions that ChatGPT's feedback names as worth reviewing (used when the "what to review"
    field was left empty). Only Chinese after the first review cue counts, so praised phrases are skipped."""
    if not feedback:
        return []
    m = REVIEW_CUE.search(feedback)
    text = feedback[m.start():] if m else feedback
    runs = [textutil.norm(r) for r in re.findall(r"[\u4e00-\u9fff][\u4e00-\u9fff，、]*", text)]
    runs = [r for r in runs if len(r) >= 2]
    if not runs:
        return []
    exprs = [(textutil.norm(e["hanzi"]), e["hanzi"]) for e in
             db.rows(con, "SELECT hanzi FROM expressions WHERE status IN ('introduced','learning','familiar')")]
    found: list[str] = []
    for r in runs:
        best = max(exprs, key=lambda x: SequenceMatcher(None, r, x[0]).ratio(), default=None)
        if best and SequenceMatcher(None, r, best[0]).ratio() >= 0.8:
            h = best[1].rstrip("。！？!?.，, ")
        else:
            h = r  # a phrase ChatGPT suggested that isn't in the modules — keep it as written
        if h not in found:
            found.append(h)
    return found[:5]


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


# Conversation stages by how many expressions the learner has met (all modules):
#   1 — guided drill in the native language, Chinese only from the list (a beginner can't follow free Chinese);
#   2 — simple Chinese on known material, each sentence translated until the learner copes without it;
#   3 — free conversation in Chinese with hints.
STAGE_LIMITS = (40, 100)


def stage(con) -> int:
    n = con.execute("SELECT COUNT(*) FROM expressions WHERE status IN ('introduced','learning','familiar')"
                    ).fetchone()[0]
    return 1 if n < STAGE_LIMITS[0] else 2 if n < STAGE_LIMITS[1] else 3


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
                             "WHERE mi.module_id=? AND e.status != 'new' ORDER BY mi.position", (m["id"],))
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
    revisit = (last_conv or {}).get("review_items") or \
        "、".join(review_from_feedback(con, (last_conv or {}).get("feedback")))

    native = config.get("learner", "native_language") or "English"
    is_ru = native.strip().lower() in ("russian", "русский")
    native_ru = "русский" if is_ru else native
    speak_native_ru = "по-русски" if is_ru else f"на языке {native}"
    also = "" if native.strip().lower() in ("english", "английский") else tr(", также понимаю английский",
                                                                         "; I also understand English")
    st = stage(con)
    known = confident + introduced
    fb_lang = tr("на русском", "in English")

    focus = syntax.focus(con)
    focus_line = focus and tr(
        f"- Сейчас я отрабатываю порядок слов: {focus}. За занятие 3–4 раза дай мне повод самому построить такую фразу из "
        "знакомых слов; если порядок неверный, скажи правильный вариант и попроси повторить.",
        f"- I'm working on word order: {focus}. Give me 3–4 chances in the session to build such a phrase myself from "
        "words I know; if the order is wrong, say the correct version and ask me to repeat it.")

    L = []
    if st == 1:
        # absolute beginner: a guided drill in the native language, Chinese only from the module's phrases
        L.append(tr("Ты мой репетитор по разговорному китайскому (путунхуа). Я абсолютный новичок: знаю только фразы "
                    "из списка ниже, свободную китайскую речь пока не понимаю. Поэтому нужен не свободный разговор, "
                    "а управляемая устная тренировка этих фраз.",
                    "You are my tutor for spoken Mandarin Chinese (Putonghua). I'm an absolute beginner: I only know "
                    "the phrases listed below and can't follow free Chinese speech yet. So I need a guided speaking "
                    "drill of these phrases, not a free conversation."))
        L.append(tr(f"Мой родной язык — {native_ru}{also}.", f"My native language is {native}{also}."))
        L.append("")
        L.append(tr(f"Тема: {topic}.", f"Topic: {topic}."))
        L.append("")
        L.append(tr("Мои фразы (иероглифы, пиньинь, перевод):", "My phrases (characters, pinyin, meaning):"))
        L += [f"- {_expr_line(e)}" for e in known]
        if earlier:
            L.append("")
            L.append(tr("Фразы из прошлых модулей (можно иногда повторить):",
                        "Phrases from earlier modules (repeat some now and then):"))
            L += [f"- {_expr_line(e)}" for e in earlier]
        L.append("")
        if revisit:
            L.append(tr(f"В прошлый раз стоило повторить: {revisit}. Начни с этих фраз, потом остальные.",
                        f"Last time I should have practised: {revisit}. Start with these phrases, then the rest."))
            L.append("")
        L.append(tr("Как проводить занятие:", "How to run the session:"))
        L.append(tr(f"- Говори со мной {speak_native_ru}. По-китайски произноси ТОЛЬКО фразы из списка (максимум — "
                    "заменить в них одно слово другим словом из списка). Никаких других китайских фраз.",
                    f"- Talk to me in {native}. Say in Chinese ONLY the phrases from the list (at most swap one word "
                    "for another word from the list). No other Chinese."))
        L.append(tr("- Иди по фразам по очереди. Для каждой: 1) медленно произнеси её по-китайски два раза; "
                    "2) скажи, что она значит; 3) попроси меня повторить; 4) когда я повторил, задай вопрос на моём "
                    "языке, на который я отвечу этой фразой о себе (например: «Скажи, что ты только что встал»).",
                    "- Go through the phrases one by one. For each: 1) say it slowly in Chinese, twice; 2) tell me "
                    "what it means; 3) ask me to repeat it; 4) once I have, ask me something in my language that I "
                    "answer with this phrase about myself (e.g. \"Tell me you've just got up\")."))
        L.append(tr("- После каждых 3–4 фраз — мини-сценка: ты описываешь ситуацию на моём языке, я отвечаю "
                    "подходящей фразой по-китайски. Если я завис — подскажи первое слово, потом всю фразу.",
                    "- After every 3–4 phrases, a mini role-play: you describe a situation in my language, I answer "
                    "with the right Chinese phrase. If I'm stuck, give me the first word, then the whole phrase."))
        if focus_line:
            L.append(focus_line)
        L.append(tr("- Произношение: если фраза звучит явно неправильно, произнеси её медленно ещё раз и попроси "
                    "повторить один раз. Не разбирай каждый тон подробно и не читай лекций по грамматике.",
                    "- Pronunciation: if a phrase sounds clearly wrong, say it slowly again and ask me to repeat once. "
                    "Don't analyse every tone and don't lecture on grammar."))
        L.append(tr(f"- Около {minutes} минут, в спокойном темпе. В конце — короткая обратная связь {fb_lang}: какие "
                    "фразы получились уверенно и 2–3 фразы, которые стоит повторить (иероглифы + пиньинь + перевод).",
                    f"- About {minutes} minutes, at a relaxed pace. At the end, short feedback {fb_lang}: which "
                    "phrases I said confidently and 2–3 to review (characters + pinyin + meaning)."))
        L.append("")
        L.append(tr("Начни: коротко поздоровайся на моём языке и переходи к первой фразе.",
                    "Start: greet me briefly in my language and go to the first phrase."))
    else:
        L.append(tr("Ты мой собеседник для практики разговорного Mandarin Chinese (путунхуа).",
                    "You are my conversation partner for practising spoken Mandarin Chinese (Putonghua)."))
        L.append("")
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
            L.append(tr("Выражения, с которыми я только познакомился (используй их, но будь готов переформулировать "
                        "или подсказать):",
                        "Expressions I have only just met (use them, but be ready to rephrase or give a hint):"))
            L += [f"- {_expr_line(e)}" for e in introduced]
            L.append("")
        if vocab_words:
            L.append(tr("Полезная лексика по теме: ", "Useful vocabulary for the topic: ")
                     + "、".join(vocab_words[:15]) + ".")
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
        L.append(tr("Правила:", "Rules:"))
        if st == 2:
            # early stage: Chinese limited to known material, with an immediate translation as a safety net
            L.append(tr("- Говори по-китайски очень медленно, короткими предложениями, ТОЛЬКО на материале выше. "
                        f"После каждой своей китайской фразы сразу дай перевод {speak_native_ru}. Когда я несколько "
                        "раз подряд понял без перевода, переводи только по моей просьбе («翻译» или «переведи»).",
                        "- Speak Chinese very slowly, in short sentences, using ONLY the material above. After each "
                        f"Chinese sentence give its translation in {native} right away. Once I've understood several "
                        "times in a row without it, translate only when I ask (\"翻译\" or \"translate\")."))
            L.append(tr("- Задавай по одному простому вопросу о моей жизни и предлагай два варианта ответа из списка "
                        "выражений — я выберу и скажу вслух.",
                        "- Ask one simple question about my life at a time and offer two possible answers from the "
                        "expressions above — I'll pick one and say it out loud."))
        else:
            L.append(tr("- Говори медленно, короткими предложениями (до 10–12 иероглифов). Используй преимущественно "
                        "приведённую лексику и знакомые конструкции; новые слова — не больше одного-двух за сессию, с "
                        "пояснением.",
                        "- Speak slowly, in short sentences (up to 10–12 characters). Mostly use the vocabulary and "
                        "constructions above; at most one or two new words per session, with an explanation."))
            L.append(tr("- Задавай по одному вопросу за раз и жди моего устного ответа. Начни с очень простых "
                        "вопросов, постепенно усложняй.",
                        "- Ask one question at a time and wait for my spoken answer. Start with very simple questions "
                        "and make them gradually harder."))
            L.append(tr("- Если я не понимаю вопрос, сначала переформулируй его более простым китайским. Если всё ещё "
                        f"не понятно — дай короткую подсказку {speak_native_ru}.",
                        "- If I don't understand a question, first rephrase it in simpler Chinese. If it's still "
                        f"unclear, give a short hint in {native}."))
            L.append(tr("- Помогай мне самому формулировать ответы: предложи начало фразы или два варианта ответа. Не "
                        "превращай разговор в лекцию по грамматике.",
                        "- Help me build my own answers: offer the start of a sentence or two possible answers. Don't "
                        "turn the conversation into a grammar lecture."))
        if focus_line:
            L.append(focus_line)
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
        L.append(tr("Начни разговор с первого вопроса на китайском.",
                    "Start the conversation with the first question in Chinese."))
    prompt = "\n".join(L)
    return {"prompt": prompt, "topic": topic, "goal": goal, "module_ids": chosen_ids,
            "module_titles": [study.title(m) for m in chosen], "n_confident": len(confident), "stage": st,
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
