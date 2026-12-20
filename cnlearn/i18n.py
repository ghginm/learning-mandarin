"""UI language (ru | en) for the dashboard. The default comes from config: [ui] language (English unless set).

The language is chosen per request (cookie `lang`, set by the RU/EN switch) and kept in a context variable, so
code anywhere (templates, study.py, prompts.py) can call `tr("по-русски", "in English")`. Strings live next to
their translation instead of in a key catalogue: easier to keep in sync when editing.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar

LANGS = ("ru", "en")
_lang: ContextVar[str | None] = ContextVar("lang", default=None)


def default() -> str:
    from . import config
    lang = config.get("ui", "language")
    return lang if lang in LANGS else "en"


def set_lang(lang: str | None) -> str:
    lang = lang if lang in LANGS else default()
    _lang.set(lang)
    return lang


def lang() -> str:
    return _lang.get() or default()


def is_en() -> bool:
    return lang() == "en"


def tr(ru: str, en: str) -> str:
    return en if is_en() else ru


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
        return self._en if is_en() else self._ru

    def __getitem__(self, k):
        return self._cur()[k]

    def __iter__(self):
        return iter(self._cur())

    def __len__(self):
        return len(self._cur())
