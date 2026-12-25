"""Chinese interface catalogue (`cn i18n-zh`): collect every English UI string and translate the new ones with Claude.

Sources: `tr("ru", "en")` calls and `LDict(..., en={...})` values in Python (prompts.py excluded: the ChatGPT prompts
stay English in zh mode), `T("ru", "en")` in templates and in JS. The result is `cnlearn/i18n_zh.json`:
{"ui": {english: chinese}, "js": [english strings used by JavaScript]} — the JS subset is embedded into pages in zh
mode. Re-running only translates strings that are new; `--force` re-translates everything.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from . import i18n

HERE = Path(__file__).parent
_STR = r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
T_CALL = re.compile(r"\bT\(\s*" + _STR + r"\s*,\s*" + _STR + r"\s*\)")
SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)

EXTRA = ["weeks in a row"]  # T() calls with an expression as the Russian argument (the regex can't see them)

SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "i": {"type": "integer"}, "zh": {"type": "string"}}, "required": ["i", "zh"]}}}, "required": ["items"]}

PROMPT = """Translate user-interface strings of a web app into Simplified Chinese (zh-CN).

The app is a personal trainer for learning spoken Mandarin: modules built from Chinese videos, audio clips of native
speech, shadowing, Anki flashcards, conversation practice with ChatGPT, background listening, a grammar map, the
learner's own phrase collection. Chinese-speaking visitors use this interface to look around.

Rules:
- Natural, concise UI Chinese (buttons short, hints plain). Translate meaning, not word by word.
- Keep exactly: placeholders like {{n}} {{a}} {{u}}, HTML tags and entities, emoji, arrows (→ ← ›), symbols (· × ✓ +),
  numbers, leading/trailing spaces, and names: Anki, AnkiDroid, AnkiWeb, ChatGPT, YouTube, Whisper, Claude, Zhangkai,
  RU, EN.
- Terms: module → 单元; phrase/expression → 短语; shadowing → 跟读; pass (of a module) → 遍 (first pass → 第一遍);
  card → 卡片; review → 复习; extras → 拓展练习; background listening → 背景听力; grammar map → 语法地图;
  "My phrases" → 我的短语; block (group of phrases) → 组.
- Chinese words or pinyin already in a string stay as they are.

Return every item with its index i.

Strings:
{items}
"""


def _lit(s: str) -> str:
    return ast.literal_eval(s)


def collect() -> tuple[set[str], set[str]]:
    """(all English strings, those used by JavaScript)."""
    ui, js = set(), set()
    for py in HERE.rglob("*.py"):
        if py.name in ("prompts.py", "i18n_zh.py"):
            continue
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name == "tr" and len(node.args) == 2 and all(isinstance(a, ast.Constant) and isinstance(a.value, str)
                                                            for a in node.args):
                ui.add(node.args[1].value)
            elif name == "LDict":
                for kw in node.keywords:
                    if kw.arg == "en" and isinstance(kw.value, ast.Dict):
                        ui.update(v.value for v in kw.value.values
                                  if isinstance(v, ast.Constant) and isinstance(v.value, str))
    for f in [*(HERE / "web" / "templates").glob("*.html"), *(HERE / "web" / "static").glob("*.js")]:
        text = f.read_text(encoding="utf-8")
        scripts = text if f.suffix == ".js" else "\n".join(SCRIPT.findall(text))
        for m in T_CALL.finditer(text):
            ui.add(_lit(m.group(2)))
        for m in T_CALL.finditer(scripts):
            js.add(_lit(m.group(2)))
    ui.update(EXTRA)
    ui.discard("")
    return ui, js


def run(force: bool = False, log=print, chunk: int = 70) -> dict:
    from . import enrich
    ui, js = collect()
    old = {} if force else (json.loads(i18n.ZH_FILE.read_text(encoding="utf-8")).get("ui", {})
                            if i18n.ZH_FILE.exists() else {})
    have = {k: v for k, v in old.items() if k in ui}
    todo = sorted(s for s in ui if s not in have)
    log(f"[i18n-zh] {len(ui)} strings, {len(todo)} to translate")
    for start in range(0, len(todo), chunk):
        part = todo[start:start + chunk]
        res = enrich.call_claude(PROMPT.format(items="\n".join(f"{i}. {json.dumps(s, ensure_ascii=False)}"
                                                               for i, s in enumerate(part))), SCHEMA, timeout=600)
        got = {r["i"]: r["zh"] for r in res.get("items") or [] if isinstance(r.get("i"), int)}
        for i, s in enumerate(part):
            if got.get(i, "").strip():
                have[s] = got[i]
        log(f"[i18n-zh] {min(start + chunk, len(todo))}/{len(todo)}")
        _save(have, js)
    _save(have, js)
    missing = len(ui) - len(have)
    log(f"[i18n-zh] done: {len(have)} translated" + (f", {missing} missing (shown in English)" if missing else ""))
    return {"total": len(ui), "translated": len(have)}


def _save(ui: dict, js: set) -> None:
    data = {"ui": dict(sorted(ui.items())), "js": sorted(s for s in js if s in ui)}
    i18n.ZH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
