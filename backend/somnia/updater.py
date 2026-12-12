from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config
from .hub import hub

ROOT = config.ROOT
# exit code run.bat / run.sh restart on
RESTART_CODE = 75
# written when dependencies changed, the next start runs uv sync before anything is imported
SYNC_MARKER = config.DATA_DIR / "update-sync"
CHECK_EVERY = 6 * 3600

_lock = threading.Lock()
_state: dict = {
    "state": "idle",
    "version": None,
    "date": None,
    "branch": None,
    "behind": 0,
    "commits": [],
    "checkedAt": None,
    "error": None,
    # why updating is not possible here (no git, local changes...), None when it is
    "blocked": None,
}
_server = None
_restart = False


def _git(*args: str, timeout: float = 30) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"git {args[0]} failed")
    return r.stdout.strip()


def _tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for d in (Path.home() / ".local" / "bin", Path.home() / ".cargo" / "bin"):
        for n in (name, name + ".exe"):
            if (d / n).exists():
                return str(d / n)
    return None


def _run(cmd: list[str], cwd: Path, timeout: float) -> None:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode:
        tail = (r.stderr or r.stdout).strip().splitlines()[-6:]
        raise RuntimeError(f"{Path(cmd[0]).stem} failed: " + " / ".join(tail))


def status() -> dict:
    with _lock:
        return {**_state, "commits": list(_state["commits"]), "mode": config.settings().updates}


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)
    hub.broadcast({"type": "update", **status()})


def _blocked() -> str | None:
    if not (ROOT / ".git").exists():
        return "not_git"
    if not _tool("git"):
        return "no_git"
    try:
        _git("rev-parse", "--abbrev-ref", "@{u}")
    except Exception:
        return "no_upstream"
    if _git("status", "--porcelain", "--untracked-files=no"):
        return "local_changes"
    return None


def _local() -> None:
    try:
        sha, ct = _git("log", "-1", "--format=%h%x1f%ct").split("\x1f")
        _state.update(version=sha, date=int(ct) * 1000, branch=_git("rev-parse", "--abbrev-ref", "HEAD"))
    except Exception:
        pass


def check() -> dict:
    with _lock:
        if _state["state"] in ("checking", "updating", "restarting"):
            return {**_state}
        _state["state"] = "checking"
    _local()
    try:
        blocked = _blocked()
        behind, commits = 0, []
        if blocked not in ("not_git", "no_git", "no_upstream"):
            _git("fetch", "--quiet", timeout=90)
            behind = int(_git("rev-list", "--count", "HEAD..@{u}") or 0)
            if behind:
                for line in _git("log", "-30", "--format=%h%x1f%s%x1f%ct", "HEAD..@{u}").splitlines():
                    sha, subject, ct = line.split("\x1f")
                    commits.append({"sha": sha, "subject": subject, "date": int(ct) * 1000})
            if not blocked and int(_git("rev-list", "--count", "@{u}..HEAD") or 0):
                blocked = "ahead"
        _set(state="idle", behind=behind, commits=commits, checkedAt=int(time.time() * 1000), error=None, blocked=blocked)
    except Exception as e:
        _set(state="idle", checkedAt=int(time.time() * 1000), error=str(e))
    return status()


def _busy() -> bool:
    from . import jobs

    return any(j["status"] in ("queued", "running") for j in jobs.queue_list())


def apply() -> dict:
    """fast forwards to upstream, rebuilds what changed and restarts; raises with a reason when it can't"""
    with _lock:
        if _state["state"] in ("updating", "restarting"):
            return {**_state}
    blocked = _blocked()
    if blocked:
        raise ValueError(blocked)
    if _busy():
        raise ValueError("busy")
    _set(state="updating", error=None)
    threading.Thread(target=_apply, name="somnia-update", daemon=True).start()
    return status()


def _apply() -> None:
    from . import jobs

    old = _git("rev-parse", "HEAD")
    # nothing new starts while files change underneath the server
    was_paused = jobs.paused()
    jobs.set_paused(True)
    try:
        _git("pull", "--ff-only", "--quiet", timeout=180)
        changed = _git("diff", "--name-only", old, "HEAD").splitlines()
        if any(f.startswith("web/") for f in changed):
            npm = _tool("npm")
            if not npm:
                raise RuntimeError("npm not found")
            web = ROOT / "web"
            flags = ["--no-audit", "--no-fund", "--ignore-scripts"]
            try:
                _run([npm, "ci", *flags], web, 900)
            except RuntimeError:
                _run([npm, "install", *flags], web, 900)
            _run([npm, "run", "build"], web, 900)
        # windows keeps loaded packages locked, so dependencies are synced by the next start
        if any(f in ("pyproject.toml", "uv.lock") for f in changed):
            SYNC_MARKER.parent.mkdir(parents=True, exist_ok=True)
            SYNC_MARKER.write_text(old, "utf-8")
    except Exception as e:
        try:
            _git("reset", "--hard", "--quiet", old)
        except Exception:
            pass
        jobs.set_paused(was_paused)
        _set(state="idle", error=str(e))
        return
    _local()
    _set(state="restarting", behind=0, commits=[])
    restart()


def restart() -> None:
    global _restart
    _restart = True
    if _server is not None:
        _server.should_exit = True


def attach(server) -> None:
    global _server
    _server = server


def restart_requested() -> bool:
    return _restart


def respawn() -> None:
    """starts a fresh server process when no run script is there to restart this one"""
    if os.environ.get("SOMNIA_RUNNER"):
        sys.exit(RESTART_CODE)
    subprocess.Popen([sys.executable, "-m", "somnia", *sys.argv[1:]], cwd=os.getcwd(), env=os.environ.copy())
    sys.exit(0)


def sync_pending() -> None:
    """runs uv sync before torch and friends are imported, after an update changed dependencies"""
    if not SYNC_MARKER.exists():
        return
    uv = _tool("uv")
    if uv:
        print("[somnia] update: syncing dependencies...")
        r = subprocess.run([uv, "sync", "--no-progress"], cwd=ROOT)
        if r.returncode:
            print("[somnia] update: uv sync failed, run install again if something is missing")
    SYNC_MARKER.unlink(missing_ok=True)


def _auto() -> None:
    if config.settings().updates != "auto":
        return
    s = status()
    if s["behind"] and not s["blocked"] and s["state"] == "idle" and not _busy():
        try:
            apply()
        except ValueError:
            pass


def on_finish(job: dict, drained: bool) -> None:
    if drained:
        _auto()


def _loop() -> None:
    time.sleep(20)
    while True:
        if config.settings().updates != "off":
            check()
            _auto()
        time.sleep(CHECK_EVERY)


def startup() -> None:
    _local()
    threading.Thread(target=_loop, name="somnia-update-check", daemon=True).start()
