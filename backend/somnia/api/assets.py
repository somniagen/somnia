from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import assets

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("")
async def report():
    return await asyncio.to_thread(assets.report)


class Ids(BaseModel):
    ids: list[str]


class SkipReq(Ids):
    skipped: bool = True


def _check(ids: list[str]) -> None:
    bad = [i for i in ids if i not in assets.BY_ID]
    if bad:
        raise HTTPException(404, f"unknown asset: {', '.join(bad)}")


@router.post("/download")
async def download(req: Ids):
    _check(req.ids)
    return await assets.download(req.ids)


@router.post("/skip")
async def skip(req: SkipReq):
    _check(req.ids)
    assets.set_skipped(req.ids, req.skipped)
    out = await asyncio.to_thread(assets.report)
    assets.notify()
    return out
