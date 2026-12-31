"""SQLite storage. Schema is additive: migrations only add tables/columns, never drop data."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,              -- youtube_channel | youtube_playlist | youtube_video | local | manual
    url TEXT UNIQUE,
    title TEXT,
    author TEXT,
    series_filter TEXT,              -- regex: videos whose title matches are queued automatically
    notes TEXT,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,        -- yt:<id> | local:<hash>
    source_id INTEGER REFERENCES sources(id),
    url TEXT,
    local_path TEXT,
    title TEXT,
    author TEXT,
    duration REAL,
    series TEXT,
    level INTEGER,
    episode REAL,
    sort_key REAL,                   -- preparation / study order
    topic TEXT,
    transcript_path TEXT,            -- user-provided transcript (optional)
    status TEXT NOT NULL DEFAULT 'new',  -- new|queued|downloaded|transcribed|selected|built|failed|skipped
    status_detail TEXT,
    added_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS modules (
    id INTEGER PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    title_zh TEXT,
    topic TEXT,
    level INTEGER,
    seq REAL,
    summary TEXT,
    data TEXT NOT NULL DEFAULT '{}', -- JSON: patterns, conversation context, review notes
    status TEXT NOT NULL DEFAULT 'ready',  -- draft | ready | archived
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS module_videos (
    module_id INTEGER NOT NULL REFERENCES modules(id),
    video_id INTEGER NOT NULL REFERENCES videos(id),
    position INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (module_id, video_id)
);

CREATE TABLE IF NOT EXISTS expressions (
    id INTEGER PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,        -- stable id used in Anki (never recomputed)
    hanzi TEXT NOT NULL,
    hanzi_norm TEXT UNIQUE NOT NULL,
    pinyin TEXT,
    meaning_ru TEXT,
    meaning_en TEXT,
    literal TEXT,
    note TEXT,
    situation_ru TEXT,               -- for "situation -> expression" cards
    situation_en TEXT,
    kind TEXT DEFAULT 'sentence',
    first_module_id INTEGER REFERENCES modules(id),
    first_seen_at TEXT,              -- set when its module is first studied
    status TEXT NOT NULL DEFAULT 'new',   -- new | introduced | learning | familiar
    anki_interval INTEGER,
    anki_reps INTEGER,
    anki_checked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY,
    expression_id INTEGER NOT NULL REFERENCES expressions(id),
    video_id INTEGER NOT NULL REFERENCES videos(id),
    start REAL NOT NULL,
    end REAL NOT NULL,
    audio_path TEXT NOT NULL,        -- relative to data/
    frame_path TEXT,
    text_asr TEXT,
    asr_conf REAL,
    created_at TEXT NOT NULL,
    UNIQUE (video_id, expression_id)
);

CREATE TABLE IF NOT EXISTS module_items (
    module_id INTEGER NOT NULL REFERENCES modules(id),
    expression_id INTEGER NOT NULL REFERENCES expressions(id),
    clip_id INTEGER REFERENCES clips(id),
    position INTEGER NOT NULL,
    shadow INTEGER NOT NULL DEFAULT 0,
    situation INTEGER NOT NULL DEFAULT 0,
    is_new INTEGER NOT NULL DEFAULT 1,   -- 0 if the expression was introduced by an earlier module
    PRIMARY KEY (module_id, expression_id)
);

CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY,
    hanzi TEXT UNIQUE NOT NULL,
    pinyin TEXT,
    meaning_ru TEXT,
    meaning_en TEXT,
    source TEXT,                     -- notes | module
    first_seen_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS expression_words (
    expression_id INTEGER NOT NULL REFERENCES expressions(id),
    word_id INTEGER NOT NULL REFERENCES words(id),
    PRIMARY KEY (expression_id, word_id)
);

CREATE TABLE IF NOT EXISTS anki_notes (
    id INTEGER PRIMARY KEY,
    expression_id INTEGER NOT NULL REFERENCES expressions(id),
    card_kind TEXT NOT NULL,         -- listening | situation
    uid TEXT UNIQUE NOT NULL,
    note_id INTEGER,
    content_hash TEXT,
    activated INTEGER NOT NULL DEFAULT 0,
    synced_at TEXT
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    module_id INTEGER NOT NULL REFERENCES modules(id),
    mode TEXT NOT NULL,              -- first | second | third | review
    started_at TEXT NOT NULL,
    finished_at TEXT,
    abandoned INTEGER NOT NULL DEFAULT 0,
    rating TEXT,                     -- unclear | partial | mostly | comfortable
    notes TEXT
);

CREATE TABLE IF NOT EXISTS attempt_steps (
    attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    step TEXT NOT NULL,              -- watch | listen | shadow | build | anki | speak
    completed_at TEXT NOT NULL,
    seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (attempt_id, step)
);

CREATE TABLE IF NOT EXISTS clip_checks (
    attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    expression_id INTEGER NOT NULL REFERENCES expressions(id),
    understood INTEGER NOT NULL,     -- self-check during listening: 1 understood by ear, 0 not
    checked_at TEXT NOT NULL,
    PRIMARY KEY (attempt_id, expression_id)
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    module_ids TEXT NOT NULL DEFAULT '[]',
    topic TEXT,
    goal TEXT,
    prompt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    minutes INTEGER,
    self_rating TEXT,                -- hard | ok | good
    feedback TEXT,                   -- pasted from ChatGPT
    review_items TEXT                -- expressions to revisit next time
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    args TEXT,
    status TEXT NOT NULL DEFAULT 'running',   -- running | done | failed
    pid INTEGER,
    log_path TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- the learner's own phrases (found outside the modules), grouped into blocks for practice
CREATE TABLE IF NOT EXISTS phrase_sets (
    id INTEGER PRIMARY KEY,
    title_ru TEXT NOT NULL,
    title_en TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    practiced_at TEXT,                     -- last time the learner went through the whole block
    times_practiced INTEGER NOT NULL DEFAULT 0
);

-- the learner's own notes on grammar constructions (comparisons, explanations they collected)
CREATE TABLE IF NOT EXISTS grammar_user_notes (
    gid TEXT PRIMARY KEY,                  -- grammar.CATALOGUE id
    note TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- reading practice: a log of answers "recognised this word/phrase in writing" (reading.py derives the state)
CREATE TABLE IF NOT EXISTS reading_checks (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                    -- word | phrase
    item_id INTEGER NOT NULL,              -- words.id | expressions.id
    ok INTEGER NOT NULL,
    checked_at TEXT NOT NULL
);

-- answers of the "Build the sentence" step (syntax.py), a log
CREATE TABLE IF NOT EXISTS order_checks (
    id INTEGER PRIMARY KEY,
    attempt_id INTEGER NOT NULL REFERENCES attempts(id),
    topic TEXT NOT NULL,                   -- syntax.TOPICS
    kind TEXT NOT NULL,                    -- build (words put in order, first try) | say (self-rated)
    item TEXT NOT NULL,                    -- expressions.id | the Chinese text
    ok INTEGER NOT NULL,
    checked_at TEXT NOT NULL,
    UNIQUE (attempt_id, kind, item)
);

-- time really spent on cards, from Anki's own review log (anki.refresh_days); replaces the page timer of the Anki step
CREATE TABLE IF NOT EXISTS anki_days (
    day TEXT PRIMARY KEY,                  -- YYYY-MM-DD, local
    reviews INTEGER NOT NULL,
    minutes REAL NOT NULL
);

-- Anki cards of single words the learner misses by ear (wordcards.py); examples = JSON list of phrases
CREATE TABLE IF NOT EXISTS word_cards (
    id INTEGER PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,
    hanzi TEXT UNIQUE NOT NULL,
    pinyin TEXT,
    meaning_ru TEXT,
    meaning_en TEXT,
    examples TEXT NOT NULL,
    note_id INTEGER,
    content_hash TEXT,
    created_at TEXT NOT NULL,
    synced_at TEXT
);

CREATE TABLE IF NOT EXISTS my_phrases (
    id INTEGER PRIMARY KEY,
    set_id INTEGER NOT NULL REFERENCES phrase_sets(id),
    hanzi TEXT NOT NULL,
    pinyin TEXT,
    meaning_ru TEXT,
    meaning_en TEXT,
    note TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if config.get("server", "role") == "remote":
        # hosted copy: slow disk (an fsync ≈ 0.2 s), not a synced folder → WAL with few fsyncs
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA synchronous = NORMAL")
    else:
        # The DB sits in a Google Drive folder: keep a single file (no WAL side files).
        con.execute("PRAGMA journal_mode = DELETE")
    con.execute("PRAGMA busy_timeout = 30000")
    return con


# additive migrations: (table, column, definition)
COLUMNS = [
    ("clips", "verify_sim", "REAL"),        # similarity of re-recognized clip audio vs. text (0..1)
    ("expressions", "note_en", "TEXT"),     # English version of `note` (dashboard EN mode)
    ("expressions", "grammar", "TEXT"),     # JSON list of grammar.CATALOGUE ids used by the expression
    ("module_items", "tier", "INTEGER NOT NULL DEFAULT 1"),  # 1 = core phrase, 2 = extra (opens after 1st pass)
    ("expressions", "anki_wanted", "INTEGER"),  # 1 = the learner asked for a card of a third-wave phrase (tier 3)
    ("my_phrases", "pending", "INTEGER NOT NULL DEFAULT 0"),  # 1 = added without Claude, to be sorted on the PC
    ("phrase_sets", "note", "TEXT"),
    ("words", "unit", "INTEGER"),           # 1 = a real word, 0 = a chunk cut by segmentation (reading.annotate)
    ("words", "card_pinyin", "TEXT"),       # pinyin and meaning as used in the learner's phrases
    ("words", "card_ru", "TEXT"),
    ("words", "card_en", "TEXT"),
    ("expressions", "grammar_marks", "TEXT"),  # JSON {catalogue id: [parts of the sentence forming the construction]}         # the learner's comment on a block (constructions, tips)
]


def init() -> sqlite3.Connection:
    con = connect()
    con.executescript(SCHEMA)
    for table, col, decl in COLUMNS:
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    con.commit()
    return con


def kv_get(con, key, default=None):
    row = con.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def kv_set(con, key, value):
    con.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))
    con.commit()


def backup(tag: str = "") -> Path:
    """Consistent copy of the DB (keeps the last 30)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = config.BACKUPS / f"learn-{stamp}{('-' + tag) if tag else ''}.db"
    src = connect()
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    olds = sorted(config.BACKUPS.glob("learn-*.db"))
    for old in olds[:-30]:
        old.unlink(missing_ok=True)
    return dest


def daily_backup():
    if not config.DB_PATH.exists():
        return None
    today = datetime.now().strftime("%Y%m%d")
    if any(config.BACKUPS.glob(f"learn-{today}-*.db")):
        return None
    return backup("daily")


def rows(con, sql, params=()):
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def row(con, sql, params=()):
    r = con.execute(sql, params).fetchone()
    return dict(r) if r else None


def module_data(mod: dict) -> dict:
    try:
        return json.loads(mod.get("data") or "{}")
    except json.JSONDecodeError:
        return {}


__all__ = ["connect", "init", "now", "kv_get", "kv_set", "backup", "daily_backup", "rows", "row",
           "module_data"]
