"""Grammar map: a fixed catalogue of A1–A2 (+ a few B1) constructions; every expression is tagged with the ones it uses.

Not a grammar course. While the learner is a beginner the map only collects evidence: how many examples of each
construction they have already met in real speech, and which ones they haven't met yet. Later, grammar is studied
on these familiar examples instead of textbook sentences.

Tags live in expressions.grammar (JSON list of catalogue ids), filled by `claude -p` (`cn grammar`, and after each
`cn prepare`), together with expressions.grammar_marks: the parts of the sentence that form each construction, so the
page can highlight them. The catalogue follows the structure of the Chinese Grammar Wiki (AllSet Learning).

The page groups constructions into thematic BLOCKS. Each construction has a short explanation in `grammar_notes.json`
(what it means, a model example with the construction in [brackets], a pitfall/contrast), written by Claude once
(`cn grammar --notes` fills missing entries after a construction is added to CATALOGUE). Optional `compares`:
sections contrasting sentences (e.g. 我关上窗户 vs 我把窗户关上; a title, an intro, sentences, a note, a table of
pairs), added by hand from the learner's material. The learner's own notes per
construction live in the DB (`grammar_user_notes`), edited on the page.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from urllib.parse import quote

from markupsafe import Markup

from . import db
from .i18n import tr

WIKI_SEARCH = "https://resources.allsetlearning.com/chinese/grammar/index.php?search="

# id, level, pattern (shown as is), ru, en, wiki search term
CATALOGUE: list[tuple[str, str, str, str, str, str]] = [
    # --- A1 ---
    ("time_before_verb", "A1", "我 + 今天 + V / 今天 + 我 + V", "Время перед глаголом", "Time words before the verb", "Time words"),
    ("place_zai", "A1", "在 + место + V", "Место действия: 在 + место перед глаголом", "Place: 在 + place before the verb", "在"),
    ("zai_location", "A1", "…在 + место(上/里)", "Где находится: 在 + место (上/里…)", "Location: 在 + place (上/里…)", "Expressing location"),
    ("shi", "A1", "A 是 B", "Связка 是", "是 linking nouns", "是"),
    ("hen_adj", "A1", "很 + прил.", "Прилагательное как сказуемое (很 + прил.)", "Adjective predicate (很 + adj.)", "很"),
    ("you", "A1", "有 / 没有", "有: иметь, есть", "有: have, there is", "有"),
    ("bu", "A1", "不 + V/прил.", "Отрицание 不", "Negation with 不", "不"),
    ("mei", "A1", "没(有) + V", "Отрицание 没(有)", "Negation with 没(有)", "没"),
    ("ma", "A1", "…吗？", "Вопрос с 吗", "Yes/no questions with 吗", "吗"),
    ("ne", "A1", "…呢？", "Встречный вопрос с 呢 (你呢？)", "Follow-up questions with 呢", "呢"),
    ("question_words", "A1", "什么 / 哪儿 / 谁 / 几 / 怎么…", "Вопросительные слова (стоят на месте ответа)", "Question words (stay where the answer goes)", "Question words"),
    ("de_possession", "A1", "A 的 B", "Принадлежность и определение с 的", "Possession and modifiers with 的", "的"),
    ("measure_words", "A1", "число + 个/杯/本… + сущ.", "Счётные слова", "Measure words", "Measure words"),
    ("this_that", "A1", "这/那 (+ сч. слово)", "Указательные 这 / 那", "Demonstratives 这 / 那", "这"),
    ("numbers_time", "A1", "点 / 号 / 月 / 星期", "Числа, даты, время", "Numbers, dates, clock time", "Telling time"),
    ("xiang", "A1", "想 + V", "想: хотеть, собираться", "想: want to, would like to", "想"),
    ("yao", "A1", "要 + V / сущ.", "要: хотеть, нужно, собираться", "要: want, need, going to", "要"),
    ("hui", "A1", "会 + V", "会: уметь; обычно/будет", "会: can (learned skill); will / tends to", "会"),
    ("neng_keyi", "A1", "能 / 可以 + V", "能 / 可以: мочь, можно", "能 / 可以: can, may", "可以"),
    ("xihuan", "A1", "喜欢 + V/сущ.", "喜欢: нравится, любить делать", "喜欢: like (doing)", "喜欢"),
    ("le_completion", "A1", "V + 了", "了 после глагола: действие завершено", "了 after the verb: completed action", "了"),
    ("le_change", "A1", "…了 (в конце)", "了 в конце: изменение ситуации (饿了)", "Sentence-final 了: change of state", "Change of state"),
    ("tai_le", "A1", "太 + прил. + 了", "太…了: слишком / очень", "太…了: too / so", "太"),
    ("yidian", "A1", "有一点 + прил. / прил. + 一点", "有一点 и 一点: немного", "有一点 vs 一点: a little", "一点"),
    ("ye_dou", "A1", "也 / 都 + V", "也 и 都 перед глаголом", "也 and 都 before the verb", "也"),
    ("he_gen", "A1", "A 和 B / 跟 + кто + V", "和 / 跟: и, с кем-то", "和 / 跟: and, with", "和"),
    ("qu_lai_purpose", "A1", "去/来 + (место) + V", "去 / 来 + действие (цель)", "去 / 来 + verb (purpose)", "去"),
    ("ba_suggestion", "A1", "…吧", "吧: предложение, «давай»", "吧: suggestions", "吧"),
    ("progressive", "A1", "(正)在 + V", "(正)在: действие сейчас в процессе", "(正)在: action in progress", "正在"),
    ("verb_reduplication", "A1", "V V / V 一下", "Удвоение глагола и V + 一下: чуть-чуть, попробовать", "Verb reduplication and V + 一下", "Verb reduplication"),
    # --- A2 ---
    ("ba", "A2", "把 + предмет + V + …", "Конструкция 把", "The 把 construction", "把"),
    ("result_complement", "A2", "V + 完/好/开/干净…", "Дополнение результата (喝完, 打开)", "Result complements (喝完, 打开)", "Result complement"),
    ("direction_complement", "A2", "V + 来/去/上/下/出来…", "Дополнение направления", "Direction complements", "Direction complement"),
    ("guo", "A2", "V + 过", "过: опыт (когда-либо делал)", "过: past experience", "过"),
    ("bi", "A2", "A 比 B + прил.", "Сравнение с 比", "Comparisons with 比", "比"),
    ("shi_de", "A2", "是…的", "是…的: когда/где/как это было", "是…的: emphasising when/where/how", "是……的"),
    ("yong_tool", "A2", "用 + предмет + V", "用 + предмет: чем делать", "用 + tool + verb", "用"),
    ("gei", "A2", "给 + кто + V", "给: для кого-то, кому-то", "给: for / to someone", "给"),
    ("cong_dao", "A2", "从…到…", "从…到…: от … до …", "从…到…: from … to …", "从"),
    ("de_shihou", "A2", "…的时候 / …以后 / …以前", "Когда / после / до: …的时候, 以后, 以前", "When / after / before: …的时候, 以后, 以前", "的时候"),
    ("sequence", "A2", "先…然后/再…", "Последовательность: 先…然后 / 再", "Sequence: 先…然后 / 再", "先"),
    ("zai_again", "A2", "再 + V", "再: ещё раз, потом", "再: again, then", "再"),
    ("hai", "A2", "还 + V/прил.", "还: ещё, всё ещё, также", "还: still, also", "还"),
    ("jiu_cai", "A2", "就 / 才", "就 и 才: уже/сразу и только/лишь", "就 and 才: as early as / only then", "就"),
    ("degree_de", "A2", "V + 得 + оценка", "Дополнение степени с 得 (说得很好)", "Degree complements with 得", "得"),
    ("duration", "A2", "V + (了) + время", "Длительность действия", "Duration of an action", "Duration"),
    ("kuai_le", "A2", "快/要 + V + 了", "快…了 / 要…了: скоро, вот-вот", "快…了 / 要…了: about to", "快"),
    ("bie", "A2", "别 / 不要 + V", "Запрет: 别 / 不要", "Don't: 别 / 不要", "别"),
    ("zhe", "A2", "V + 着", "着: состояние, длительность", "着: continuous state", "着"),
    ("yinwei_suoyi", "A2", "因为…所以…", "Причина: 因为…所以…", "Cause: 因为…所以…", "因为"),
    ("haishi_huozhe", "A2", "A 还是 B？ / A 或者 B", "Или: 还是 (вопрос) и 或者", "Or: 还是 (questions) vs 或者", "还是"),
    ("zenme_how", "A2", "怎么 + V", "怎么 + глагол: как сделать", "怎么 + verb: how to", "怎么"),
    ("yibian", "A2", "一边…一边…", "Одновременно: 一边…一边…", "Two actions at once: 一边…一边…", "一边"),
    ("yijing_le", "A2", "已经 + V/прил. + 了", "已经…了: уже", "已经…了: already", "已经"),
    ("yuelaiyue", "A2", "越来越 + прил.", "越来越: всё более", "越来越: more and more", "越来越"),
    # --- B1 (appear in real speech early) ---
    ("bei", "B1", "предмет + 被 + (кто) + V", "Пассив с 被", "Passive with 被", "被"),
]
IDS = {c[0] for c in CATALOGUE}
NOTES_FILE = Path(__file__).with_name("grammar_notes.json")

# thematic blocks: key, ru, en, intro ru, intro en, ids (every catalogue id in exactly one block)
BLOCKS: list[tuple[str, str, str, str, str, list[str]]] = [
    ("basics", "Основа предложения", "Sentence basics",
     "Порядок слов: кто — когда — где — что делает. Время и место стоят перед глаголом.",
     "Word order: who — when — where — does what. Time and place go before the verb.",
     ["time_before_verb", "place_zai", "shi", "hen_adj", "you", "de_possession"]),
    ("nouns", "Числа, счётные слова, указательные", "Numbers, measure words, demonstratives",
     "Между числом (или 这/那) и существительным почти всегда стоит счётное слово.",
     "Between a number (or 这/那) and a noun there is almost always a measure word.",
     ["measure_words", "this_that", "numbers_time"]),
    ("negation", "Отрицание", "Negation",
     "不 — «не делаю / не буду / не такой»; 没 — «не сделал / нет»; 别 — «не делай!».",
     "不 — habits, future, qualities; 没 — didn't / don't have; 别 — don't!",
     ["bu", "mei", "bie"]),
    ("questions", "Вопросы и частицы в конце фразы", "Questions and sentence-final particles",
     "Порядок слов в вопросе не меняется: вопросительное слово встаёт на место ответа или в конце добавляется частица (吗, 呢; 吧 — «давай»).",
     "Word order doesn't change in questions: the question word takes the answer's place, or a particle is added (吗, 呢; 吧 — let's).",
     ["ma", "ne", "question_words", "zenme_how", "haishi_huozhe", "ba_suggestion"]),
    ("modals", "Хотеть, мочь, уметь, нравиться", "Want, can, know how, like",
     "Модальный глагол стоит перед основным: 我想喝水.", "The modal verb goes before the main verb: 我想喝水.",
     ["xiang", "yao", "hui", "neng_keyi", "xihuan"]),
    ("aspect", "Когда и как идёт действие: 了 / 过 / 着 / 在", "How an action unfolds: 了 / 过 / 着 / 在",
     "Времён в китайском нет; завершённость, опыт, процесс и состояние показывают маленькие слова вокруг глагола.",
     "Chinese has no tenses; small words around the verb show completion, experience, progress and state.",
     ["le_completion", "le_change", "yijing_le", "kuai_le", "guo", "progressive", "zhe", "duration"]),
    ("place", "Где, куда, откуда", "Where, where to, where from",
     "Место и направление: 在 (где), 去/来 (куда), 从…到… (откуда — докуда).",
     "Place and direction: 在 (where), 去/来 (where to), 从…到… (from — to).",
     ["zai_location", "qu_lai_purpose", "cong_dao", "direction_complement"]),
    ("verb_plus", "Что добавляется к глаголу", "What attaches to the verb",
     "После глагола часто стоит уточнение: результат (喝完), оценка (说得很好) или «чуть-чуть» (看看).",
     "Verbs are often followed by a result (喝完), an assessment (说得很好) or a softener (看看).",
     ["result_complement", "degree_de", "verb_reduplication"]),
    ("degree", "Степень и сравнение", "Degree and comparison",
     "Насколько: 太…了, 有一点, 越来越; сравнение — A 比 B.", "How much: 太…了, 有一点, 越来越; comparison — A 比 B.",
     ["tai_le", "yidian", "bi", "yuelaiyue"]),
    ("adverbs", "Маленькие наречия: тоже, все, ещё, сразу", "Little adverbs: also, all, still, right away",
     "也, 都, 还, 再, 就, 才 всегда стоят перед глаголом, никогда не в начале фразы.",
     "也, 都, 还, 再, 就, 才 always go before the verb, never at the start of the sentence.",
     ["ye_dou", "he_gen", "zai_again", "hai", "jiu_cai"]),
    ("special", "Особые конструкции", "Special constructions",
     "Конструкции, где порядок слов меняется ради смысла: что сделали с предметом, кем, чем, для кого.",
     "Constructions that rearrange the sentence: what was done to an object, by whom, with what, for whom.",
     ["ba", "bei", "shi_de", "yong_tool", "gei"]),
    ("linking", "Связь частей фразы", "Linking clauses",
     "Как соединить два действия: когда, потом, потому что, одновременно.",
     "Joining two actions: when, then, because, at the same time.",
     ["de_shihou", "sequence", "yinwei_suoyi", "yibian"]),
]
_chk = sorted(i for b in BLOCKS for i in b[5])
assert _chk == sorted(IDS), (set(_chk) ^ IDS, len(_chk), len(IDS))

SCHEMA = {
    "type": "object",
    "properties": {"tags": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "integer"},
        "grammar": {"type": "array", "items": {"type": "object", "properties": {
            "g": {"type": "string", "enum": sorted(IDS)},
            "marks": {"type": "array", "items": {"type": "string"}}}, "required": ["g", "marks"]}},
    }, "required": ["id", "grammar"]}}},
    "required": ["tags"],
}

INSTRUCTIONS = """You tag Mandarin sentences with the grammar constructions they actually use, from a fixed catalogue.
Purpose: a beginner's "grammar map" — later each construction is explained on the learner's own example sentences,
so every tag must be a clear, typical example of that construction. When in doubt, leave the tag out.

