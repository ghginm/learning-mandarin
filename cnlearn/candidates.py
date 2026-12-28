"""Sentence segmentation from word timestamps and scoring of candidate expressions."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from . import config, textutil

END = "。！？!?"
SOFT = "，,、；;：:"


@dataclass
class Cand:
    id: str
    start: float
    end: float
    text: str
    conf: float
    min_prob: float
    gap_before: float
    gap_after: float
    n_han: int = 0
    words: list[str] = field(default_factory=list)
    new_words: list[str] = field(default_factory=list)
    count: int = 1
    known_expression: bool = False
    score: float = 0.0
    clip_start: float = 0.0
    clip_end: float = 0.0

    @property
    def dur(self) -> float:
        return self.end - self.start


def _flatten(tr: dict) -> list[dict]:
    words = []
    for si, s in enumerate(tr["segments"]):
        for w in s.get("words") or []:
            if w["word"].strip():
                words.append({**w, "seg": si, "slp": s.get("avg_logprob", 0)})
    return words


def _mk(units: list[list[dict]], all_words: list[dict]) -> list[Cand]:
    out = []
    index = {id(w): i for i, w in enumerate(all_words)}
    for u in units:
        if not u:
            continue
        i0, i1 = index[id(u[0])], index[id(u[-1])]
        prev_end = all_words[i0 - 1]["end"] if i0 > 0 else 0.0
        next_start = all_words[i1 + 1]["start"] if i1 + 1 < len(all_words) else u[-1]["end"] + 2
        text = "".join((" " if k and w["seg"] != u[k - 1]["seg"] and u[k - 1]["word"].strip()[-1:] not in END + SOFT
                        else "") + w["word"] for k, w in enumerate(u)).strip()
        text = textutil.strip_trailing_punct(text)
        probs = [w["prob"] for w in u]
        out.append(Cand(id="", start=u[0]["start"], end=u[-1]["end"], text=text,
                        conf=sum(probs) / len(probs), min_prob=min(probs),
                        gap_before=max(0.0, u[0]["start"] - prev_end),
                        gap_after=max(0.0, next_start - u[-1]["end"])))
    return out


# words that cannot end an utterance: a pause after them is hesitation, not a sentence boundary
NO_END = {"在", "把", "用", "给", "跟", "和", "从", "对", "被", "让", "的", "是", "很", "要", "会", "想", "去", "到"}
DANGLING_TAIL = {"我", "你", "他", "她", "这", "这是", "这个", "这个是", "那", "那是", "我想", "我要", "我会", "我用",
                 "我把", "我在", "然后", "还有", "就是"}
SUBORDINATE_END = ("的时候", "以后", "以前", "之后", "之前", "因为", "如果", "所以", "但是", "然后")


def _breakable(words: list[dict]) -> list[bool]:
    """ok[i]: a break after words[i] does not split a jieba word. Slow speakers pause inside words
    (卫…生间, 打…开); Whisper then emits separate tokens with a gap, which must not become a boundary."""
    text, ends = "", []
    for w in words:
        text += w["word"].strip()
        ends.append(len(text))
    bounds, pos = set(), 0
    for tok in textutil._jieba().cut(text):
        pos += len(tok)
        bounds.add(pos)
    ok = []
    for w, e in zip(words, ends):
        t = w["word"].strip()
        punct = bool(t) and t[-1] in END + SOFT
        ok.append(punct or (e in bounds and t not in NO_END))
    return ok


def _clauses(text: str) -> list[str]:
    out, cur = [], ""
    for ch in text:
        if ch in END + SOFT or ch.isspace():
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def fragment_penalty(text: str) -> float:
    """Dangling words after a comma, stutters, bare subordinate clauses."""
    cl = _clauses(text)
    p = 0.0
    if len(cl) >= 2 and (textutil.han_count(cl[-1]) <= 1 or textutil.han_count(cl[0]) <= 1):
        p += 1.5
    norms = [textutil.norm(c) for c in cl]
    if any(a and b and (b.startswith(a) or a.startswith(b)) for a, b in zip(norms, norms[1:])):
        p += 1.0  # "我，我正在刷牙", "看手机，看手机"
    ws = textutil.cut(text)
    if any(ws[i] == ws[i + 2] and ws[i + 1] == ws[i + 3] for i in range(len(ws) - 3)):
        p += 1.0  # "我用我用水洗"
    if textutil.norm(text).endswith(SUBORDINATE_END):
        p += 0.8
    if ws and (ws[-1] in NO_END or ws[-1] in DANGLING_TAIL or "".join(ws[-2:]) in DANGLING_TAIL):
        p += 1.2  # "…，这是", "拉开窗帘我", "走到卫生间我想"
    return p


def segment(tr: dict) -> list[Cand]:
    """Sentence-level units, plus clause-level pieces and pairs of clauses."""
    max_d = config.get("content", "clip_max_sec")
    min_d = config.get("content", "clip_min_sec")
    words = _flatten(tr)
    if not words:  # subtitle-only transcript: one candidate per cue
        cands = []
        segs = tr["segments"]
        for i, s in enumerate(segs):
            gb = s["start"] - segs[i - 1]["end"] if i else 1.0
            ga = segs[i + 1]["start"] - s["end"] if i + 1 < len(segs) else 1.0
            cands.append(Cand(id="", start=s["start"], end=s["end"], text=textutil.strip_trailing_punct(s["text"]),
                              conf=0.9, min_prob=0.9, gap_before=max(gb, 0), gap_after=max(ga, 0)))
        return cands

    ok = _breakable(words)
    pos = {id(w): i for i, w in enumerate(words)}
    sentences: list[list[dict]] = []
    cur: list[dict] = []
    for i, w in enumerate(words):
        cur.append(w)
        t = w["word"].strip()
        nxt = words[i + 1] if i + 1 < len(words) else None
        gap = (nxt["start"] - w["end"]) if nxt else 99
        seg_break = nxt is not None and nxt["seg"] != w["seg"]
        if nxt is None or (t and t[-1] in END) or (ok[i] and (gap > 0.9 or (seg_break and gap > 0.35))) \
                or gap > 2.5:
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)

    units: list[list[dict]] = []
    for s in sentences:
        dur = s[-1]["end"] - s[0]["start"]
        if dur <= max_d:
            units.append(s)
        if len(s) > 1:  # clause pieces: short complete chunks often make the best cards
            pieces, cur = [], []
            for i, w in enumerate(s):
                cur.append(w)
                nxt = s[i + 1] if i + 1 < len(s) else None
                gap = (nxt["start"] - w["end"]) if nxt else 99
                # Whisper often writes no punctuation and stretches words over the pauses: then the borders of its
                # segments are the only trace of where one phrase ends
                seg_break = nxt is not None and nxt["seg"] != w["seg"]
                if w["word"].strip()[-1:] in SOFT or (ok[pos[id(w)]] and (gap > 0.45 or seg_break)):
                    pieces.append(cur)
                    cur = []
            if cur:
                pieces.append(cur)
            if len(pieces) > 1:
                # single clauses and pairs of adjacent clauses that fit
                for a in range(len(pieces)):
                    for b in range(a, min(a + 2, len(pieces))):
                        chunk = [w for p in pieces[a:b + 1] for w in p]
                        d = chunk[-1]["end"] - chunk[0]["start"]
                        if min_d <= d <= max_d and chunk != s:
                            units.append(chunk)
    return _mk(units, words)


def score(cands: list[Cand], known_words: set[str], known_exprs: set[str]) -> list[Cand]:
    min_d = config.get("content", "clip_min_sec")
    max_d = config.get("content", "clip_max_sec")
    groups: dict[str, list[Cand]] = {}
    for c in cands:
        c.n_han = textutil.han_count(c.text)
        key = textutil.norm(c.text)
        if key:
            groups.setdefault(key, []).append(c)

    best: list[Cand] = []
    for key, group in groups.items():
        for c in group:
            c.count = len(group)
            gb, ga = c.gap_before, c.gap_after
            c.clip_start = max(0.0, c.start - min(0.2, max(0.04, gb - 0.1)))
            c.clip_end = c.end + min(0.45, max(0.04, ga - 0.1))
        g = max(group, key=lambda c: (min(c.gap_before, c.gap_after, 0.4), c.conf))
        d = g.clip_end - g.clip_start
        if not (min_d <= d <= max_d + 0.4) or g.n_han < 2 or g.n_han > 26 or g.conf < 0.5:
            continue
        g.words = textutil.cut(g.text)
        g.new_words = [w for w in g.words if w not in known_words]
        g.known_expression = key in known_exprs
        s = 0.0
        s += 1.0 if 2.0 <= d <= 8.0 else 0.4
        s += 0.6 if 4 <= g.n_han <= 16 else 0.0
        s += (g.conf - 0.7) * 2
        s += 0.5 if min(g.gap_before, g.gap_after) >= 0.2 else (-0.6 if min(g.gap_before, g.gap_after) < 0.06 else 0)
        freqs = [textutil.freq_score(w) for w in g.words] or [0]
        s += sum(freqs) / len(freqs)
        nn = len(g.new_words)
        s += {0: 0.1, 1: 0.9, 2: 0.8, 3: 0.4}.get(nn, -0.4)
        s += 0.3 * min(g.count - 1, 3)
        if g.known_expression:
            s -= 1.0
        s -= fragment_penalty(g.text)
        g.score = round(s, 3)
        best.append(g)
    best.sort(key=lambda c: -c.score)
    for i, c in enumerate(best):
        c.id = f"c{i + 1:03d}"
    return best


def trim_span(tr: dict, start: float, end: float, keep: str) -> dict | None:
    """Narrow a candidate span to the part whose text is `keep` (a contiguous piece of its ASR text), using word
    timestamps. Returns new start/end/clip_start/clip_end, or None if `keep` can't be located."""
    words = _flatten(tr)
    idx = [i for i, w in enumerate(words) if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    if not idx or not textutil.norm(keep):
        return None
    chars: list[tuple[str, int]] = []
    for i in idx:
        chars += [(ch, i) for ch in textutil.norm(words[i]["word"])]
    hay, k = "".join(c for c, _ in chars), textutil.norm(keep)
    pos, n = hay.find(k), len(k)
    if pos < 0:  # homophone fixes in `keep`: match on toneless syllables instead
        hs = [(textutil.syllables(c) or [c])[0] for c, _ in chars]
        ks = [(textutil.syllables(c) or [c])[0] for c in k]
        pos = next((p for p in range(len(hs) - len(ks) + 1) if hs[p:p + len(ks)] == ks), -1)
        n = len(ks)
    if pos < 0:
        return None
    i0, i1 = chars[pos][1], chars[pos + n - 1][1]
    ws, we = words[i0]["start"], words[i1]["end"]
    prev_end = words[i0 - 1]["end"] if i0 > 0 else 0.0
    next_start = words[i1 + 1]["start"] if i1 + 1 < len(words) else we + 2
    gb, ga = max(0.0, ws - prev_end), max(0.0, next_start - we)
    return {"start": round(ws, 3), "end": round(we, 3),
            "clip_start": round(max(0.0, ws - min(0.2, max(0.04, gb - 0.1))), 3),
            "clip_end": round(we + min(0.45, max(0.04, ga - 0.1)), 3)}


def to_json(cands: list[Cand]) -> list[dict]:
    out = []
    for c in cands:
        d = asdict(c)
        for k in ("start", "end", "conf", "min_prob", "gap_before", "gap_after", "clip_start", "clip_end"):
            d[k] = round(d[k], 3)
        out.append(d)
    return out
