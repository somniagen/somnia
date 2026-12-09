from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import models
from .config import settings

BASE = "https://civitai.com/api/v1"
TTL = 120.0

_client: httpx.AsyncClient | None = None
_cache: dict[str, tuple[float, Any]] = {}


class CivitaiError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def headers() -> dict[str, str]:
    h = {"User-Agent": "somnia/0.1"}
    tok = settings().civitaiToken
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=True)
    return _client


async def _get(path: str, params: dict | None = None, ttl: float = TTL) -> Any:
    params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    key = path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params)) + "|" + ("t" if settings().civitaiToken else "")
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        r = await client().get(BASE + path, params=params, headers=headers())
    except httpx.HTTPError as e:
        raise CivitaiError(f"civitai unreachable: {e}") from e
    if r.status_code == 404:
        raise CivitaiError("not found on civitai", 404)
    if r.status_code in (401, 403):
        raise CivitaiError("civitai rejected the request, set a civitai token in settings", r.status_code)
    if r.status_code >= 400:
        raise CivitaiError(f"civitai error {r.status_code}", 502)
    data = r.json()
    if len(_cache) > 200:
        for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
            _cache.pop(k, None)
    _cache[key] = (now, data)
    return data


def image_url(url: str, width: int | None = None) -> str:
    if not width or "image.civitai.com" not in url:
        return url
    if re.search(r"/(width|original)=[^/]+/", url):
        return re.sub(r"/(width|original)=[^/]+/", f"/width={width}/", url, count=1)
    return url


def map_image(i: dict) -> dict:
    meta = i.get("meta")
    # some responses nest the generation data one level deeper
    if isinstance(meta, dict) and isinstance(meta.get("meta"), dict) and "prompt" not in meta:
        meta = meta["meta"]
    url = i.get("url") or ""
    typ = i.get("type") or ("video" if url.endswith((".mp4", ".webm")) else "image")
    nl = i.get("nsfwLevel", 0)
    if not isinstance(nl, int):
        nl = {"None": 1, "Soft": 2, "Mature": 4, "X": 8}.get(str(nl), 0)
    return {
        "id": int(i.get("id") or 0),
        "url": url,
        "thumb": image_url(url, 450) if typ == "image" else url,
        "width": int(i.get("width") or 0),
        "height": int(i.get("height") or 0),
        "nsfwLevel": nl,
        "type": "video" if typ == "video" else "image",
        "meta": meta if isinstance(meta, dict) and meta else None,
        "username": i.get("username") or None,
        "reactions": sum(int(v or 0) for k, v in (i.get("stats") or {}).items() if k.endswith("Count") and k not in ("commentCount", "dislikeCount")),
    }


def map_file(f: dict) -> dict:
    md = f.get("metadata") or {}
    return {
        "id": int(f["id"]),
        "name": f.get("name") or "",
        "sizeKB": float(f.get("sizeKB") or 0),
        "type": f.get("type") or "",
        "primary": bool(f.get("primary")),
        "format": md.get("format"),
        "fp": md.get("fp"),
    }


def map_version(v: dict, installed: dict[int, str]) -> dict:
    return {
        "id": int(v["id"]),
        "name": v.get("name") or "",
        "baseModel": v.get("baseModel") or "",
        "createdAt": v.get("createdAt") or "",
        "trainedWords": [str(w) for w in (v.get("trainedWords") or [])],
        "files": [map_file(f) for f in (v.get("files") or []) if "id" in f],
        "images": [map_image(i) for i in (v.get("images") or [])],
        "downloadCount": int((v.get("stats") or {}).get("downloadCount") or 0),
        "description": v.get("description"),
        "installed": installed.get(int(v["id"])),
    }


def map_model(m: dict, installed: dict[int, str] | None = None) -> dict:
    installed = installed if installed is not None else models.installed_by_version()
    st = m.get("stats") or {}
    cr = m.get("creator")
    return {
        "id": int(m["id"]),
        "name": m.get("name") or "",
        "type": m.get("type") or "",
        "nsfw": bool(m.get("nsfw")),
        "creator": {"username": cr.get("username") or "", "image": cr.get("image")} if isinstance(cr, dict) else None,
        "tags": [t if isinstance(t, str) else str(t.get("name", "")) for t in (m.get("tags") or [])],
        "description": m.get("description"),
        "stats": {
            "downloadCount": int(st.get("downloadCount") or 0),
            "thumbsUpCount": int(st.get("thumbsUpCount") or st.get("rating") or 0),
            "favoriteCount": int(st.get("favoriteCount") or 0),
            "commentCount": int(st.get("commentCount") or 0),
        },
        "versions": [map_version(v, installed) for v in (m.get("modelVersions") or []) if "id" in v],
    }


