"""Chinese text helpers: simplified normalization, pinyin, segmentation, frequency."""
from __future__ import annotations

import hashlib
import warnings

warnings.filterwarnings("ignore", category=SyntaxWarning)  # jieba on py3.12
import logging
import math
import re
from functools import lru_cache

HAN = re.compile(r"[㐀-鿿]")
PUNCT_END = "。！？!?…"
PUNCT_ALL = "，。！？、；：,.!?;:…—~～\"'“”‘’（）()《》【】[] 　"


@lru_cache(maxsize=1)
def _cc():
    from opencc import OpenCC
    return OpenCC("t2s")


@lru_cache(maxsize=1)
def _jieba():
    import jieba
    jieba.setLogLevel(logging.WARNING)
    jieba.initialize()
    return jieba


def simplified(text: str) -> str:
    return _cc().convert(text or "")


def norm(text: str) -> str:
    """Key for duplicate detection: simplified, Han + latin letters/digits only."""
    t = simplified(text)
    return "".join(ch for ch in t if HAN.match(ch) or ch.isalnum()).lower()


def uid_for(text: str) -> str:
    return "cnl-" + hashlib.sha1(norm(text).encode("utf-8")).hexdigest()[:10]


def han_count(text: str) -> int:
    return len(HAN.findall(text or ""))


def cut(text: str) -> list[str]:
    return [w for w in _jieba().lcut(simplified(text)) if HAN.search(w)]


def word_freq(word: str) -> int:
    j = _jieba()
    return j.dt.FREQ.get(word, 0)


def freq_score(word: str) -> float:
    """0..1, higher = more common (log scale over jieba's dictionary counts)."""
    f = word_freq(word)
    return min(1.0, math.log10(f + 1) / 6.0)


def pinyin(text: str) -> str:
    """Tone-marked pinyin grouped by words: 我想喝咖啡。 -> wǒ xiǎng hē kāfēi."""
    from pypinyin import Style, pinyin as _py
    out: list[str] = []
    for tok in _jieba().lcut(simplified(text)):
        if HAN.search(tok):
            syl = [s[0] for s in _py(tok, style=Style.TONE, heteronym=False, errors="ignore")]
            out.append("".join(syl))
        elif tok.strip():
            p = tok.strip()
            p = p.replace("，", ",").replace("。", ".").replace("？", "?").replace("！", "!")
            if out and p in ",.?!;:":
                out[-1] += p
            else:
                out.append(p)
    return " ".join(out)


_DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")


def _read_number(m: re.Match) -> str:
    """'11' → 十一, '205' → 二百零五 (up to 9999); longer digit strings are read digit by digit."""
    s = m.group(0)
    n = int(s)
    if len(s) > 4 or s.startswith("0") and len(s) > 1:
        return s.translate(_DIGITS)
    if n == 0:
        return "零"
    out, zero = "", False
    for value, unit in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, value)
        if d:
            if zero:
                out += "零"
            out += ("" if (unit == "十" and d == 1 and not out) else "零一二三四五六七八九"[d]) + unit
            zero = False
        elif out:
            zero = True
    return out


def syllables(text: str) -> list[str]:
    """Toneless pinyin syllables of the Han characters (numbers read as Chinese numerals: 11 → 十一)."""
    from pypinyin import Style, lazy_pinyin
    t = re.sub(r"\d+", _read_number, simplified(text or ""))
    han = "".join(HAN.findall(t))
    return lazy_pinyin(han, style=Style.NORMAL, errors="ignore") if han else []


def strip_trailing_punct(text: str) -> str:
    return text.strip().rstrip("，,、 ")
