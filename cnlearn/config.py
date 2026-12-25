"""Paths and settings.

Project data (DB, clips, transcripts) lives in data/ inside the project folder (git-ignored: it is personal).
Heavy / regenerable things (venv, downloaded videos, Whisper models) live in %LOCALAPPDATA%/cnlearn.

Settings: DEFAULTS < config.toml (shared, in git) < config.local.toml (personal overrides, git-ignored).
"""
from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ["CNLEARN_DATA"]) if os.environ.get("CNLEARN_DATA") else ROOT / "data"  # override for tests
MEDIA = DATA / "media"
TRANSCRIPTS = DATA / "transcripts"
PREPARED = DATA / "prepared"
BACKUPS = DATA / "backups"
DB_PATH = DATA / "learn.db"

LOCAL = (Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else Path.home() / ".local" / "share") / "cnlearn"
CACHE = LOCAL / "cache"
DOWNLOADS = CACHE / "downloads"
LOGS = LOCAL / "logs"
HF_HOME = CACHE / "hf"

for _p in (DATA, MEDIA, TRANSCRIPTS, PREPARED, BACKUPS, CACHE, DOWNLOADS, LOGS):
    _p.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    "ui": {"language": "en"},
    "learner": {"level": "beginner", "native_language": "English", "weekly_minutes_target": 180,
                "conversations_per_week": 2, "conversation_minutes": 10, "notes_file": ""},
    "content": {"expressions_per_video": 10, "shadowing_per_module": 5, "clip_min_sec": 1.5,
                "clip_max_sec": 8.5, "translation_primary": "en", "translation_secondary": ""},
    "asr": {"model": "large-v3", "compute_type": "float16"},
    "llm": {"enabled": True, "command": "claude", "model": ""},
    "anki": {"url": "http://127.0.0.1:8765", "deck": "Chinese CI",
             "suspend_until_started": True, "exe": ""},
    "youtube": {"cookies_file": "%LOCALAPPDATA%/cnlearn/youtube_cookies.txt"},
    # role "remote": the hosted copy (no GPU / Anki / Claude there; see remote.py). password: login for the site.
    "server": {"port": 8770, "role": "local", "password": "", "timezone": "", "guest_key": "", "guest_host": ""},
    # on the PC: where the hosted copy lives (ssh host alias, folder, public URL) — `cn remote …`
    "remote": {"host": "", "path": "", "url": ""},
}


@lru_cache(maxsize=1)
def settings() -> dict:
    cfg = {k: dict(v) for k, v in DEFAULTS.items()}
    for path in (ROOT / "config.toml", ROOT / "config.local.toml"):
        if path.exists():
            with open(path, "rb") as f:
                user = tomllib.load(f)
            for section, values in user.items():
                cfg.setdefault(section, {}).update(values)
    if os.environ.get("CNLEARN_ANKI_URL"):  # tests
        cfg["anki"]["url"] = os.environ["CNLEARN_ANKI_URL"]
    return cfg


def get(section: str, key: str):
    return settings()[section][key]


def expand(p: str) -> Path:
    return Path(os.path.expandvars(p)).expanduser()


def media_url(rel: str | None) -> str | None:
    """URL of a file under data/media. The version changes whenever the file is re-cut: browsers and Cloudflare cache
    clips by URL, and would otherwise keep playing the old sound for hours."""
    if not rel:
        return None
    try:
        return f"/media/{rel}?v={int((MEDIA / rel).stat().st_mtime)}"
    except OSError:
        return f"/media/{rel}"


def rel_data(p: Path) -> str:
    """Store media paths relative to DATA so the folder can move."""
    return Path(p).resolve().relative_to(DATA.resolve()).as_posix()
