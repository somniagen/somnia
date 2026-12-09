from __future__ import annotations

import asyncio
import errno
import json
import re
import shutil
import time
import uuid
from pathlib import Path

import httpx

from . import civitai, hf, models
from .config import DATA_DIR, settings

TYPE_MAP: dict[str, tuple[str, str]] = {
    "checkpoint": ("checkpoint", "checkpoints"),
    "lora": ("lora", "loras"),
    "locon": ("lora", "loras"),
    "dora": ("lora", "loras"),
    "vae": ("vae", "vae"),
    "upscaler": ("upscaler", "upscale_models"),
    "textencoder": ("text_encoder", "text_encoders"),
    "textualinversion": ("embedding", "embeddings"),
}
KIND_FOLDER = {kind: folder for kind, folder in TYPE_MAP.values()} | {"detector": "ultralytics"}

MAX_CONCURRENT = 2
THROTTLE = 0.25
RETRIES = 3
# free space kept on top of what a download needs
DISK_MARGIN = 256 << 20
STATE_FILE = DATA_DIR / "downloads.json"
ACTIVE = ("queued", "downloading")

_downloads: dict[str, dict] = {}
# how to (re)start each download: url, dest, auth, sidecar; keys starting with _ are not persisted
_specs: dict[str, dict] = {}
_tasks: dict[str, asyncio.Task] = {}
_pausing: set[str] = set()
_sem: asyncio.Semaphore | None = None
_loaded = False
# called with the download dict whenever its status changes
on_change: list = []


class DownloadError(Exception):
    def __init__(self, message: str, code: str = "failed", status: int = 502):
        super().__init__(message)
        self.code = code
        self.status = status


def _broadcast(msg: dict) -> None:
    try:
        from .hub import hub
    except Exception:
        return
    try:
        hub.broadcast(msg)
    except Exception:
        pass


def _emit(d: dict, status_changed: bool = False) -> None:
    _broadcast({"type": "download", "download": dict(d)})
    if status_changed:
        _save()
        for fn in list(on_change):
            try:
                fn(d)
            except Exception:
                pass


def _save() -> None:
    keep = {}
    for did, d in _downloads.items():
        if d["status"] in (*ACTIVE, "paused", "error") and did in _specs:
            spec = {k: v for k, v in _specs[did].items() if not k.startswith("_")}
            keep[did] = {"download": d, "spec": spec}
    try:
        STATE_FILE.write_text(json.dumps(keep, indent=1), "utf-8")
    except OSError:
        pass