Rules:
- Use only catalogue ids. 0–4 tags per sentence; most sentences have 1–3.
- Tag what the sentence demonstrates, not every word: e.g. "我刚刚起床。" → time_before_verb (刚刚 is a time word
  before the verb); "我喝完了水。" → result_complement, le_completion; "我把杯子放在桌子上。" → ba, zai_location.
- 了: le_completion = after a verb marking completion; le_change = sentence-final change of state (饿了, 现在…了).
  太…了 → tai_le (not le_change).
- 在: place_zai = 在 + place BEFORE the verb (我在厨房做饭); zai_location = location after a verb or as the main
  verb (放在桌子上, 我在家); progressive = 在/正在 + verb (action in progress).
- 会 → hui only when it is the modal; 一点 → yidian; question words → question_words.
- Don't tag plain SVO word order, single nouns or vocabulary.
- marks: the exact parts of the sentence (copied character for character, in order) that make up the construction,
  so they can be highlighted: ba in "我把杯子放在桌子上" → ["把"]; zai_location → ["在桌子上"];
  result_complement in "我喝完了水" → ["完"]; le_completion → ["了"]; time_before_verb in "我刚刚起床" → ["刚刚"];
  measure_words in "一杯水" → ["一杯"]; question_words → ["什么"]; tai_le → ["太", "了"]. Short: the grammar
  words, not the whole sentence.

