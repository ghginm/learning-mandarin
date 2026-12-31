"""Step "Build the sentence" of repeat passes: short practice of one word-order construction.

Listening alone doesn't teach word order: the meaning is guessed from familiar words. So from the second pass on the
learner spends ~5 minutes producing one construction: notice it in 2 met phrases → put the words of 4 met phrases in
order (the answer is the original clip) → say 3 new combinations of known words (text answer only: there is no native
recording, and synthetic Chinese is not used).

A trial with 的 and places (`TOPICS`). One topic per pass, chosen from the log `order_checks` (don't edit by hand):
never practised first, then the one due soonest (mistakes bring it back earlier). Everything is derived from the log of
*other* attempts and the attempt id, so a page reload keeps the same tasks.
"""
from __future__ import annotations

import json
import random
import re
from datetime import datetime, timedelta

from . import config, db, schemes, textutil
from .i18n import pick, tr

N_NOTICE, N_BUILD, N_SAY = 2, 4, 3
MAX_TILES = 9
AGAIN_DAYS, LATER_DAYS = 2, 7   # a topic comes back sooner if at least a third of the answers were wrong

_P = r"(?<![这那哪早晚])(?:上|下|里|外|旁)(?:面|边)?"
_PLACE_HAS = re.compile(rf"^(?P<m>在?[^，在把找]*?{_P})(?=(?:还|也)?有(?!没有))")

# topic → (tag the expression must have or None, pattern; group m is highlighted)
TOPICS: dict[str, tuple[str | None, re.Pattern]] = {
    "de": ("de_possession", re.compile(r"(?<!很多)(?<!没有用)(?P<m>的)(?![。？！了，]|$)")),
    "where": ("zai_location", re.compile(rf"(?<!现)(?P<m>在(?:哪里|[^在了，。？]*?{_P}))(?!还?有|的)")),
    "have": (None, _PLACE_HAS),
    "which": (None, re.compile(rf"(?P<m>[^，是在有把到]*?{_P}的)(?![。？！，]|时候|$)")),
}

