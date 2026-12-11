from __future__ import annotations

import json

from fastapi import APIRouter, Body
from fastapi.responses import StreamingResponse

from .. import prompt_agent

router = APIRouter(prefix="/api/prompt-helper", tags=["prompt-helper"])


@router.post("")
def rewrite(body: dict = Body(...)) -> StreamingResponse:
    mode = body.get("mode") if body.get("mode") in prompt_agent.MODES else "extend"
    keep = [str(k) for k in body.get("keep") or [] if str(k).strip()][:20]

    def dim(k: str) -> int:
        try:
            return max(0, min(int(body.get(k) or 0), 16384))
        except (TypeError, ValueError):
            return 0

    def events():
        for ev in prompt_agent.run(
            mode,
            str(body.get("prompt") or "")[:4000],
            str(body.get("instruction") or "")[:1000],
            keep,
            str(body.get("context") or "")[:2000],
            dim("width"),
            dim("height"),
        ):
            yield json.dumps(ev) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"cache-control": "no-store"})
