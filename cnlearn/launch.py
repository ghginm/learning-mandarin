"""Desktop launcher: start the dashboard in the background if it isn't running, then open the browser."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import requests

from . import config


def url() -> str:
    return f"http://127.0.0.1:{config.get('server', 'port')}/"


def running() -> bool:
    try:
        return requests.get(url() + "health", timeout=1).ok
    except requests.RequestException:
        return False


def start_server() -> None:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    log = open(config.LOGS / "server.log", "a", encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    subprocess.Popen([str(pyw if pyw.exists() else exe), "-m", "uvicorn", "cnlearn.web.app:app", "--host", "127.0.0.1",
                      "--port", str(config.get("server", "port"))],
                     cwd=str(config.ROOT), stdout=log, stderr=log, env=env,
                     creationflags=0x00000008 | 0x00000200 | 0x08000000)  # detached, new group, no window


def main() -> None:
    if not running():
        start_server()
        for _ in range(60):
            time.sleep(0.5)
            if running():
                break
    webbrowser.open(url())


if __name__ == "__main__":
    main()