Catalogue (id — construction):
{catalogue}

Sentences (id: hanzi — meaning):
{sentences}
"""


# placeholders in CATALOGUE patterns are Russian; English equivalents for the EN interface
_PAT_EN = [("сч. слово", "MW"), ("(в конце)", "(sentence-final)"), ("место", "place"), ("прил.", "adj."),
           ("сущ.", "noun"), ("предмет", "object"), ("кто", "sb"), ("время", "time"), ("число", "number"),
           ("оценка", "comment")]


def pattern(p: str) -> str:
    from .i18n import is_en
    if is_en():
        for ru, en in _PAT_EN:
            p = p.replace(ru, en)
    return p


def label(gid: str) -> str:
    c = next((c for c in CATALOGUE if c[0] == gid), None)
    return tr(c[3], c[4]) if c else gid


def tag(con, force: bool = False, log=print, batch: int = 80) -> int:
    """Tag expressions that have no grammar tags yet (all with force). Returns the number tagged."""
    from . import enrich
    where = "" if force else "WHERE grammar IS NULL"
    rows = db.rows(con, f"SELECT id, hanzi, meaning_en FROM expressions {where} ORDER BY id")
    if not rows:
        return 0
    cat = "\n".join(f"{c[0]} — {c[2]} ({c[4]})" for c in CATALOGUE)
    n = 0
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        prompt = INSTRUCTIONS.format(catalogue=cat, sentences="\n".join(
            f"{r['id']}: {r['hanzi']} — {r['meaning_en'] or ''}" for r in part))
        res = enrich.call_claude(prompt, SCHEMA)
        got = {t["id"]: [x for x in t.get("grammar") or [] if isinstance(x, dict) and x.get("g") in IDS]
               for t in res.get("tags") or []}
        for r in part:
            if r["id"] in got:
                marks = {x["g"]: [m for m in x.get("marks") or [] if m and m in r["hanzi"]] for x in got[r["id"]]}
                con.execute("UPDATE expressions SET grammar=?, grammar_marks=? WHERE id=?",
                            (json.dumps(sorted(marks)), json.dumps(marks, ensure_ascii=False), r["id"]))
                n += 1
        con.commit()
        log(f"[grammar] tagged {min(i + batch, len(rows))}/{len(rows)}")
    return n


def notes() -> dict:
    try:
        return json.loads(NOTES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def highlight(text: str, marks: list[str] | None) -> Markup:
    """Sentence with the construction's parts wrapped in <mark>. Marks are matched left to right."""
    spans, pos = [], 0
    for m in marks or []:
        i = text.find(m, pos)
        if i < 0:
            i = text.find(m)
        if i >= 0 and all(i >= b or i + len(m) <= a for a, b in spans):
            spans.append((i, i + len(m)))
            pos = i + len(m)
    out, last = [], 0
    for a, b in sorted(spans):
        out.append(html.escape(text[last:a]) + '<mark class="gm-hl">' + html.escape(text[a:b]) + "</mark>")
        last = b
    out.append(html.escape(text[last:]))
    return Markup("".join(out))


