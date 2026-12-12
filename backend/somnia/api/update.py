from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from .. import jobs, updater

router = APIRouter(prefix="/api/update", tags=["update"])


def startup() -> None:
    if updater.on_finish not in jobs.on_finish:
        jobs.on_finish.append(updater.on_finish)
    updater.startup()


@router.get("")
def status():
    return updater.status()


@router.post("/check")
async def check():
    return await asyncio.to_thread(updater.check)


@router.post("/apply")
async def apply():
    try:
        return await asyncio.to_thread(updater.apply)
    except ValueError as e:
        raise HTTPException(409, str(e))