# topic → new combinations: words, pinyin, ru, en. Shown only when every word has been met.
SAY: dict[str, list[tuple[str, str, str, str]]] = {
    "de": [
        ("房间 的 窗户", "fángjiān de chuānghu", "окно комнаты", "the window of the room"),
        ("小猫 的 椅子", "xiǎomāo de yǐzi", "стул котёнка", "the kitten's chair"),
        ("我 的 房间 的 门", "wǒ de fángjiān de mén", "дверь моей комнаты", "the door of my room"),
        ("吃饭 的 地方", "chīfàn de dìfang", "место, где едят", "a place where people eat"),
        ("睡觉 的 房间", "shuìjiào de fángjiān", "комната, где спят", "a room where people sleep"),
        ("很 小 的 杯子", "hěn xiǎo de bēizi", "очень маленькая чашка", "a very small cup"),
        ("这 是 我 的 眼镜", "Zhè shì wǒ de yǎnjìng", "Это мои очки.", "These are my glasses."),
        ("这 是 你 的 牙刷", "Zhè shì nǐ de yáshuā", "Это твоя зубная щётка.", "This is your toothbrush."),
        ("这 是 厨房 的 灯", "Zhè shì chúfáng de dēng", "Это кухонная лампа (лампа кухни).", "This is the kitchen's lamp."),
    ],
    "where": [
        ("椅子 在 桌子 旁边", "Yǐzi zài zhuōzi pángbiān", "Стул рядом со столом.", "The chair is next to the table."),
        ("小猫 在 椅子 上", "Xiǎomāo zài yǐzi shang", "Котёнок на стуле.", "The kitten is on the chair."),
        ("牛奶 在 冰箱 里", "Niúnǎi zài bīngxiāng li", "Молоко в холодильнике.", "The milk is in the fridge."),
        ("小猫 在 桌子 下面", "Xiǎomāo zài zhuōzi xiàmian", "Котёнок под столом.", "The kitten is under the table."),
        ("我 的 眼镜 在 沙发 上", "Wǒ de yǎnjìng zài shāfā shang", "Мои очки на диване.", "My glasses are on the sofa."),
        ("我 的 手机 在 杯子 旁边", "Wǒ de shǒujī zài bēizi pángbiān", "Мой телефон рядом с чашкой.",
         "My phone is next to the cup."),
        ("我 的 杯子 在 冰箱 里", "Wǒ de bēizi zài bīngxiāng li", "Моя чашка в холодильнике.", "My cup is in the fridge."),
        ("小猫 在 我 的 床 上", "Xiǎomāo zài wǒ de chuáng shang", "Котёнок на моей кровати.", "The kitten is on my bed."),
    ],
    "have": [
        ("桌子 上 有 手机", "Zhuōzi shang yǒu shǒujī", "На столе есть телефон.", "There is a phone on the table."),
        ("冰箱 里 有 牛奶", "Bīngxiāng li yǒu niúnǎi", "В холодильнике есть молоко.", "There is milk in the fridge."),
        ("沙发 旁边 有 桌子", "Shāfā pángbiān yǒu zhuōzi", "Рядом с диваном есть стол.",
         "There is a table next to the sofa."),
        ("椅子 上 有 一只 小猫", "Yǐzi shang yǒu yì zhī xiǎomāo", "На стуле есть котёнок.",
         "There is a kitten on the chair."),
        ("桌子 下面 有 一只 小猫", "Zhuōzi xiàmian yǒu yì zhī xiǎomāo", "Под столом есть котёнок.",
         "There is a kitten under the table."),
        ("房间 里 有 沙发", "Fángjiān li yǒu shāfā", "В комнате есть диван.", "There is a sofa in the room."),
        ("锅 里 有 鸡蛋", "Guō li yǒu jīdàn", "В сковороде есть яйца.", "There are eggs in the pan."),
        ("冰箱 旁边 有 什么", "Bīngxiāng pángbiān yǒu shénme", "Что есть рядом с холодильником?",
         "What is there next to the fridge?"),
    ],
    "which": [
        ("桌子 上 的 手机", "zhuōzi shang de shǒujī", "телефон, который на столе", "the phone that is on the table"),
        ("椅子 上 的 小猫", "yǐzi shang de xiǎomāo", "котёнок, который на стуле", "the kitten that is on the chair"),
        ("冰箱 里 的 牛奶", "bīngxiāng li de niúnǎi", "молоко, которое в холодильнике", "the milk that is in the fridge"),
        ("桌子 旁边 的 椅子", "zhuōzi pángbiān de yǐzi", "стул, который рядом со столом",
         "the chair that is next to the table"),
        ("书房 里 的 灯", "shūfáng li de dēng", "лампа, которая в кабинете", "the lamp that is in the study"),
        ("桌子 上 的 眼镜 是 我 的", "Zhuōzi shang de yǎnjìng shì wǒ de", "Очки на столе — мои.",
         "The glasses on the table are mine."),
        ("沙发 上 的 手机 是 我 的", "Shāfā shang de shǒujī shì wǒ de", "Телефон на диване — мой.",
         "The phone on the sofa is mine."),
    ],
}


def info(topic: str) -> dict:
    """Name, one-line rule and pattern of a topic; [place / what describes] and {the thing} are coloured."""
    return {
        "de": {"name": tr("的: чей и какой", "的: whose and which"),
               "rule": tr("Уточнение стоит перед главным словом: дверь холодильника = «холодильника дверь».",
                          "What describes comes before the main word: the door of the fridge = “fridge's door”."),
               "formula": tr("[冰箱的]{门} — [уточнение + 的] + {главное слово}",
                             "[冰箱的]{门} — [description + 的] + {main word}")},
        "where": {"name": tr("Где предмет: … 在 …", "Where the thing is: … 在 …"),
                  "rule": tr("Сначала предмет, потом место. Само место — «стол + верх», а не «на столе».",
                             "First the thing, then the place. The place itself is “table + top”, not “on the table”."),
                  "formula": tr("{手机}在[桌子上] — {предмет} + 在 + [место]",
                                "{手机}在[桌子上] — {thing} + 在 + [place]")},
        "have": {"name": tr("Что есть в этом месте: … 有 …", "What there is in a place: … 有 …"),
                 "rule": tr("Сначала место, потом 有, потом предмет. 在 в начале можно не говорить.",
                            "First the place, then 有, then the thing. 在 at the start can be left out."),
                 "formula": tr("[桌子上]有{手机} — [место] + 有 + {предмет}",
                               "[桌子上]有{手机} — [place] + 有 + {thing}")},
        "which": {"name": tr("Предмет, который там: 桌子上的…", "The thing that is there: 桌子上的…"),
                  "rule": tr("Место — тоже уточнение, поэтому стоит перед предметом, а между ними 的.",
                             "A place describes the thing too, so it comes before the thing, with 的 in between."),
                  "formula": tr("[桌子上的]{手机} — [место + 的] + {предмет}",
                                "[桌子上的]{手机} — [place + 的] + {thing}")},
    }[topic]