def bracketed(text: str) -> Markup:
    """Model example "我[把]杯子放在桌子上" → highlighted HTML."""
    return Markup(re.sub(r"\[([^\]]+)\]", lambda m: f'<mark class="gm-hl">{m.group(1)}</mark>', html.escape(text)))


def pattern_html(p: str) -> Markup:
    """Pattern with its fixed Chinese words emphasised and the slots (place, verb…) plain."""
    return Markup(re.sub(r"([㐀-鿿](?:[㐀-鿿…]*[㐀-鿿])?)", r'<b class="gm-fixed">\1</b>', html.escape(p)))


def grammar_map(con) -> list[dict]:
    """Catalogue with the learner's examples: met (module started) and upcoming (prepared, not studied yet)."""
    rows = db.rows(con, """
        SELECT e.id, e.hanzi, e.pinyin, e.meaning_ru, e.meaning_en, e.status, e.grammar, e.grammar_marks,
               (SELECT c.audio_path FROM clips c WHERE c.expression_id = e.id ORDER BY c.id LIMIT 1) audio_path
        FROM expressions e WHERE e.grammar IS NOT NULL AND e.grammar != '[]'
          AND EXISTS (SELECT 1 FROM module_items mi WHERE mi.expression_id = e.id)""")
    by = {c[0]: {"met": [], "upcoming": []} for c in CATALOGUE}
    for r in rows:
        marks = json.loads(r["grammar_marks"] or "{}")
        for g in json.loads(r["grammar"]):
            if g in by:
                by[g]["upcoming" if r["status"] == "new" else "met"].append(
                    {**r, "hl": highlight(r["hanzi"], marks.get(g))})
    from .i18n import is_en, pick
    nt = notes()
    mine = {r["gid"]: r["note"] for r in db.rows(con, "SELECT gid, note FROM grammar_user_notes")}
    out = []
    for gid, level, pattern, ru, en, wiki in CATALOGUE:
        n = nt.get(gid) or {}
        out.append({"id": gid, "level": level, "pattern": pattern_html(globals()["pattern"](pattern)),
                    "name": tr(ru, en), "wiki": WIKI_SEARCH + quote(wiki), **by[gid],
                    "what": pick(n, "what"), "watch": pick(n, "watch"),
                    "example": bracketed(n["example"]) if n.get("example") else "",
                    "example_pinyin": n.get("example_pinyin", ""), "example_meaning": pick(n, "example_meaning"),
                    "compares": [_section(s, is_en()) for s in n.get("compares") or []],
                    "my_note": mine.get(gid, "")})
    return out


