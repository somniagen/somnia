from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from .. import jobs
from ..hub import hub

router = APIRouter(prefix="/api")


@router.get("/state")
def state() -> dict:
    s = hub.snapshot()
    s.pop("type", None)
    return s


@router.post("/jobs")
def create(body: dict = Body(...)) -> dict:
    if not isinstance(body.get("params"), dict):
        raise HTTPException(400, "params required")
    if not body["params"].get("model"):
        from .. import assets, models

        if not models.list_models("checkpoint"):
            raise assets.http_error(assets.Missing("no base model installed", assets.BASE))
    return {"ids": jobs.submit(body["params"], body.get("count", 1), repeat=bool(body.get("repeat")))}


@router.post("/jobs/reorder")
def reorder(body: dict = Body(...)) -> list[dict]:
    return jobs.reorder(body.get("ids", []))


@router.post("/jobs/pause")
def pause(body: dict = Body(...)) -> dict:
    return {"paused": jobs.set_paused(bool(body.get("paused", True)))}


@router.post("/jobs/clear")
def clear() -> dict:
    jobs.clear()
    return {}


@router.post("/jobs/stop-repeat")
def stop_repeat() -> dict:
    jobs.stop_repeat()
    return {}


@router.delete("/jobs/{jid}")
def cancel(jid: str) -> dict:
    if not jobs.cancel(jid):
        raise HTTPException(404, "no such job")
    return {}


@router.get("/presets")
def presets() -> dict:
    from .. import presets as p

    return p.presets()
