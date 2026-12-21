"""Content library: sources (channels, single videos, local files, transcripts) and downloads."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import config, db, media

YT_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


class YouTubeBlocked(RuntimeError):
    pass


# ---------------------------------------------------------------- yt-dlp ---

def _js_runtime() -> list[str]:
    for name in ("deno", "node"):
        p = shutil.which(name)
        if p:
            return ["--js-runtimes", f"{name}:{p}"]
    hermes = Path(os.environ.get("LOCALAPPDATA", "")) / "hermes" / "node" / "node.exe"
    if hermes.exists():
        return ["--js-runtimes", f"node:{hermes}"]
    return []


def _ytdlp(args: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "yt_dlp", "--no-warnings", *_js_runtime()]
    cookies = config.expand(config.get("youtube", "cookies_file"))
    if cookies.exists():
        cmd += ["--cookies", str(cookies)]
    cmd += args
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    p = subprocess.run(cmd, creationflags=media.NO_WINDOW, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env)
    if p.returncode != 0:
        err = (p.stderr or "").strip()
        if "confirm you" in err and "bot" in err:
            raise YouTubeBlocked(
                "YouTube requires sign-in (bot check). Export cookies.txt from a browser signed in to "
                f"YouTube and save it as {cookies} — see README.md, section 'YouTube cookies'.")
        raise RuntimeError(f"yt-dlp failed: {err[-800:]}")
    return p


# ------------------------------------------------------- title parsing ---

def parse_series(title: str, channel: str = "") -> dict:
    """Extract level/episode for sequential series (works for Zhangkai's 'Level 1 · EP03')."""
    t = title or ""
    out: dict = {"series": None, "level": None, "episode": None}
    m_lvl = re.search(r"Level\s*(\d+)", t, re.I)
    m_ep = re.search(r"\bEP\s*0*(\d+)", t, re.I)
    plus = re.search(r"\bEP\s*0*(\d+)\s*PLUS", t, re.I)
    if m_ep:
        ep = float(m_ep.group(1)) + (0.5 if plus else 0)
        out["episode"] = ep
        if m_lvl:
            out["level"] = int(m_lvl.group(1))
        elif re.search(r"Beginner Chinese|Easy Chinese|PLUS", t, re.I):
            out["level"] = 1
        if out["level"]:
            out["series"] = f"{channel or 'Series'} Level {out['level']}".strip()
    return out


def video_key_for_url(url: str) -> str | None:
    m = YT_ID.search(url)
    return f"yt:{m.group(1)}" if m else None


# ------------------------------------------------------------- sources ---

def add_channel(con, url: str, series_filter: str | None = None, title: str | None = None) -> int:
    url = url.rstrip("/")
    if url.endswith("/videos"):
        url = url[: -len("/videos")]
    con.execute("INSERT OR IGNORE INTO sources(kind,url,title,series_filter,added_at) VALUES(?,?,?,?,?)",
                ("youtube_channel", url, title, series_filter, db.now()))
    if series_filter is not None:
        con.execute("UPDATE sources SET series_filter=? WHERE url=?", (series_filter, url))
    con.commit()
    return con.execute("SELECT id FROM sources WHERE url=?", (url,)).fetchone()["id"]


def refresh_channel(con, source_id: int) -> dict:
    src = db.row(con, "SELECT * FROM sources WHERE id=?", (source_id,))
    p = _ytdlp(["--flat-playlist", "-J", src["url"] + "/videos"], timeout=600)
    data = json.loads(p.stdout)
    channel = data.get("channel") or data.get("uploader") or src.get("title") or ""
    author = channel
    if not src.get("title"):
        con.execute("UPDATE sources SET title=?, author=? WHERE id=?", (channel, author, source_id))
    added = queued = 0
    flt = re.compile(src["series_filter"], re.I) if src.get("series_filter") else None
    short = re.sub(r"\s*Chinese\s*$", "", channel).strip() or channel
    for e in data.get("entries") or []:
        vid = e.get("id")
        if not vid:
            continue
        key = f"yt:{vid}"
        title = e.get("title") or ""
        s = parse_series(title, short)
        exists = con.execute("SELECT id, status FROM videos WHERE key=?", (key,)).fetchone()
        if exists:
            con.execute("UPDATE videos SET title=COALESCE(NULLIF(?,''),title), duration=COALESCE(?,duration) "
                        "WHERE id=?", (title, e.get("duration"), exists["id"]))
            continue
        status = "queued" if (flt and flt.search(title)) else "new"
        sort_key = (s["level"] or 9) * 1000 + (s["episode"] or 999) if s["episode"] else None
        con.execute(
            "INSERT INTO videos(key,source_id,url,title,author,duration,series,level,episode,sort_key,status,added_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, source_id, f"https://www.youtube.com/watch?v={vid}", title, author, e.get("duration"),
             s["series"], s["level"], s["episode"], sort_key, status, db.now()))
        added += 1
        queued += status == "queued"
    con.commit()
    return {"added": added, "queued": queued, "channel": channel}


