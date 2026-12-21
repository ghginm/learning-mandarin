"""Grammar map: a fixed catalogue of A1–A2 (+ a few B1) constructions; every expression is tagged with the ones it uses.

Not a grammar course. While the learner is a beginner the map only collects evidence: how many examples of each
construction they have already met in real speech, and which ones they haven't met yet. Later, grammar is studied
on these familiar examples instead of textbook sentences.

Tags live in expressions.grammar (JSON list of catalogue ids), filled by `claude -p` (`cn grammar`, and after each
`cn prepare`). The catalogue follows the structure of the Chinese Grammar Wiki (AllSet Learning).
"""
from __future__ import annotations

import json
from urllib.parse import quote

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

SCHEMA = {
    "type": "object",
    "properties": {"tags": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "integer"},
        "grammar": {"type": "array", "items": {"type": "string", "enum": sorted(IDS)}},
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
        got = {t["id"]: [g for g in t.get("grammar") or [] if g in IDS] for t in res.get("tags") or []}
        for r in part:
            if r["id"] in got:
                con.execute("UPDATE expressions SET grammar=? WHERE id=?",
                            (json.dumps(sorted(set(got[r["id"]]))), r["id"]))
                n += 1
        con.commit()
        log(f"[grammar] tagged {min(i + batch, len(rows))}/{len(rows)}")
    return n


def grammar_map(con) -> list[dict]:
    """Catalogue with the learner's examples: met (module started) and upcoming (prepared, not studied yet)."""
    rows = db.rows(con, """
        SELECT e.id, e.hanzi, e.pinyin, e.meaning_ru, e.meaning_en, e.status, e.grammar,
               (SELECT c.audio_path FROM clips c WHERE c.expression_id = e.id ORDER BY c.id LIMIT 1) audio_path
        FROM expressions e WHERE e.grammar IS NOT NULL AND e.grammar != '[]'
          AND EXISTS (SELECT 1 FROM module_items mi WHERE mi.expression_id = e.id)""")
    by = {c[0]: {"met": [], "upcoming": []} for c in CATALOGUE}
    for r in rows:
        for g in json.loads(r["grammar"]):
            if g in by:
                by[g]["upcoming" if r["status"] == "new" else "met"].append(r)
    out = []
    for gid, level, pattern, ru, en, wiki in CATALOGUE:
        out.append({"id": gid, "level": level, "pattern": globals()["pattern"](pattern), "name": tr(ru, en),
                    "wiki": WIKI_SEARCH + quote(wiki), **by[gid]})
    return out