# ------------------------------------------------------------- phrases ---

_SPLIT = {"床上": ["床", "上"], "还有": ["还", "有"], "有水": ["有", "水"], "这是": ["这", "是"], "喝水": ["喝", "水"],
          "在家": ["在", "家"], "有脏": ["有", "脏"], "锅里": ["锅", "里"], "车上": ["车", "上"], "手里": ["手", "里"]}
_TIME = {"现在", "平时", "有时候", "早上", "晚上", "今天", "刚才"}


def tiles(hanzi: str) -> list[str]:
    """Words of the phrase as movable tiles (jieba glues verb + 在, 我 + 会 and the like: taken apart)."""
    out: list[str] = []
    for w in textutil.cut(hanzi):
        if w in _SPLIT:
            out += _SPLIT[w]
        elif len(w) == 2 and (w[1] == "在" and w not in ("现在", "正在") or w[0] == "我" and w[1] in "会要用想"):
            out += list(w)
        else:
            out.append(w)
    return out


def answers(words: list[str]) -> list[str]:
    """Accepted orders: the original; a time word may stand before or after a one-word subject; "A 是 B" may be
    turned round (这个房间是我的书房 / 我的书房是这个房间)."""
    out = ["".join(words)]
    if len(words) > 2 and (words[0] in _TIME or words[1] in _TIME) and words[2] != "的":
        out.append("".join([words[1], words[0], *words[2:]]))
    if words.count("是") == 1 and words[-1] != "的":
        i = words.index("是")
        if len("".join(words[:i])) >= 2:
            out.append("".join(words[i + 1:] + ["是"] + words[:i]))
    return out


def _met(con) -> list[dict]:
    return db.rows(con, "SELECT e.id, e.hanzi, e.pinyin, e.meaning_ru, e.meaning_en, e.grammar, "
                        "GROUP_CONCAT(mi.module_id) mods, MIN(c.audio_path) audio_path FROM expressions e "
                        "JOIN module_items mi ON mi.expression_id=e.id JOIN clips c ON c.id=mi.clip_id "
                        "WHERE e.status != 'new' AND c.audio_path IS NOT NULL GROUP BY e.id ORDER BY e.id")


