"""The hosted copy: the dashboard on a small server, reachable from the phone.

Roles
- The server (`[server] role = "remote"`) is the main copy of the learner's data: attempts, conversations, own
  phrases are written there. It has no GPU, Anki or Claude.
- The PC is the "kitchen": Whisper, Claude, Anki. `cn remote sync` brings the two together:
    1. upload new/changed media (clips, word audio, listening tracks) — harmless while the site runs;
    2. put the site into maintenance (data/MAINTENANCE: pages show "syncing", forms are refused);
    3. take the server's database (unless only the PC's copy changed since the last sync);
    4. PC jobs: sort phrases added on the site (Claude), switch on Anki cards of modules started on the site
       and pull Anki statuses, AnkiWeb sync, listening tracks with English hints, optionally prepare modules;
    5. send the database and the new files back, end maintenance.
  A content hash of the database (kv/jobs excluded) recorded at every sync detects edits on both sides in between;
  then sync stops instead of overwriting (`--prefer remote|local` decides).

Settings (PC, config.local.toml): [remote] host = ssh alias, path = folder on the server, url = public address.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from . import config, db, media

STATE = config.DATA / "remote_state.json"   # last synced DB hash (PC side)
SYNC_DIRS = ("media", "listen")              # whole folders mirrored to the server
CODE = ("cnlearn", "config.toml", "pyproject.toml")
SERVER_DEPS = ["fastapi>=0.115", "uvicorn>=0.32", "jinja2>=3.1", "python-multipart>=0.0.12", "requests>=2.32",
               "numpy", "pypinyin>=0.53", "jieba>=0.42", "opencc-python-reimplemented>=0.1.7"]


class RemoteError(Exception):
    pass


# ----------------------------------------------------------------- basics ---

def _cfg(key: str) -> str:
    v = config.get("remote", key)
    if not v:
        raise RemoteError(f"[remote] {key} is not set in config.local.toml")
    return v


def ssh(cmd: str, data: bytes | None = None, check: bool = True, timeout: int = 900) -> bytes:
    exe = shutil.which("ssh") or "ssh"
    p = subprocess.run([exe, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", _cfg("host"), cmd], input=data,
                       stdin=None if data is not None else subprocess.DEVNULL,
                       capture_output=True, timeout=timeout, creationflags=media.NO_WINDOW)
    if check and p.returncode != 0:
        raise RemoteError(f"ssh failed ({p.returncode}): {p.stderr.decode(errors='replace')[-500:]}")
    return p.stdout


def _rpath(*parts: str) -> str:
    return shlex.quote("/".join([_cfg("path").rstrip("/"), *parts]))


def _py(code: str) -> str:
    """Run Python in the server's venv, in the app folder."""
    return f"cd {_rpath()} && PYTHONUTF8=1 venv/bin/python -c {shlex.quote(code)}"


HASH_VERSION = 2


def db_hash(path: Path | None = None, version: int = HASH_VERSION) -> str:
    """Hash of the database content, ignoring bookkeeping tables (kv, jobs) that change on their own.

    Version 2 ignores the schema: a migration (a new empty table, a new column of NULLs) run on one side only must not
    look like an edit. Version 1 (schema included) is kept to read sync states saved before the change."""
    con = sqlite3.connect(path or config.DB_PATH)
    h = hashlib.sha256()
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for t in tables:
        if t in ("kv", "jobs") or t.startswith("sqlite_"):
            continue
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({t})")]
        if version == 1:
            h.update(f"#{t}:{','.join(cols)}".encode())
        first = True
        for row in con.execute(f"SELECT * FROM {t} ORDER BY rowid"):
            if version == 1:
                h.update(repr(row).encode())
                continue
            if first:
                h.update(f"#{t}".encode())
                first = False
            h.update(repr(sorted((c, v) for c, v in zip(cols, row) if v is not None)).encode())
    con.close()
    return h.hexdigest()[:16]


def _state() -> dict:
    return json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}


def _save_state(h: str) -> None:
    STATE.write_text(json.dumps({"hash": h, "v": HASH_VERSION, "at": db.now()}), encoding="utf-8")


# ------------------------------------------------------------------ files ---