def _next_cursor(meta: dict | None) -> str | None:
    meta = meta or {}
    if meta.get("nextCursor"):
        return str(meta["nextCursor"])
    np = meta.get("nextPage")
    if np:
        m = re.search(r"[?&]page=(\d+)", np)
        if m:
            return "page:" + m.group(1)
    return None


async def search(q: dict) -> dict:
    cursor = q.get("cursor")
    relevance = (q.get("sort") or "Relevance") == "Relevance"
    params: dict[str, Any] = {
        "limit": q.get("limit") or 24,
        "query": q.get("query"),
        "types": q.get("types"),
        # civitai has no relevance sort: popular first, then each page is re-ranked by how well it matches
        "sort": "Most Downloaded" if relevance else q.get("sort"),
        "period": q.get("period"),
        "baseModels": q.get("baseModels"),
    }
    nsfw = q.get("nsfw")
    if nsfw is not None:
        params["nsfw"] = "true" if nsfw else "false"
    if cursor:
        if cursor.startswith("page:"):
            params["page"] = cursor[5:]
        else:
            params["cursor"] = cursor
    if params["query"] and params["baseModels"]:
        pass
    data = await _get("/models", params)
    installed = models.installed_by_version()
    items = [map_model(m, installed) for m in data.get("items", []) if m.get("modelVersions")]
    if relevance and params["query"]:
        items.sort(key=lambda m: -_relevance(m, str(params["query"])))
    return {
        "items": items,
        "nextCursor": _next_cursor(data.get("metadata")),
    }


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


def _relevance(m: dict, query: str) -> float:
    import math

    want = _words(query)
    if not want:
        return 0.0
    name = " ".join(_words(m["name"]))
    names = set(_words(m["name"]))
    extra = set(_words(" ".join(m.get("tags") or []) + " " + " ".join(w for v in m["versions"][:1] for w in v.get("trainedWords") or [])))
    q = " ".join(want)
    score = 0.0
    if name == q:
        score += 6
    elif name.startswith(q):
        score += 4
    elif q in name:
        score += 3
    score += 2 * sum(w in names for w in want) / len(want)
    score += sum(w in extra for w in want) / len(want)
    return score + math.log10(1 + m["stats"]["downloadCount"]) / 3


async def get_model(model_id: int) -> dict:
    data = await _get(f"/models/{model_id}", ttl=60)
    return map_model(data)


async def get_images(version_id: int, cursor: str | None = None, limit: int = 24, nsfw: bool | None = None) -> dict:
    if nsfw is None:
        nsfw = settings().showNsfw
    params: dict[str, Any] = {
        "modelVersionId": version_id,
        "limit": limit,
        "sort": "Most Reactions",
        "cursor": cursor,
    }
    params["nsfw"] = "X" if nsfw else "None"
    # civitai only returns generation data when asked
    params["withMeta"] = "true"
    data = await _get("/images", params)
    return {
        "items": [map_image(i) for i in data.get("items", [])],
        "nextCursor": _next_cursor(data.get("metadata")),
    }


async def by_hash(sha256: str) -> dict | None:
    try:
        return await _get(f"/model-versions/by-hash/{sha256}", ttl=3600)
    except CivitaiError as e:
        if e.status == 404:
            return None
        raise


async def get_version_raw(version_id: int) -> dict:
    return await _get(f"/model-versions/{version_id}", ttl=60)


async def get_model_raw(model_id: int) -> dict:
    return await _get(f"/models/{model_id}", ttl=60)


def _pick_image(images: list[dict], nsfw: bool) -> dict | None:
    ok = [i for i in images if i.get("type", "image") == "image" and i.get("url")]
    safe = [i for i in ok if map_image(i)["nsfwLevel"] <= 1]
    return (safe or (ok if nsfw else []) or [None])[0]