def _examples(met: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {t: [] for t in TOPICS}
    for e in met:
        tags = set(json.loads(e["grammar"] or "[]"))
        for t, (tag, rx) in TOPICS.items():
            if (tag is None or tag in tags) and rx.search(e["hanzi"]):
                out[t].append(e)
    return {t: v for t, v in out.items() if len(v) >= N_NOTICE}


def available(con) -> bool:
    """Has the learner met enough phrases for at least one topic?"""
    return bool(_examples(_met(con)))


# ------------------------------------------------------- choice of tasks ---

def _choose_topic(con, attempt: dict, ex: dict[str, list[dict]]) -> str:
    cur = db.row(con, "SELECT topic FROM order_checks WHERE attempt_id=? LIMIT 1", (attempt["id"],))
    if cur and cur["topic"] in ex:
        return cur["topic"]
    hist: dict[str, list[dict]] = {}
    for r in db.rows(con, "SELECT * FROM order_checks WHERE attempt_id != ? ORDER BY checked_at", (attempt["id"],)):
        hist.setdefault(r["topic"], []).append(r)
    mod = str(attempt["module_id"])

    def key(t: str):
        here = any(mod in e["mods"].split(",") for e in ex[t])
        if t not in hist:
            return (0, not here, list(TOPICS).index(t))
        last = [r for r in hist[t] if r["attempt_id"] == hist[t][-1]["attempt_id"]]
        weak = sum(1 for r in last if not r["ok"]) * 3 >= len(last)
        due = datetime.fromisoformat(last[-1]["checked_at"]) + timedelta(days=AGAIN_DAYS if weak else LATER_DAYS)
        return (1, due.timestamp(), 0)
    return min(ex, key=key)


def practice(con, attempt: dict) -> dict | None:
    """Everything the step shows for this attempt."""
    met = _met(con)
    ex = _examples(met)
    if not ex:
        return None
    topic = _choose_topic(con, attempt, ex)
    rng = random.Random(f"{attempt['id']}:build")
    last: dict[tuple, dict] = {}
    here: dict[tuple, int] = {}
    for r in db.rows(con, "SELECT * FROM order_checks WHERE topic=? ORDER BY id", (topic,)):
        if r["attempt_id"] == attempt["id"]:
            here[(r["kind"], r["item"])] = r["ok"]
        else:
            last[(r["kind"], r["item"])] = r
    mod = str(attempt["module_id"])

    def fresh_first(kind: str, item: str):
        """Mistakes first, then never asked, then the longest ago."""
        r = last.get((kind, item))
        return (1, "") if r is None else (0, r["checked_at"]) if not r["ok"] else (2, r["checked_at"])

    pool = ex[topic][:]
    rng.shuffle(pool)
    usable = [e for e in pool if "，" not in e["hanzi"].rstrip("，") and 3 <= len(tiles(e["hanzi"])) <= MAX_TILES]
    usable.sort(key=lambda e: (fresh_first("build", str(e["id"]))[0], mod not in e["mods"].split(","),
                               fresh_first("build", str(e["id"]))[1]))
    build = usable[:N_BUILD]
    rest = [e for e in pool if e not in build] or pool
    rest.sort(key=lambda e: (mod not in e["mods"].split(","), len(e["hanzi"])))
    notice = (rest + [e for e in pool if e not in rest])[:N_NOTICE]
    rx = TOPICS[topic][1]
    for e in {e["id"]: e for e in build + notice}.values():
        e["audio_url"] = config.media_url(e["audio_path"].split("/", 1)[1])
        m = rx.search(e["hanzi"])
        e["marked"] = e["hanzi"][:m.start("m")] + "[" + m.group("m") + "]" + e["hanzi"][m.end("m"):]
        e["meaning"] = pick(e, "meaning")

    tasks = []
    for e in build:
        words = tiles(e["hanzi"])
        ok = answers(words)
        mixed = words[:]
        for _ in range(20):
            rng.shuffle(mixed)
            if "".join(mixed) not in ok:
                break
        tasks.append({**e, "tiles": mixed, "answers": ok, "done": here.get(("build", str(e["id"])))})

    known = " ".join(e["hanzi"] for e in met) + " " + " ".join(
        r["hanzi"] for r in con.execute("SELECT hanzi FROM words WHERE first_seen_at IS NOT NULL"))
    say = [s for s in SAY[topic] if all(w in known for w in s[0].split())]
    rng.shuffle(say)
    say.sort(key=lambda s: fresh_first("say", s[0].replace(" ", "")))
    say_tasks = [{"item": s[0].replace(" ", ""), "pinyin": s[1], "meaning": tr(s[2], s[3]),
                  "done": here.get(("say", s[0].replace(" ", "")))} for s in say[:N_SAY]]
    return {"topic": topic, **info(topic), "scheme": "/grammar#sch-where" if topic in ("where", "have") else None,
            "notice": notice, "build": tasks, "say": say_tasks}


def check(con, attempt_id: int, topic: str, kind: str, item: str, ok: bool) -> bool:
    """Log an answer. Word order: only the first try counts; a self-rated spoken answer may be corrected."""
    if topic not in TOPICS or kind not in ("build", "say") or not item or len(item) > 40 or not con.execute(
            "SELECT 1 FROM attempts WHERE id=?", (attempt_id,)).fetchone():
        return False
    con.execute("INSERT INTO order_checks(attempt_id,topic,kind,item,ok,checked_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(attempt_id,kind,item) DO " +
                ("NOTHING" if kind == "build" else "UPDATE SET ok=excluded.ok, checked_at=excluded.checked_at"),
                (attempt_id, topic, kind, item, int(ok), db.now()))
    con.commit()
    return True


def focus(con) -> str | None:
    """Pattern practised in the last week, for the conversation prompt."""
    r = db.row(con, "SELECT topic, checked_at FROM order_checks ORDER BY checked_at DESC LIMIT 1")
    if not r or r["topic"] not in TOPICS or \
            datetime.now().astimezone() - datetime.fromisoformat(r["checked_at"]) > timedelta(days=7):
        return None
    return re.sub(r"[\[\]{}]", "", info(r["topic"])["formula"])