def _norm(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Plain Unix permissions (folders synced by Google Drive come out read-only) and no caches."""
    if "__pycache__" in ti.name or ti.name.endswith(".pyc"):
        return None
    ti.mode = 0o755 if ti.isdir() else 0o644
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def _local_manifest() -> dict[str, list]:
    out = {}
    for d in SYNC_DIRS:
        base = config.DATA / d
        for p in base.rglob("*"):
            if p.is_file() and ".tmp" not in p.name:
                st = p.stat()
                out[p.relative_to(config.DATA).as_posix()] = [st.st_size, int(st.st_mtime)]
    for p in config.PREPARED.glob("*/vocab.json"):  # "Words of the episode" on the module page
        st = p.stat()
        out[p.relative_to(config.DATA).as_posix()] = [st.st_size, int(st.st_mtime)]
    return out


REMOTE_MANIFEST = """
import json, os
from pathlib import Path
data = Path('data'); out = {}
for d in %r:
    for root, _, files in os.walk(data / d):
        for f in files:
            p = Path(root) / f; st = p.stat()
            out[p.relative_to(data).as_posix()] = [st.st_size, int(st.st_mtime)]
for p in (data / 'prepared').glob('*/vocab.json'):
    st = p.stat(); out[p.relative_to(data).as_posix()] = [st.st_size, int(st.st_mtime)]
print(json.dumps(out))
""" % (SYNC_DIRS,)


def push_files(log=print) -> int:
    """Mirror media/listen (+ vocab.json) to the server: send new/changed files, delete removed ones."""
    local = _local_manifest()
    remote = json.loads(ssh(_py(REMOTE_MANIFEST)) or b"{}")
    send = [k for k, v in local.items() if remote.get(k) != v]
    # server-only stand-in tracks (no English voice there) are kept until the real ones arrive
    gone = [k for k in remote if k not in local and ".nohint." not in k]
    if send:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for k in send:
                tar.add(config.DATA / k, arcname=k, filter=_norm)
        ssh(f"mkdir -p {_rpath('data')} && tar --no-same-owner -xzf - -C {_rpath('data')}", data=buf.getvalue())
    if gone:
        ssh(_py(f"import os\nfor k in {gone!r}:\n    p = os.path.join('data', k)\n"
                f"    if os.path.exists(p): os.remove(p)"))
    for k in [k for k in send if k.startswith("listen/") and k.endswith(".mp3")]:  # real track replaces stand-in
        ssh(f"rm -f {_rpath('data', k.replace('.mp3', '.nohint.mp3'))} "
            f"{_rpath('data', k.replace('.mp3', '.nohint.json'))}", check=False)
    log(f"[remote] files: {len(send)} sent, {len(gone)} removed")
    return len(send)


# --------------------------------------------------------------- database ---

def remote_hash(version: int = HASH_VERSION) -> str | None:
    out = ssh(_py("from cnlearn import remote; import os; "
                  f"print(remote.db_hash(version={version}) if os.path.exists('data/learn.db') else '')")).decode().strip()
    return out or None


def _fetch_db() -> bytes:
    """A consistent copy of the server's DB (SQLite backup API; read-only, the site keeps running)."""
    return ssh(_py("import sqlite3, sys, tempfile, os\n"
                  "t = tempfile.mktemp(suffix='.db'); s = sqlite3.connect('data/learn.db'); d = sqlite3.connect(t)\n"
                  "s.backup(d); d.close(); s.close()\n"
                  "sys.stdout.buffer.write(open(t, 'rb').read()); os.remove(t)"))


def pull_db(log=print) -> None:
    """Server DB → PC (the PC's DB is backed up first)."""
    raw = _fetch_db()
    with tempfile.NamedTemporaryFile(delete=False, suffix=".db", dir=config.DATA) as f:
        f.write(raw)
        tmp = Path(f.name)
    try:
        chk = sqlite3.connect(tmp)
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
        chk.close()
        if ok != "ok":
            raise RemoteError(f"downloaded DB is damaged: {ok}")
        db.backup("before-pull")
        # through SQLite, not a file swap: the local dashboard may hold the DB open (Windows locks it)
        src, dst = sqlite3.connect(tmp), db.connect()
        src.backup(dst)
        dst.close()
        src.close()
    finally:
        tmp.unlink(missing_ok=True)
    log(f"[remote] database taken from the server ({len(raw) // 1024} KB)")


def push_db(log=print) -> None:
    raw = config.DB_PATH.read_bytes()
    # written into the live DB through SQLite (the server runs it in WAL mode: replacing the file would clash
    # with its -wal side file)
    ssh(f"mkdir -p {_rpath('data')} && cat > {_rpath('data', 'learn.db.new')} && " +
        _py("import os, sqlite3\nfrom cnlearn import db\n"
            "s = sqlite3.connect('data/learn.db.new'); d = db.connect()\n"
            "s.backup(d); d.close(); s.close(); os.remove('data/learn.db.new')"), data=raw)
    log(f"[remote] database sent to the server ({len(raw) // 1024} KB)")


def maintenance(on: bool) -> None:
    ssh(f"touch {_rpath('data', 'MAINTENANCE')}" if on else f"rm -f {_rpath('data', 'MAINTENANCE')}")


# -------------------------------------------------------------------- jobs ---

def _activate_started(con) -> list[int]:
    """Switch on the Anki cards of every started module (open items only). Returns the anki_notes ids changed."""
    from . import anki
    before = {r["id"] for r in db.rows(con, "SELECT id FROM anki_notes WHERE activated=1")}
    for r in db.rows(con, "SELECT DISTINCT module_id FROM attempts WHERE module_id IS NOT NULL"):
        anki.activate_module(con, r["module_id"])
    return sorted({r["id"] for r in db.rows(con, "SELECT id FROM anki_notes WHERE activated=1")} - before)


def anki_light(log=print) -> int:
    """Between full syncs (scheduled every few minutes, `cn remote anki`): if Anki runs on the PC, switch on the
    cards of modules started on the site and sync AnkiWeb, so the phone gets them. No maintenance window: reads a
    copy of the server's DB and writes back one small UPDATE."""
    from . import anki
    if not anki.available():
        return 0
    with tempfile.NamedTemporaryFile(delete=False, suffix=".db", dir=config.DATA) as f:
        f.write(_fetch_db())
        tmp = Path(f.name)
    try:
        con = db.connect(tmp)
        ids = _activate_started(con)
        con.close()
    finally:
        tmp.unlink(missing_ok=True)
    if ids:
        ssh(_py(f"from cnlearn import db\nc = db.connect()\n"
                f"c.execute('UPDATE anki_notes SET activated=1 WHERE id IN ({','.join(map(str, ids))})')\n"
                f"c.commit()"))
        anki.sync_ankiweb()
        log(f"[anki] switched on {len(ids)} note(s) of modules started on the site; AnkiWeb synced")
    return len(ids)


def _pc_jobs(con, log=print, prepare: int = 0) -> None:
    from . import anki, listen, myphrases
    try:
        myphrases.regroup_pending(con, log=log)
    except Exception as e:
        log(f"[phrases] skipped: {e}")
    if prepare:
        from . import pipeline
        pipeline.prepare_next(con, prepare, log=log)
    try:
        if anki.available():
            anki.sync_notes(con)
            _activate_started(con)        # modules started on the site
            anki.refresh_status(con)
            anki.sync_ankiweb()
            log("[anki] synced (+AnkiWeb)")
        else:
            log("[anki] Anki is not running — cards of newly started modules stay off until the next sync")
    except Exception as e:
        log(f"[anki] skipped: {e}")
    try:
        for m in listen.modules(con):
            for mode in listen.MODES:
                listen.track(con, m["id"], mode)
    except Exception as e:
        log(f"[listen] skipped: {e}")


def sync(log=print, prepare: int = 0, prefer: str = "") -> None:
    st = _state()
    last, ver = st.get("hash"), st.get("v", 1)  # a state saved by the old code holds a version-1 hash
    local_before = db_hash(version=ver)
    rh = remote_hash(ver)
    remote_changed = rh is not None and rh != last
    local_changed = local_before != last
    if rh is None:
        log("[remote] no database on the server yet: sending the PC's copy")
        remote_changed = False
    if remote_changed and local_changed and not prefer:
        raise RemoteError("both the PC's and the server's databases changed since the last sync. Run "
                          "`cn remote sync --prefer remote` (take the site's data, lose the PC's edits) or "
                          "`--prefer local` (overwrite the site). Back-ups of both are kept.")
    push_files(log)  # new media first: harmless while the site runs
    maintenance(True)
    try:
        take_remote = (remote_changed and not local_changed) or prefer == "remote"
        if take_remote:
            pull_db(log)
        elif remote_changed and prefer == "local":
            ssh(f"cp {_rpath('data', 'learn.db')} {_rpath('data', 'backups')}/learn-{time.strftime('%Y%m%d-%H%M%S')}"
                f"-overwritten-by-pc.db", check=False)
        con = db.init()
        _pc_jobs(con, log, prepare)
        con.close()
        push_db(log)
        push_files(log)
        _save_state(db_hash())
    finally:
        maintenance(False)
    log("[remote] sync done")


# ------------------------------------------------------------ deployment ---

def deploy(log=print) -> None:
    """Send the code to the server, install its few dependencies, restart the service."""
    root = config.ROOT
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in CODE:
            tar.add(root / name, arcname=name, filter=_norm)
    ssh(f"mkdir -p {_rpath()} && chmod -R u+w {_rpath('cnlearn')} 2>/dev/null; tar --no-same-owner -xzf - -C {_rpath()}", data=buf.getvalue())
    ssh(f"cd {_rpath()} && (test -x venv/bin/python || python3.12 -m venv venv) && "
        f"venv/bin/pip install -q --upgrade pip && venv/bin/pip install -q " + " ".join(shlex.quote(d) for d in SERVER_DEPS),
        timeout=1800)
    ssh("sudo systemctl restart cnlearn", check=False)
    log("[remote] code deployed, service restarted")


def _toml(cfg: dict) -> str:
    out = []
    for sec, vals in cfg.items():
        out.append(f"[{sec}]")
        for k, v in vals.items():
            out.append(f"{k} = {json.dumps(v, ensure_ascii=False) if not isinstance(v, bool) else str(v).lower()}")
        out.append("")
    return "\n".join(out)


def server_config(password: str) -> str:
    """The server's config.local.toml: the PC's personal settings + hosted-copy settings."""
    import tomllib
    p = config.ROOT / "config.local.toml"
    cfg = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cfg.pop("remote", None)
    cfg["server"] = {"port": 8770, "role": "remote", "password": password}
    cfg["llm"] = {**cfg.get("llm", {}), "enabled": False}
    return _toml(cfg)


UNIT = """[Unit]
Description=Chinese learning dashboard (cnlearn)
After=network-online.target

[Service]
User={user}
WorkingDirectory={path}
Environment=PYTHONUTF8=1
Environment=TZ={tz}
ExecStart={path}/venv/bin/uvicorn cnlearn.web.app:app --host 127.0.0.1 --port 8770 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""


def unit(user: str, path: str) -> str:
    # the learner's time zone: "this week" and timestamps match the PC's
    return UNIT.format(user=user, path=path, tz=config.get("server", "timezone") or "UTC")


def install_unit(log=print) -> None:
    user = ssh("whoami").decode().strip()
    ssh("sudo tee /etc/systemd/system/cnlearn.service >/dev/null && sudo systemctl daemon-reload && "
        "sudo systemctl restart cnlearn", data=unit(user, _cfg("path").rstrip("/")).encode())
    log("[remote] service updated")


def setup(log=print, password: str = "") -> str:
    """One-time server preparation: Python 3.12 + ffmpeg, the app, its config and a systemd service."""
    path = _cfg("path").rstrip("/")
    user = ssh("whoami").decode().strip()
    log("[remote] installing Python 3.12 and ffmpeg (a few minutes)…")
    ssh("set -e; export DEBIAN_FRONTEND=noninteractive; "
        "if ! command -v python3.12 >/dev/null; then sudo apt-get update -qq; "
        "sudo apt-get install -y -qq software-properties-common >/dev/null; "
        "sudo add-apt-repository -y ppa:deadsnakes/ppa >/dev/null; sudo apt-get update -qq; fi; "
        "sudo apt-get install -y -qq python3.12 python3.12-venv ffmpeg >/dev/null", timeout=1800)
    deploy(log)
    password = password or secrets.token_urlsafe(12)
    ssh(f"cat > {_rpath('config.local.toml')} && chmod 600 {_rpath('config.local.toml')}",
        data=server_config(password).encode())
    ssh(f"sudo tee /etc/systemd/system/cnlearn.service >/dev/null && sudo systemctl daemon-reload && "
        f"sudo systemctl enable --now cnlearn", data=unit(user, path).encode())
    log("[remote] service installed")
    return password