def add_video_url(con, url: str, title: str | None = None, queue: bool = True,
                  sort_key: float | None = None) -> int:
    key = video_key_for_url(url)
    if not key:
        raise ValueError(f"Not a YouTube video URL: {url}")
    meta = {}
    try:
        p = _ytdlp(["-J", "--skip-download", url], timeout=300)
        meta = json.loads(p.stdout)
    except Exception as e:  # metadata is optional at this point (e.g. bot check)
        print(f"[warn] metadata not fetched yet: {e}")
    title = title or meta.get("title") or url
    author = meta.get("channel") or meta.get("uploader")
    s = parse_series(title, author or "")
    con.execute(
        "INSERT OR IGNORE INTO videos(key,url,title,author,duration,series,level,episode,sort_key,status,added_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (key, f"https://www.youtube.com/watch?v={key[3:]}", title, author, meta.get("duration"), s["series"],
         s["level"], s["episode"], sort_key, "queued" if queue else "new", db.now()))
    con.commit()
    return con.execute("SELECT id FROM videos WHERE key=?", (key,)).fetchone()["id"]


def add_local(con, path: str, title: str | None = None, author: str | None = None,
              level: int | None = None, sort_key: float | None = None) -> int:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(p)
    key = "local:" + hashlib.sha1(f"{p.name}:{p.stat().st_size}".encode()).hexdigest()[:12]
    con.execute(
        "INSERT OR IGNORE INTO videos(key,local_path,title,author,level,sort_key,status,added_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (key, str(p), title or p.stem, author, level, sort_key, "queued", db.now()))
    con.commit()
    return con.execute("SELECT id FROM videos WHERE key=?", (key,)).fetchone()["id"]


def attach_transcript(con, video_id: int, path: str) -> None:
    """Attach an existing transcript (.srt/.vtt with timings, or .txt as a reference text)."""
    src = Path(path).expanduser().resolve()
    v = db.row(con, "SELECT key FROM videos WHERE id=?", (video_id,))
    dest = config.TRANSCRIPTS / f"{safe_key(v['key'])}.user{src.suffix.lower()}"
    shutil.copyfile(src, dest)
    con.execute("UPDATE videos SET transcript_path=?, updated_at=? WHERE id=?",
                (config.rel_data(dest), db.now(), video_id))
    con.commit()


def safe_key(key: str) -> str:
    return key.replace(":", "_")


def set_status(con, video_id: int, status: str, detail: str | None = None) -> None:
    con.execute("UPDATE videos SET status=?, status_detail=?, updated_at=? WHERE id=?",
                (status, detail, db.now(), video_id))
    con.commit()


# ------------------------------------------------------------ download ---

def media_file(video: dict) -> Path:
    """Local media file for a video, downloading it if needed (YouTube → 480p mp4 in local cache)."""
    if video.get("local_path"):
        return Path(video["local_path"])
    vid = video["key"].split(":", 1)[1]
    folder = config.DOWNLOADS / vid
    folder.mkdir(parents=True, exist_ok=True)
    existing = [f for f in folder.glob("video.*") if f.suffix in (".mp4", ".mkv", ".webm")]
    if not existing:
        _download(video, folder)
        existing = [f for f in folder.glob("video.*") if f.suffix in (".mp4", ".mkv", ".webm")]
    if not existing:
        raise RuntimeError("download finished but no video file found")
    info = folder / "video.info.json"
    if info.exists():
        meta = json.loads(info.read_text(encoding="utf-8"))
        return_meta = {"title": meta.get("title"), "author": meta.get("channel"), "duration": meta.get("duration")}
        video.update({k: v for k, v in return_meta.items()
                      if v and (not video.get(k) or video.get(k) == video.get("url"))})
    return existing[0]


def _download(video: dict, folder: Path) -> None:
    _ytdlp([
        "-f", "bv*[height<=480][ext=mp4]+ba[ext=m4a]/b[height<=480]/bv*[height<=480]+ba/b",
        "--merge-output-format", "mp4",
        "--write-info-json", "--write-subs", "--sub-langs", "zh.*,zh-Hans.*,zh-CN", "--sub-format", "vtt",
        "-o", str(folder / "video.%(ext)s"),
        video["url"],
    ], timeout=1800)


def uploader_subtitles(video: dict) -> Path | None:
    if video.get("local_path") or not video["key"].startswith("yt:"):
        return None
    folder = config.DOWNLOADS / video["key"][3:]
    subs = sorted(folder.glob("video.zh*.vtt"))
    return subs[0] if subs else None
