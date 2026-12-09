from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from .. import store

router = APIRouter(prefix="/api")


@router.get("/configs")
def list_configs() -> list[dict]:
    return store.list_configs()


@router.post("/configs")
def create(body: dict = Body(...)) -> dict:
    return store.create_config(body)


@router.put("/configs/{cid}")
def update(cid: str, body: dict = Body(...)) -> dict:
    c = store.update_config(cid, body)
    if c is None:
        raise HTTPException(404, "not found")
    return c


@router.delete("/configs/{cid}")
def delete(cid: str) -> dict:
    store.delete_config(cid)
    return {}