def _load() -> None:
    # unfinished downloads survive a restart as paused, their .part files resume
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        data = json.loads(STATE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return
    for did, ent in data.items():
        d, spec = ent.get("download"), ent.get("spec")
        if not d or not spec or Path(spec["dest"]).exists():
            continue
        part = _part(Path(spec["dest"]))
        d["received"] = part.stat().st_size if part.exists() else 0
        if d["status"] != "error":
            d["status"] = "paused"
        d["speed"] = 0.0
        d["eta"] = None
        _downloads[did] = d
        _specs[did] = spec


def startup() -> None:
    _load()


def list_downloads() -> list[dict]:
    _load()
    return [dict(d) for d in _downloads.values()]


def get(did: str) -> dict | None:
    d = _downloads.get(did)
    return dict(d) if d else None


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip().strip(".")
    return name or "model.safetensors"


def _part(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(MAX_CONCURRENT)
    return _sem


def free_space(path: Path) -> int | None:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def check_disk(dest: Path, need: int) -> None:
    free = free_space(dest.parent)
    if free is not None and need > 0 and free < need + DISK_MARGIN:
        raise DownloadError(f"not enough disk space: needs {_gb(need)}, {_gb(free)} free", "disk", 507)


def _gb(n: int) -> str:
    return f"{n / (1 << 30):.1f} GB" if n >= 1 << 30 else f"{n / (1 << 20):.0f} MB"


def _find(match) -> dict | None:
    for d in _downloads.values():
        if d["status"] in (*ACTIVE, "paused", "error") and match(d, _specs.get(d["id"]) or {}):
            return d
    return None


def _add(d: dict, spec: dict) -> dict:
    dest = Path(spec["dest"])
    if dest.exists():
        raise DownloadError(f"{dest.name} already exists", "exists", 409)
    part = _part(dest)
    check_disk(dest, d["total"] - (part.stat().st_size if part.exists() else 0))
    base = {"modelId": 0, "versionId": 0, "received": 0, "speed": 0.0, "eta": None, "status": "queued", "error": None, "errorCode": None, "assetId": None}
    d = {**base, **d}
    _downloads[d["id"]] = d
    _specs[d["id"]] = spec
    _emit(d, True)
    _launch(d["id"])
    return dict(d)


def _launch(did: str) -> None:
    _tasks[did] = asyncio.create_task(_run(did))


def _reuse(d: dict) -> dict:
    # starting a file that is already paused or failed resumes it
    if d["status"] in ("paused", "error"):
        resume(d["id"])
    return dict(d)


async def start(version_id: int, file_id: int | None = None, asset_id: str | None = None) -> dict:
    _load()
    v = await civitai.get_version_raw(version_id)
    mid = int(v.get("modelId") or (v.get("model") or {}).get("id") or 0)
    mtype = str((v.get("model") or {}).get("type") or "")
    if not mtype and mid:
        mtype = str((await civitai.get_model_raw(mid)).get("type") or "")
    kind_folder = TYPE_MAP.get(mtype.lower().replace(" ", ""))
    if not kind_folder:
        raise civitai.CivitaiError(f"unsupported model type: {mtype}", 400)
    files = v.get("files") or []
    f = None
    if file_id is not None:
        f = next((x for x in files if x.get("id") == file_id), None)
    if f is None:
        f = next((x for x in files if x.get("primary")), None)
    if f is None:
        f = next((x for x in files if x.get("type") == "Model"), files[0] if files else None)
    if f is None:
        raise civitai.CivitaiError("version has no files", 400)
    hit = _find(lambda d, s: d.get("source") == "civitai" and d["versionId"] == version_id and d.get("fileId") == f["id"])
    if hit:
        return _reuse(hit)
    kind, folder = kind_folder
    dest = Path(settings().downloadRoot) / folder / _safe_name(f.get("name") or f"{version_id}.safetensors")
    d = {
        "id": uuid.uuid4().hex[:10],
        "name": dest.name,
        "kind": kind,
        "modelId": mid,
        "versionId": version_id,
        "total": int(float(f.get("sizeKB") or 0) * 1024),
        "fileId": f["id"],
        "source": "civitai",
        "assetId": asset_id,
    }
    url = f.get("downloadUrl") or f"https://civitai.com/api/download/models/{version_id}"
    spec = {"url": url, "dest": str(dest), "auth": "civitai", "sidecar": {"type": "civitai", "versionId": version_id}, "_v": v}
    return _add(d, spec)


def _hf_dest(repo: str, path: str, kind: str, sub: str | None) -> Path:
    folder = Path(settings().downloadRoot) / KIND_FOLDER[kind]
    if kind == "detector":
        folder = folder / (sub if sub in ("bbox", "segm") else "bbox")
    return folder / _safe_name(hf.dest_name(repo, path))


def hf_installed(repo: str, path: str, kind: str, sub: str | None) -> bool:
    try:
        return _hf_dest(repo, path, kind, sub).exists()
    except KeyError:
        return False


async def start_hf(repo: str, path: str, kind: str, sub: str | None = None, size: int = 0, asset_id: str | None = None) -> dict:
    _load()
    if kind not in KIND_FOLDER:
        raise hf.HfError(f"unsupported model kind: {kind}", 400)
    hit = _find(lambda d, s: d.get("source") == "hf" and d.get("repo") == repo and d.get("file") == path)
    if hit:
        return _reuse(hit)
    dest = _hf_dest(repo, path, kind, sub)
    d = {"id": uuid.uuid4().hex[:10], "name": dest.name, "kind": kind, "total": int(size or 0), "source": "hf", "repo": repo, "file": path, "assetId": asset_id}
    spec = {"url": hf.file_url(repo, path), "dest": str(dest), "auth": "hf", "sidecar": {"type": "hf", "repo": repo, "path": path}}
    return _add(d, spec)


def start_url(url: str, dest: Path, kind: str, size: int = 0, auth: str | None = None, asset_id: str | None = None, name: str | None = None) -> dict:
    # plain file download, used for assets that live outside the model folders
    _load()
    hit = _find(lambda d, s: s.get("dest") == str(dest))
    if hit:
        return _reuse(hit)
    d = {"id": uuid.uuid4().hex[:10], "name": name or dest.name, "kind": kind, "total": int(size or 0), "source": "url", "assetId": asset_id}
    return _add(d, {"url": url, "dest": str(dest), "auth": auth, "sidecar": None})


def pause(did: str) -> bool:
    d = _downloads.get(did)
    t = _tasks.get(did)
    if d is None or d["status"] not in ACTIVE or not t or t.done():
        return False
    _pausing.add(did)
    t.cancel()
    return True


def resume(did: str) -> bool:
    d = _downloads.get(did)
    if d is None or d["status"] not in ("paused", "error") or did not in _specs:
        return False
    dest = Path(_specs[did]["dest"])
    part = _part(dest)
    have = part.stat().st_size if part.exists() else 0
    try:
        check_disk(dest, d["total"] - have)
    except DownloadError as e:
        _set_error(d, e)
        return True
    d.update(status="queued", error=None, errorCode=None, received=have, speed=0.0, eta=None)
    _emit(d, True)
    _launch(did)
    return True


def cancel(did: str) -> bool:
    d = _downloads.get(did)
    if d is None:
        return False
    t = _tasks.get(did)
    if t and not t.done():
        t.cancel()
        return True
    spec = _specs.pop(did, None)
    _downloads.pop(did, None)
    if spec and d["status"] in ("paused", "error"):
        _part(Path(spec["dest"])).unlink(missing_ok=True)
    _emit({**d, "status": "cancelled"}, True)
    return True


async def wait(did: str) -> None:
    t = _tasks.get(did)
    if t:
        try:
            await t
        except BaseException:
            pass


def _set_error(d: dict, e: Exception) -> None:
    if isinstance(e, DownloadError):
        d["error"], d["errorCode"] = str(e), e.code
    elif isinstance(e, OSError) and e.errno == errno.ENOSPC:
        d["error"], d["errorCode"] = "disk full", "disk"
    elif isinstance(e, (civitai.CivitaiError, hf.HfError)):
        d["error"], d["errorCode"] = str(e), "not_found" if e.status == 404 else "failed"
    elif isinstance(e, httpx.HTTPError):
        d["error"], d["errorCode"] = f"network error: {e or type(e).__name__}", "network"
    else:
        d["error"], d["errorCode"] = f"{type(e).__name__}: {e}", "failed"
    d["status"] = "error"
    d["speed"] = 0.0
    d["eta"] = None
    _emit(d, True)


async def _run(did: str) -> None:
    d = _downloads[did]
    spec = _specs[did]
    dest = Path(spec["dest"])
    try:
        async with _semaphore():
            d["status"] = "downloading"
            _emit(d, True)
            for attempt in range(RETRIES + 1):
                try:
                    await _fetch(d, spec, dest)
                    break
                except (httpx.TransportError, DownloadError) as e:
                    retry = isinstance(e, httpx.TransportError) or e.code == "incomplete"
                    if not retry or attempt == RETRIES:
                        raise
                    d["speed"] = 0.0
                    d["eta"] = None
                    _emit(d)
                    await asyncio.sleep(2 * 2**attempt)
            await _sidecar(d, spec, dest)
        d["status"] = "done"
        d["speed"] = 0.0
        d["eta"] = None
        d["received"] = d["total"] = max(d["total"], d["received"])
        _specs.pop(did, None)
        await asyncio.to_thread(models.rescan)
        _emit(d, True)
        _broadcast({"type": "models_changed"})
    except asyncio.CancelledError:
        d["speed"] = 0.0
        d["eta"] = None
        if did in _pausing:
            _pausing.discard(did)
            d["status"] = "paused"
        else:
            d["status"] = "cancelled"
            _part(dest).unlink(missing_ok=True)
            _specs.pop(did, None)
        _emit(d, True)
    except Exception as e:
        _set_error(d, e)


def _auth(auth: str | None) -> tuple[dict, str, str]:
    if auth == "civitai":
        code = "civitai_denied" if settings().civitaiToken else "civitai_token"
        msg = "civitai refused the file, check the token in settings" if settings().civitaiToken else "civitai needs a token for this file, add one in settings"
        return civitai.headers(), msg, code
    if auth == "hf":
        if settings().hfToken:
            return hf.headers(), "hugging face denied the file, accept the repo license on huggingface.co", "hf_gated"
        return hf.headers(), "this repo is gated, add a hugging face token in settings", "hf_token"
    return {"User-Agent": "somnia/0.1"}, "the server refused the file", "failed"


async def _fetch(d: dict, spec: dict, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = _part(dest)
    have = part.stat().st_size if part.exists() else 0
    hdrs, denied, code = _auth(spec.get("auth"))
    hdrs = dict(hdrs)
    if have:
        hdrs["Range"] = f"bytes={have}-"
    async with civitai.client().stream("GET", spec["url"], headers=hdrs, timeout=httpx.Timeout(30.0, read=60.0)) as r:
        if r.status_code in (401, 403):
            raise DownloadError(denied, code, 401)
        if r.status_code == 416:
            part.unlink(missing_ok=True)
            raise DownloadError("resume failed, retry to start over", "failed", 416)
        if r.status_code == 404:
            raise DownloadError("file not found at the source", "not_found", 404)
        if r.status_code >= 400:
            raise DownloadError(f"download failed with http {r.status_code}", "failed", 502)
        if "text/html" in r.headers.get("content-type", ""):
            raise DownloadError(denied, code, 401)
        mode = "ab"
        if r.status_code == 200 and have:
            have = 0
            mode = "wb"
        clen = int(r.headers.get("content-length") or 0)
        if clen:
            d["total"] = have + clen
        d["received"] = have
        last = time.monotonic()
        last_bytes = have
        speed = 0.0
        with open(part, mode) as out:
            async for chunk in r.aiter_bytes(1 << 20):
                out.write(chunk)
                d["received"] += len(chunk)
                now = time.monotonic()
                if now - last >= THROTTLE:
                    inst = (d["received"] - last_bytes) / (now - last)
                    speed = inst if speed == 0 else speed * 0.8 + inst * 0.2
                    d["speed"] = speed
                    d["eta"] = (d["total"] - d["received"]) / speed if speed > 0 and d["total"] > d["received"] else None
                    last, last_bytes = now, d["received"]
                    _emit(d)
    if d["total"] and part.stat().st_size < d["total"]:
        raise DownloadError("download incomplete, retry to resume", "incomplete", 502)
    part.replace(dest)


async def _sidecar(d: dict, spec: dict, dest: Path) -> None:
    sc = spec.get("sidecar") or {}
    if sc.get("type") == "hf":
        meta = {"repo": sc["repo"], "path": sc["path"], "url": f"{hf.BASE}/{sc['repo']}"}
        dest.with_name(dest.stem + ".hf.json").write_text(json.dumps(meta, indent=1), "utf-8")
    elif sc.get("type") == "civitai":
        v = spec.get("_v") or await civitai.get_version_raw(sc["versionId"])
        await _civitai_sidecars(d, v, dest)


async def _civitai_sidecars(d: dict, v: dict, dest: Path) -> None:
    stem = dest.with_suffix("")
    model = dict(v.get("model") or {})
    model["id"] = d["modelId"]
    try:
        mraw = await civitai.get_model_raw(d["modelId"])
        model = {k: x for k, x in mraw.items() if k != "modelVersions"}
    except Exception:
        pass
    ver = {k: x for k, x in v.items() if k != "model"}
    Path(str(stem) + ".civitai.json").write_text(json.dumps({"model": model, "version": ver}, indent=1), "utf-8")
    await civitai.save_preview(stem, v)
