from __future__ import annotations

import base64
import copy
import gc
import io
import json
import random
import threading
import time
import uuid
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from . import config, presets, store
from .engine.base import Cancelled, RunContext, set_probe
from .hub import hub

_cond = threading.Condition()
_jobs: list[dict] = []
_cancel: set[str] = set()
_worker: threading.Thread | None = None
_paused = False
# repeating jobs: job id -> params the next copy is queued from
_repeat: dict[str, dict] = {}
# called with the finished job dict (done, error or cancelled) from the worker thread
on_finish: list = []
# called with params before jobs are queued, may return replacement params (plugins)
on_submit: list = []


def queue_list() -> list[dict]:
    with _cond:
        return copy.deepcopy(_jobs)


def paused() -> bool:
    return _paused


def _broadcast_queue() -> None:
    hub.broadcast({"type": "queue", "queue": queue_list(), "paused": _paused})


def set_paused(value: bool) -> bool:
    global _paused
    with _cond:
        _paused = bool(value)
        _cond.notify_all()
    _broadcast_queue()
    return _paused


def _rand() -> int:
    return random.randint(0, 2**32 - 1)


def _seeds(params: dict, count: int) -> list[tuple[int, int | None]]:
    # with a variation the main seed stays put and the variation seed advances instead
    base = int(params.get("seed", -1))
    var = params.get("variation") or {}
    if var.get("enabled") and float(var.get("strength") or 0) > 0:
        main = _rand() if base == -1 else base
        vb = int(var.get("seed", -1))
        return [(main, _rand() if vb == -1 else vb + i) for i in range(count)]
    return [(_rand() if base == -1 else base + i, None) for i in range(count)]


def submit(params: dict, count: int = 1, meta: list[dict] | None = None, repeat: bool = False) -> list[str]:
    # meta, when given, is one dict per job merged into the job record (e.g. grid cells)
    for fn in list(on_submit):
        try:
            params = fn(params) or params
        except Exception as e:
            print(f"[somnia] submit hook failed: {e}")
    params = presets.complete(params)
    count = 1 if repeat else len(meta) if meta else max(1, int(count))
    seeds = _seeds(params, 1 if meta else count) * (count if meta else 1)
    ids = []
    with _cond:
        for i in range(count):
            p = copy.deepcopy(params)
            p["seed"], vs = seeds[i]
            if vs is not None:
                p["variation"] = dict(p["variation"], seed=vs)
            jid = uuid.uuid4().hex[:12]
            ids.append(jid)
            job = {
                "id": jid,
                "params": p,
                "status": "queued",
                "createdAt": store.now_ms(),
                "startedAt": None,
                "finishedAt": None,
                "images": [],
                "error": None,
            }
            if meta:
                extra = copy.deepcopy(meta[i])
                job["params"] = _merge(p, extra.pop("patch", {}))
                job.update(extra)
            if repeat:
                job["repeat"] = True
                _repeat[jid] = _advance(params)
            _jobs.append(job)
        _cond.notify_all()
    _broadcast_queue()
    return ids


def _advance(params: dict) -> dict:
    # locked seeds step forward for each repeat, random ones stay random
    p = copy.deepcopy(params)
    var = p.get("variation") or {}
    if var.get("enabled") and float(var.get("strength") or 0) > 0:
        if int(var.get("seed", -1)) >= 0:
            p["variation"] = dict(var, seed=int(var["seed"]) + 1)
    elif int(p.get("seed", -1)) >= 0:
        p["seed"] = int(p["seed"]) + 1
    return p


def _merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def cancel_where(pred) -> int:
    n = 0
    with _cond:
        for j in list(_jobs):
            if not pred(j):
                continue
            n += 1
            if j["status"] == "running":
                _cancel.add(j["id"])
            else:
                _jobs.remove(j)
                _repeat.pop(j["id"], None)
    if n:
        _broadcast_queue()
    return n


def cancel(jid: str) -> bool:
    with _cond:
        for j in _jobs:
            if j["id"] == jid:
                if j["status"] == "running":
                    _cancel.add(jid)
                else:
                    _jobs.remove(j)
                    _repeat.pop(jid, None)
                break
        else:
            return False
    _broadcast_queue()
    return True