async def save_preview(stem: Path, version: dict) -> None:
    # first safe example image as <stem>.preview.*, skipped when a preview exists
    if any(Path(str(stem) + e).exists() for e in models.PREVIEW_EXTS[:4]):
        return
    img = _pick_image(version.get("images") or [], settings().showNsfw)
    if not img:
        return
    try:
        r = await client().get(image_url(img["url"], 512), headers={"User-Agent": "somnia/0.1"})
    except httpx.HTTPError:
        return
    if r.status_code != 200:
        return
    ct = r.headers.get("content-type", "")
    ext = ".preview.webp" if "webp" in ct else ".preview.png" if "png" in ct else ".preview.jpeg"
    Path(str(stem) + ext).write_bytes(r.content)


_KEYS = {"steps": "Steps", "sampler": "Sampler", "cfgScale": "CFG scale", "seed": "Seed", "clipSkip": "Clip skip", "scheduler": "Schedule type"}
_KINDS = {"lora": "lora", "locon": "lora", "lycoris": "lora", "dora": "lora", "model": "checkpoint", "checkpoint": "checkpoint",
          "embed": "embedding", "embedding": "embedding", "textualinversion": "embedding"}


async def _version_info(version_id: int | None, hash_: str | None) -> dict | None:
    try:
        if version_id:
            return await get_version_raw(version_id)
        if hash_:
            return await by_hash(hash_)
    except CivitaiError:
        return None
    return None


