from __future__ import annotations

import json
import random

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import StreamingResponse

from .. import prompt_agent, store

router = APIRouter(prefix="/api/prompt-helper", tags=["prompt-helper"])


def _styles() -> list[dict]:
    return [{**s, "builtin": True} for s in prompt_agent.STYLES] + [{**s, "builtin": False} for s in store.list_styles()]


def _style(sid: str) -> dict | None:
    if not sid:
        return None
    styles = _styles()
    if sid == "random":
        return random.choice(styles) if styles else None
    return next((s for s in styles if s["id"] == sid), None)


@router.get("/styles")
def list_styles() -> list[dict]:
    return _styles()


@router.post("/styles")
def create_style(body: dict = Body(...)) -> dict:
    return {**(store.save_style(body) or {}), "builtin": False}


@router.put("/styles/{sid}")
def update_style(sid: str, body: dict = Body(...)) -> dict:
    s = store.save_style(body, sid)
    if s is None:
        raise HTTPException(404, "not found")
    return {**s, "builtin": False}


@router.delete("/styles/{sid}")
def delete_style(sid: str) -> dict:
    store.delete_style(sid)
    return {}


@router.post("")
def rewrite(body: dict = Body(...)) -> StreamingResponse:
    mode = body.get("mode") if body.get("mode") in prompt_agent.MODES else "extend"
    keep = [str(k) for k in body.get("keep") or [] if str(k).strip()][:20]
    style = _style(str(body.get("style") or ""))

    def dim(k: str) -> int:
        try:
            return max(0, min(int(body.get(k) or 0), 16384))
        except (TypeError, ValueError):
            return 0

    def events():
        if style:
            yield json.dumps({"type": "style", "id": style["id"], "name": style["name"]}) + "\n"
        for ev in prompt_agent.run(
            mode,
            str(body.get("prompt") or "")[:4000],
            str(body.get("instruction") or "")[:1000],
            keep,
            str(body.get("context") or "")[:2000],
            dim("width"),
            dim("height"),
            prompt_agent.expand(style["text"]) if style else "",
        ):
            yield json.dumps(ev) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"cache-control": "no-store"})