def stop_repeat() -> None:
    # the running copy still finishes, it just stops queueing new ones
    with _cond:
        _repeat.clear()
        for j in _jobs:
            j.pop("repeat", None)
    _broadcast_queue()


def reorder(ids: list[str]) -> list[dict]:
    with _cond:
        running = [j for j in _jobs if j["status"] == "running"]
        queued = {j["id"]: j for j in _jobs if j["status"] == "queued"}
        ordered = [queued.pop(i) for i in ids if i in queued]
        ordered += list(queued.values())
        _jobs[:] = running + ordered
    _broadcast_queue()
    return queue_list()


def clear() -> None:
    with _cond:
        _jobs[:] = [j for j in _jobs if j["status"] == "running"]
        for k in [k for k in _repeat if not any(j["id"] == k for j in _jobs)]:
            del _repeat[k]
    _broadcast_queue()


def start() -> None:
    global _worker
    if _worker and _worker.is_alive():
        return
    _worker = threading.Thread(target=_loop, name="somnia-worker", daemon=True)
    _worker.start()


def _loop() -> None:
    while True:
        with _cond:
            job = None if _paused else next((j for j in _jobs if j["status"] == "queued"), None)
            while job is None:
                _cond.wait()
                job = None if _paused else next((j for j in _jobs if j["status"] == "queued"), None)
            job["status"] = "running"
            job["startedAt"] = store.now_ms()
        _broadcast_queue()
        stop = threading.Event()
        threading.Thread(target=_stats_loop, args=(job["id"], stop), name="somnia-stats", daemon=True).start()
        try:
            _run_job(job)
        except Exception as e:
            _fail(job, e)
        finally:
            stop.set()
            nxt = _repeat.pop(job["id"], None)
            if nxt is not None and job["status"] == "done":
                submit(nxt, repeat=True)
            with _cond:
                if job in _jobs:
                    _jobs.remove(job)
                _cancel.discard(job["id"])
                drained = not any(j["status"] == "queued" for j in _jobs)
            _broadcast_queue()
            for fn in list(on_finish):
                try:
                    fn(job, drained)
                except Exception as e:
                    print(f"[somnia] finish hook failed: {e}")


def _stats_loop(job_id: str, stop: threading.Event) -> None:
    # gpu / memory stats for the status line, once a second while a job runs
    from . import stats

    while True:
        try:
            hub.broadcast({"type": "stats", "jobId": job_id, **stats.sample()})
        except Exception:
            pass
        if stop.wait(1.0):
            return


# phases that report denoising steps, the ones a time per step means something for
_STEP_PHASES = {"sample", "second", "detail", "refine"}


def _fail(job: dict, e: Exception) -> None:
    job["finishedAt"] = store.now_ms()
    if isinstance(e, Cancelled):
        job["status"] = "cancelled"
        hub.broadcast({"type": "done", "job": copy.deepcopy(job)})
        return
    msg = str(e) or type(e).__name__
    if "out of memory" in msg.lower() or type(e).__name__ == "OutOfMemoryError":
        msg = "out of memory: " + msg
        try:
            from .engine import device

            gc.collect()
            device.empty_cache()
        except Exception:
            pass
    job["status"] = "error"
    job["error"] = msg
    ev = {"type": "error", "jobId": job["id"], "message": msg}
    from .assets import Missing

    if isinstance(e, Missing):
        ev["assets"] = e.ids
    hub.broadcast(ev)


def _data_url(img: Image.Image, size: int = 512) -> str:
    im = img.convert("RGB")
    im.thumbnail((size, size))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _weights(p: dict) -> list[tuple[str, float]]:
    w: list[tuple[str, float]] = [("sample", 1.0)]
    if (p.get("secondPass") or {}).get("enabled"):
        w.append(("second", 0.5))
    n = sum(1 for d in (p.get("detailers") or []) if d.get("enabled"))
    if n:
        w.append(("detail", 0.2 * n))
    if (p.get("upscale") or {}).get("enabled"):
        w.append(("upscale", 0.2))
        if ((p.get("upscale") or {}).get("tiled") or {}).get("enabled"):
            w.append(("refine", 0.8))
    return w