async def example_params(meta: dict, width: int = 0, height: int = 0) -> dict:
    # civitai example generation data to GenParams, plus every resource it used and how it maps locally
    from . import gallery

    params = None
    comfy = meta.get("comfy")
    if isinstance(comfy, str):
        try:
            g = json.loads(comfy)
            graph = g.get("prompt") if isinstance(g.get("prompt"), dict) else None
            if graph is None and isinstance(g.get("workflow"), dict):
                graph = gallery._workflow_to_prompt(g["workflow"])
            params = gallery.parse_comfy(graph) if graph else None
        except (ValueError, TypeError, KeyError, AttributeError):
            params = None
    if params is None:
        kv = {str(k): str(v) for k, v in meta.items() if not isinstance(v, (dict, list)) and v is not None}
        for src, dst in _KEYS.items():
            if src in meta and meta[src] is not None:
                kv[dst] = str(meta[src])
        if "Size" not in kv:
            w, h = meta.get("width"), meta.get("height")
            if w and h:
                kv["Size"] = f"{w}x{h}"
            elif width and height:
                up = float(kv.get("Hires upscale") or 1) or 1
                kv["Size"] = f"{round(width / up / 8) * 8}x{round(height / up / 8) * 8}"
        kv.setdefault("Steps", str(meta.get("steps") or 20))
        params = gallery.params_from_a1111(str(meta.get("prompt") or ""), str(meta.get("negativePrompt") or ""), kv)

    # every resource the example names, merged by version id or name
    raw: list[dict] = []
    for r in meta.get("civitaiResources") or []:
        if isinstance(r, dict) and r.get("modelVersionId"):
            raw.append({"kind": _KINDS.get(str(r.get("type") or "").lower(), str(r.get("type") or "").lower()),
                        "versionId": int(r["modelVersionId"]), "weight": r.get("weight"), "versionName": r.get("modelVersionName")})
    for r in meta.get("resources") or []:
        if isinstance(r, dict) and r.get("name"):
            raw.append({"kind": _KINDS.get(str(r.get("type") or "").lower(), str(r.get("type") or "").lower()),
                        "name": str(r["name"]), "hash": r.get("hash"), "weight": r.get("weight")})
    hashes = meta.get("hashes") if isinstance(meta.get("hashes"), dict) else {}
    if meta.get("Model") and not any(r["kind"] == "checkpoint" for r in raw):
        raw.append({"kind": "checkpoint", "name": str(meta["Model"]), "hash": meta.get("Model hash") or hashes.get("model")})
    # forge "TI" and a1111 "embed:" hashes name the textual inversions in the prompts
    ti = meta.get("TI") if isinstance(meta.get("TI"), dict) else {}
    for name, h in [*ti.items(), *((k[6:], v) for k, v in hashes.items() if k.startswith("embed:"))]:
        raw.append({"kind": "embedding", "name": str(name), "hash": h or None})
    for m in re.finditer(r"<lora:([^:>]+)(?::([-\d.]+))?[^>]*>", str(meta.get("prompt") or "")):
        raw.append({"kind": "lora", "name": m.group(1), "weight": gallery._num(m.group(2) or 1), "hash": hashes.get("lora:" + m.group(1))})

    local = models.list_models()
    by_version = models.installed_by_version()
    by_model: dict[int, list[dict]] = {}
    for m in local:
        c = m.get("civitai") or {}
        if c.get("modelId"):
            by_model.setdefault(int(c["modelId"]), []).append(m)
    out: list[dict] = []
    for r in raw:
        if r["kind"] not in ("lora", "checkpoint", "embedding"):
            continue
        dup = next((o for o in out if o["kind"] == r["kind"] and (
            (r.get("versionId") and o.get("versionId") == r["versionId"])
            or (r.get("name") and gallery._stem(o.get("name") or "") == gallery._stem(r["name"]))
            or (r.get("hash") and o.get("hash") and o["hash"].lower() == str(r["hash"]).lower()))), None)
        if dup:
            for k, v in r.items():
                if v is not None and dup.get(k) is None:
                    dup[k] = v
            continue
        out.append(dict(r))

    async def resolve(r: dict) -> None:
        lid = by_version.get(r["versionId"]) if r.get("versionId") else None
        if not lid and r.get("name"):
            m = gallery._local_model(r["name"], r["kind"])
            lid = m["id"] if m else None
        v = None
        if not lid or not r.get("modelId"):
            v = await _version_info(r.get("versionId"), r.get("hash"))
        if v:
            r["versionId"] = r.get("versionId") or int(v["id"])
            r["modelId"] = int(v.get("modelId") or 0) or None
            r["versionName"] = r.get("versionName") or v.get("name")
            r["modelName"] = (v.get("model") or {}).get("name")
            r["baseModel"] = v.get("baseModel")
            lid = lid or by_version.get(int(v["id"]))
        r["local"] = lid
        r["substitute"] = False
        if not lid and r.get("modelId") in by_model:
            # another version of the same civitai model is installed, use it
            alt = [m for m in by_model[r["modelId"]] if m["kind"] == r["kind"]]
            if alt:
                r["local"] = max(alt, key=lambda m: int((m.get("civitai") or {}).get("versionId") or 0))["id"]
                r["substitute"] = True

    await asyncio.gather(*(resolve(r) for r in out))

    fam_of = {m["id"]: m.get("family") for m in local}
    ck = next((r for r in out if r["kind"] == "checkpoint" and r.get("local")), None)
    if ck and params.get("model") != ck["local"]:
        fam = fam_of.get(ck["local"]) or params["family"]
        if fam != params["family"]:
            keep = {k: params[k] for k in ("prompt", "negative", "loras", "seed", "steps", "cfg", "width", "height") if k in params}
            params = {**gallery._base_defaults(fam), **keep, "family": fam}
        params["model"] = ck["local"]
        sp = params.get("secondPass")
        if isinstance(sp, dict) and sp.get("model") and sp["model"] not in fam_of:
            sp["model"] = None
    loras = list(params.get("loras") or [])
    for r in out:
        if r["kind"] != "lora" or not r.get("local"):
            continue
        w = gallery._num(r.get("weight"))
        hit = next((l for l in loras if l["id"] == r["local"]), None)
        if hit:
            if w is not None:
                hit["weight"] = round(w, 3)
            continue
        loras.append({"id": r["local"], "weight": round(w if w is not None else 1.0, 3)})
    params["loras"] = loras
    # <lora:> tags of loras that resolved to another file name leave the prompt too
    names = {gallery._stem(r["name"]) for r in out if r["kind"] == "lora" and r.get("local") and r.get("name")}
    params["prompt"] = re.sub(
        r"<lora:([^:>]+)(?::[-\d.]+)?[^>]*>", lambda m: "" if gallery._stem(m.group(1)) in names else m.group(0), params.get("prompt") or ""
    ).strip().rstrip(",").strip()
    params.pop("init", None)
    return {"params": gallery._fit_sampling(params), "resources": out}