def _section(s: dict, en: bool) -> dict:
    """A comparison section {title, intro, items: [sentence…], note, table: {cols, rows: [[sentence, sentence]…]}}
    (each text as *_ru / *_en; a sentence is {zh with [marks], pinyin, ru, en}) → ready for the template."""
    lang = lambda d, k: (d.get(f"{k}_en") or d.get(f"{k}_ru", "")) if en else (d.get(f"{k}_ru") or d.get(f"{k}_en", ""))
    sent = lambda x: {"zh": bracketed(x["zh"]), "pinyin": x.get("pinyin", ""),
                      "meaning": (x.get("en") or x.get("ru", "")) if en else (x.get("ru") or x.get("en", ""))}
    t = s.get("table")
    return {"title": lang(s, "title"), "intro": lang(s, "intro"), "note": lang(s, "note"),
            "sents": [sent(x) for x in s.get("items") or []],
            "table": {"cols": t.get("cols_en" if en else "cols_ru") or [], "rows": [[sent(x) for x in r] for r in t["rows"]]}
            if t else None}


def set_user_note(con, gid: str, note: str) -> None:
    note = (note or "").strip()
    if note:
        con.execute("INSERT INTO grammar_user_notes(gid, note, updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(gid) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at",
                    (gid, note, db.now()))
    else:
        con.execute("DELETE FROM grammar_user_notes WHERE gid=?", (gid,))
    con.commit()