def _run_job(job: dict) -> None:
    from . import bgremove, models
    from .engine import pipeline

    # a cached cutout session would hold vram the generation needs
    bgremove.release()
    p = job["params"]
    weights = _weights(p)
    total_w = sum(w for _, w in weights)
    t0 = time.monotonic()
    state = {"overall": 0.0}

    def overall(phase: str, step: int, total: int) -> float:
        frac = step / total if total else 0.0
        done = 0.0
        for name, w in weights:
            if name == phase:
                v = (done + w * frac) / total_w
                state["overall"] = max(state["overall"], min(v, 0.99))
                return state["overall"]
            done += w
        if phase == "save":
            state["overall"] = 0.99
        return state["overall"]

    def progress(
        phase: str, step: int, total: int, preview: Image.Image | None = None, label: str | None = None, region: dict | None = None
    ) -> None:
        o = overall(phase, step, total)
        now = time.monotonic()
        el = now - t0
        eta = round(el / o * (1 - o), 1) if o > 0.03 else None
        lp, ls, lt = state.get("last", (None, -1, now))
        if phase in _STEP_PHASES:
            if phase != lp:
                # a new phase runs at its own size and step cost
                state["stepSec"] = None
            elif step == ls + 1:
                dt = now - lt
                prev = state.get("stepSec")
                state["stepSec"] = dt if prev is None else prev * 0.6 + dt * 0.4
        state["last"] = (phase, step, now)
        sps = state.get("stepSec")
        hub.broadcast(
            {
                "type": "progress",
                "jobId": job["id"],
                "phase": phase,
                "step": step,
                "total": total,
                "overall": round(o, 4),
                "etaSec": eta,
                "stepSec": round(sps, 3) if sps is not None and phase in _STEP_PHASES else None,
                "preview": _data_url(preview, 1024 if region else 512) if preview is not None else None,
                "label": label,
                "region": region,
            }
        )

    ctx = RunContext(
        progress=progress,
        is_cancelled=lambda: job["id"] in _cancel,
        resolve=models.resolve,
        preview_every=config.settings().previewEvery,
        wants_preview=lambda: bool(hub.clients),
    )
    set_probe(ctx.is_cancelled)
    try:
        images = pipeline.run(copy.deepcopy(p), ctx)
    finally:
        set_probe(None)
    ctx.check()
    progress("save", 1, 1, None)
    took = store.now_ms() - (job.get("startedAt") or store.now_ms())
    items = [_save_image(img, p, i, took) for i, img in enumerate(images)]
    job["images"] = items
    job["status"] = "done"
    job["finishedAt"] = store.now_ms()
    hub.broadcast({"type": "done", "job": copy.deepcopy(job)})


