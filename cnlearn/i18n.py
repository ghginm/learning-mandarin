"""UI language (ru | en | zh) for the dashboard. The default comes from config: [ui] language (English unless set).

The language is chosen per request (cookie `lang`, set by the RU/EN switch; without the cookie, the browser's
preferred language from Accept-Language: Russian → ru, anything else → en; no header → the config default) and kept in a context variable, so
code anywhere (templates, study.py, prompts.py) can call `tr("по-русски", "in English")`. Strings live next to
their translation instead of in a key catalogue: easier to keep in sync when editing.

Chinese (zh) is a third interface language for visitors: `tr(ru, en)` looks the English text up in the catalogue
`i18n_zh.json` (English → Chinese, filled by `cn i18n-zh` with Claude) and falls back to English. Content (phrase
translations, module summaries) follows English in zh mode. Strings with variables are written as templates —
`tr("… {n}", "… {n}").format(n=…)` — so the catalogue can hold them.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

LANGS = ("ru", "en", "zh")
ZH_FILE = Path(__file__).with_name("i18n_zh.json")
_lang: ContextVar[str | None] = ContextVar("lang", default=None)


def default() -> str:
    from . import config
    lang = config.get("ui", "language")
    return lang if lang in LANGS else "en"


def set_lang(lang: str | None) -> str:
    lang = lang if lang in LANGS else default()
    _lang.set(lang)
    return lang


def browser(accept_language: str | None) -> str | None:
    """The browser's preferred language (the first, highest-q entry of Accept-Language): "ru", "zh" or else "en"."""
    best, best_q = None, -1.0
    for part in (accept_language or "").split(","):
        tag, _, params = part.strip().partition(";")
        if not tag or tag == "*":
            continue
        q = 1.0
        if params.strip().startswith("q="):
            try:
                q = float(params.strip()[2:])
            except ValueError:
                q = 0.0
        if q > best_q:
            best, best_q = tag.split("-")[0].lower(), q
    if best is None:
        return None
    return best if best in ("ru", "zh") else "en"


def from_request(request) -> str:
    """Set the language for a web request: cookie, else the browser's language, else the config default."""
    cookie = request.cookies.get("lang")
    return set_lang(cookie if cookie in LANGS else browser(request.headers.get("accept-language")))


def lang() -> str:
    return _lang.get() or default()


def is_en() -> bool:
    """English content (phrase translations, summaries): EN mode and also ZH mode, which has no content of its own."""
    return lang() != "ru"


@lru_cache(maxsize=1)
def _zh_data() -> dict:
    try:
        return json.loads(ZH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def zh(en: str) -> str:
    return (_zh_data().get("ui") or {}).get(en) or en


def zh_js() -> dict:
    """The part of the catalogue JavaScript needs (embedded into pages in zh mode as window.ZH)."""
    ui = _zh_data().get("ui") or {}
    return {k: ui[k] for k in _zh_data().get("js") or [] if k in ui}


def tr(ru: str, en: str) -> str:
    cur = lang()
    return ru if cur == "ru" else zh(en) if cur == "zh" else en


def pick(d: dict | None, key: str, fallback: str = "") -> str:
    """Content field in the current language: d[key_en] / d[key_ru] (or d[key]), falling back to the other one.
    pick(item, "meaning") → item["meaning_en"] in EN mode if present, else item["meaning_ru"]."""
    if not d:
        return fallback
    ru = d.get(f"{key}_ru") or d.get(key) or ""
    en = d.get(f"{key}_en") or ""
    return (en or ru or fallback) if is_en() else (ru or en or fallback)


class LDict(Mapping):
    """A dict whose values depend on the current language: LDict(ru={...}, en={...})."""

    def __init__(self, ru: dict, en: dict):
        self._ru, self._en = ru, en

    def _cur(self) -> dict:
        cur = lang()
        if cur == "zh":
            return {k: zh(v) if isinstance(v, str) else v for k, v in self._en.items()}
        return self._en if cur == "en" else self._ru

    def __getitem__(self, k):
        return self._cur()[k]

    def __iter__(self):
        return iter(self._cur())

    def __len__(self):
        return len(self._cur())
