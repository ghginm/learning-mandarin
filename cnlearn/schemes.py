"""Picture schemes on the grammar map: a few drawings that compare forms which are easy to confuse.

A scheme is added only if all of this holds (otherwise the page turns into a pile of pictures):
- it compares 2–6 variants (never a picture for a single word);
- the difference can be seen in a drawing;
- the learner's own phrases illustrate at least some of the variants.

The phrases under each picture are found by a pattern among the expressions tagged with one of `TAGS`, so new modules
fill the schemes by themselves. The drawings are in templates/_schemes.html, chosen by the panel's `pic`.
"""
from __future__ import annotations

import json
import re

from .i18n import tr

TAGS = {"zai_location", "place_zai", "you"}
# "on/in" in a figurative sense, not a position the drawing shows
FIGURATIVE = re.compile(r"网上|屏幕上|早上|晚上|脸上|身上|车上|牌子上|镜子里|手里")
MAX_EXAMPLES = 3

# panel key → pattern of the phrases that show it
WHERE = {
    "on": re.compile(r"上(?!午|班|去|来|衣)(面|边)?"),
    "under": re.compile(r"(?<!一)下(面|边)|子下"),
    "beside": re.compile(r"旁边"),
    "in": re.compile(r"(?<![这那哪])里(面|边)?"),
    "out": re.compile(r"外(面|边)"),
}
_PLACE = r"(上|下|里|外|旁)(面|边)?"
TWO_WAYS = {
    "place_first": re.compile(_PLACE + r"(还|也|一共)?有"),
    "thing_first": re.compile(r"^[^在有把，]{1,8}(?<![现放坐躺站挂停忘装拿打扔])在[^，]*" + _PLACE + r"。?$"),
}


def _tags(e: dict) -> set[str]:
    return set(json.loads(e.get("grammar") or "[]"))


def shows(e: dict) -> list[str]:
    """Panels that the expression illustrates."""
    if not _tags(e) & TAGS or FIGURATIVE.search(e["hanzi"]):
        return []
    return [k for k, rx in {**WHERE, **TWO_WAYS}.items() if rx.search(e["hanzi"])]


def link(e: dict) -> str | None:
    """Address of the scheme that explains the phrase (for the module page)."""
    return "/grammar#sch-where" if shows(e) else None


def _panel(key: str, pic: str, zh: str, pinyin: str, meaning: str, met: dict, ahead: dict) -> dict:
    ex = sorted(met.get(key, []), key=lambda e: len(e["hanzi"]))
    return {"key": key, "pic": pic, "zh": zh, "pinyin": pinyin, "meaning": meaning,
            "examples": ex[:MAX_EXAMPLES], "ahead": len(ahead.get(key, []))}


def for_block(block: str, gm: list[dict]) -> list[dict]:
    """Schemes of a grammar map block; gm = grammar.grammar_map() with audio links."""
    if block != "place":
        return []
    met: dict[str, list] = {}
    ahead: dict[str, list] = {}
    seen = set()
    for g in gm:
        if g["id"] not in TAGS:
            continue
        for kind, out in (("met", met), ("upcoming", ahead)):
            for e in g[kind]:
                if e["id"] not in seen:
                    seen.add(e["id"])
                    for k in shows(e):
                        out.setdefault(k, []).append(e)
    p = lambda *a: _panel(*a, met, ahead)
    return [{
        "id": "sch-where", "title": tr("Схема: где предмет", "Picture: where the thing is"),
        "rows": [
            # tips: (label, [lines]); in a line [place], {thing}, ~word that can be dropped~
            {"title": "", "tips": [
                (tr("Порядок", "Order"), [tr("{桌子} + [上] — сначала предмет, потом место: «стол + верх»",
                                             "{桌子} + [上] — first the thing, then the place: “table + top”")]),
                (tr("Можно и так", "Also said"), [tr("桌子上 = 桌子上面, так же 下面, 里面, 外面",
                                                     "桌子上 = 桌子上面, likewise 下面, 里面, 外面")]),
            ],
             "panels": [
                 p("on", "table_on", "在桌子上", "zài zhuōzi shàng", tr("на столе", "on the table")),
                 p("under", "table_under", "在桌子下", "zài zhuōzi xià", tr("под столом", "under the table")),
                 p("beside", "table_beside", "在桌子旁边", "zài zhuōzi pángbiān", tr("рядом со столом", "next to the table")),
                 p("in", "room_in", "在房间里", "zài fángjiān lǐ", tr("внутри комнаты", "in the room")),
                 p("out", "room_out", "在房间外", "zài fángjiān wài", tr("снаружи комнаты", "outside the room")),
             ]},
            {"title": tr("Одна картинка — две фразы", "One picture, two sentences"),
             "tips": [
                 (tr("В видео", "In the video"), ["~在~桌子~的~旁边有椅子"]),
                 (tr("Проще", "Simpler"), [tr("桌子旁边有椅子 — без 在 и 的 короче и естественнее",
                                              "桌子旁边有椅子 — shorter and more natural without 在 and 的")]),
             ],
             "panels": [
                 p("place_first", "chair_place", "[桌子旁边]有{椅子}", "Zhuōzi pángbiān yǒu yǐzi",
                   tr("Рядом со столом есть стул", "There is a chair next to the table")),
                 p("thing_first", "chair_thing", "{椅子}在[桌子旁边]", "Yǐzi zài zhuōzi pángbiān",
                   tr("Стул находится рядом со столом", "The chair is next to the table")),
             ],
             "answers": [("桌子旁边有什么？", tr("Что рядом со столом?", "What is next to the table?"),
                          tr("стул — новость", "the chair is news")),
                         ("椅子在哪儿？", tr("Где стул?", "Where is the chair?"),
                          tr("про стул уже говорим", "we already talk about the chair"))],
             "formulas": [tr("[место] + 有 + {предмет}", "[place] + 有 + {thing}"),
                          tr("{предмет} + 在 + [место]", "{thing} + 在 + [place]")]},
        ]}]


def coloured(text: str):
    """[place] and {thing} get the colours they have in the drawing; ~words~ that can be dropped are struck out."""
    import html
    from markupsafe import Markup
    t = html.escape(text)
    t = re.sub(r"~([^~]+)~", r'<s class="sch-drop">\1</s>', t)
    t = re.sub(r"\[([^\]]+)\]", r'<span class="sch-place">\1</span>', t)
    return Markup(re.sub(r"\{([^}]+)\}", r'<span class="sch-thing">\1</span>', t))