def a1111_text(p: dict, seed: int) -> str:
    loras = "".join(f"<lora:{l['id']}:{l['weight']}>" for l in p.get("loras") or [])
    prompt = (p.get("prompt") or "") + (" " + loras if loras else "")
    kv = [
        ("Steps", p.get("steps")),
        ("Sampler", p.get("sampler")),
        ("Schedule type", p.get("scheduler")),
        ("CFG scale", p.get("cfg")),
        ("Seed", seed),
        ("Size", f"{p.get('width')}x{p.get('height')}"),
        ("Model", p.get("model")),
        ("VAE", p.get("vae")),
        ("Text encoder", p.get("textEncoder")),
        ("Clip skip", p.get("clipSkip")),
        ("Model family", p.get("family") if p.get("family") not in (None, "illustrious") else None),
    ]
    if p.get("rng") in ("gpu", "cpu"):
        kv.append(("RNG", p["rng"].upper()))
        if p.get("ensd"):
            kv.append(("ENSD", p["ensd"]))
    var = p.get("variation") or {}
    if var.get("enabled") and var.get("strength"):
        kv += [("Variation seed", var.get("seed")), ("Variation seed strength", var.get("strength"))]
    pag = p.get("pag") or {}
    if pag.get("enabled"):
        kv.append(("PAG scale", pag.get("scale")))
    if p.get("cfgRescale"):
        kv.append(("CFG rescale", p.get("cfgRescale")))
    if p.get("stepCache"):
        kv.append(("Step cache", p.get("stepCache")))
    if p.get("cfgCache"):
        kv.append(("Guidance cache", p.get("cfgCache")))
    if p.get("guidanceInterval"):
        kv.append(("Guidance interval", "True"))
    nag = p.get("nag") or {}
    if nag.get("enabled"):
        kv.append(("NAG scale", nag.get("scale")))
    if p.get("freeu"):
        kv.append(("FreeU", "True"))
    if p.get("apg"):
        kv.append(("APG", "True"))
    det = p.get("detail") or {}
    if det.get("enabled"):
        kv.append(("Detail daemon", det.get("amount")))
    if p.get("layerSkip"):
        kv.append(("Layer skip", "True"))
    if p.get("vae2x"):
        kv.append(("VAE 2x", "True"))
    sp = p.get("secondPass") or {}
    if sp.get("enabled"):
        kv += [("Hires upscale", sp.get("scale")), ("Hires steps", sp.get("steps")), ("Hires upscaler", sp.get("upscaler") or "latent"), ("Denoising strength", sp.get("denoise"))]
        kv += [("Hires checkpoint", sp.get("model")), ("Hires sampler", sp.get("sampler")), ("Hires schedule type", sp.get("scheduler")), ("Hires CFG Scale", sp.get("cfg"))]
        if sp.get("prompt"):
            kv.append(("Hires prompt", json.dumps(sp["prompt"])))
        if sp.get("loras"):
            kv.append(("Hires loras", json.dumps("; ".join(f"{l.get('id')}={l.get('weight')}" for l in sp["loras"]))))
    up = p.get("upscale") or {}
    if up.get("enabled"):
        kv += [("Upscale", up.get("scale")), ("Upscaler", up.get("upscaler"))]
    dets = [d for d in p.get("detailers") or [] if d.get("enabled")]
    if dets:
        kv.append(("Detailers", len(dets)))
    params = ", ".join(f"{k}: {v}" for k, v in kv if v is not None and v != "")
    return f"{prompt}\nNegative prompt: {p.get('negative', '')}\n{params}"


def runtime_info(family: str | None) -> dict:
    # global settings that change the pixels, recorded with every image (reuse ignores them)
    from .engine import device, optim

    out = {"device": device.name()}
    if device.is_cuda():
        out["nvidiaOptimizations"] = optim.enabled()
    if family == "anima" and device.is_mps():
        out["mlx"] = optim.use_mlx()
    return out


def _save_image(img: Image.Image, p: dict, idx: int, took: int | None = None) -> dict:
    out = Path(config.settings().outputDir)
    thumbs = out / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    seed = int(p["seed"]) + idx
    saved = copy.deepcopy(p)
    saved["seed"] = seed
    saved["runtime"] = runtime_info(saved.get("family"))
    stack = saved.pop("stackId", None)
    stem = time.strftime("%Y%m%d-%H%M%S") + f"-{seed}-{uuid.uuid4().hex[:4]}"
    name = stem + ".png"
    info = PngInfo()
    info.add_text("somnia", json.dumps(saved))
    info.add_text("parameters", a1111_text(saved, seed))
    img.save(out / name, "PNG", pnginfo=info)
    th = img.convert("RGB")
    th.thumbnail((384, 384))
    th.save(thumbs / (stem + ".webp"), "WEBP", quality=80)
    item = {
        "id": stem,
        "url": f"/outputs/{name}",
        "thumbUrl": f"/outputs/thumbs/{stem}.webp",
        "width": img.width,
        "height": img.height,
        "seed": seed,
        "createdAt": store.now_ms(),
        # wall time of the whole job (model load to decode), kept in the gallery only, not in the png
        "genMs": took,
        "params": saved,
        "stackId": stack,
    }
    store.add_gallery(item)
    return item