def blocks(gm: list[dict]) -> list[dict]:
    by = {g["id"]: g for g in gm}
    return [{"key": k, "title": tr(ru, en), "intro": tr(iru, ien), "cons": [by[i] for i in ids],
             "n_met": sum(1 for i in ids if by[i]["met"])} for k, ru, en, iru, ien, ids in BLOCKS]


NOTES_SCHEMA = {"type": "object", "properties": {"notes": {"type": "array", "items": {"type": "object", "properties": {
    "id": {"type": "string"}, "what_ru": {"type": "string"}, "what_en": {"type": "string"},
    "example": {"type": "string"}, "example_pinyin": {"type": "string"},
    "example_meaning_ru": {"type": "string"}, "example_meaning_en": {"type": "string"},
    "watch_ru": {"type": "string"}, "watch_en": {"type": "string"}},
    "required": ["id", "what_ru", "what_en", "example", "example_pinyin", "example_meaning_ru", "example_meaning_en",
                 "watch_ru", "watch_en"]}}}, "required": ["notes"]}

NOTES_PROMPT = """Write short explanations of Mandarin grammar constructions for a beginner who learns SPOKEN Mandarin
from videos (native language Russian; the interface is also in English). They see the construction's pattern and
their own example sentences on the same card, so the text only has to make the pattern click.

For each construction (by id):
- what_ru / what_en: 2–3 short sentences — what it means and when people use it in everyday speech. Plain words,
  no linguistic jargon (avoid "aspect", "complement" unless explained in passing). Chinese words may be quoted.
- example: ONE simple, natural everyday sentence (HSK 1–2 vocabulary) with the construction's own words in
  [square brackets], e.g. "我[把]杯子放在桌子上。", "你吃饭了[吗]？", "我[在]厨房做饭。". Brackets only around the
  grammar words, not the whole sentence.
- example_pinyin: pinyin with tone marks, words separated by spaces, no brackets.
- example_meaning_ru / example_meaning_en: natural translation.
- watch_ru / watch_en: one sentence — the typical beginner mistake or the contrast to remember (e.g. 不 vs 没,
  where the word goes). Empty string if nothing useful.

Constructions (id — pattern — name):
{items}
"""


def write_notes(force: bool = False, log=print, batch: int = 14) -> int:
    """Fill grammar_notes.json for catalogue entries without an explanation (all with force)."""
    from . import enrich
    nt = {} if force else notes()
    todo = [c for c in CATALOGUE if c[0] not in nt]
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        res = enrich.call_claude(NOTES_PROMPT.format(items="\n".join(f"{c[0]} — {c[2]} — {c[4]} / {c[3]}"
                                                                      for c in part)), NOTES_SCHEMA, timeout=900)
        for n in res.get("notes") or []:
            if n.get("id") in IDS:
                nt[n.pop("id")] = n
        NOTES_FILE.write_text(json.dumps({c[0]: nt[c[0]] for c in CATALOGUE if c[0] in nt}, ensure_ascii=False,
                                         indent=1) + "\n", encoding="utf-8")
        log(f"[grammar] notes {min(i + batch, len(todo))}/{len(todo)}")
    return len(todo)
