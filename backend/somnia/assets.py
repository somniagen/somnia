from __future__ import annotations

import json
import threading
from pathlib import Path

from . import downloads, hf, models
from .config import DATA_DIR, settings

# files somnia downloads for itself (preview decoders, onnx models), outside the model folders
ASSETS_DIR = DATA_DIR / "assets"
HF_CACHE = DATA_DIR / "hf"
STATE_FILE = DATA_DIR / "assets.json"

FAMILY_NAMES = {"illustrious": "Illustrious", "anima": "Anima", "krea2": "Krea 2"}
GROUPS = ["base", "encoder", "preview", "detector", "upscaler", "bgremove"]


def _hf(repo: str, path: str, size: int, kind: str | None = None, sub: str | None = None, dest: str | None = None) -> dict:
    return {"type": "hf", "repo": repo, "path": path, "size": size, "kind": kind, "sub": sub, "dest": dest}


def _url(url: str, dest: str, size: int) -> dict:
    return {"type": "url", "url": url, "size": size, "dest": dest}


# each entry: what it is, where it comes from, where it goes, and how to tell an equivalent is installed
MANIFEST: list[dict] = [
    {
        "id": "wai_illustrious",
        "name": "WAI-Illustrious-SDXL v17",
        "group": "base",
        "kind": "checkpoint",
        "family": "illustrious",
        "files": [
            {"type": "civitai", "versionId": 2883731, "fileId": 2763986, "size": 6938040682, "model": "checkpoint", "dest": "waiIllustriousSDXL_v170.safetensors"}
        ],
        "page": "https://civitai.com/models/827184",
        "license": "Illustrious license (Fair AI Public License 1.0-SD)",
        "match": ["waiillustrious", "wai-illustrious", "wai_illustrious"],
    },
    {
        "id": "anima_29b",
        "name": "Anima-2.9B",
        "group": "base",
        "kind": "checkpoint",
        "family": "anima",
        "files": [_hf("Gazingstars123/Anima-2.9B", "Anima-2.9B-preview-v1.safetensors", 5843204206, "checkpoint")],
        "page": "https://huggingface.co/Gazingstars123/Anima-2.9B",
        "license": "CircleStone Labs non-commercial license",
        "match": ["anima29b", "anima-2.9b", "anima_2.9b", "anima2.9b"],
        "needs": ["anima_te", "anima_vae"],
    },
    {
        "id": "krea2_turbo",
        "name": "Krea 2 Turbo (fp8)",
        "group": "base",
        "kind": "checkpoint",
        "family": "krea2",
        "files": [_hf("Comfy-Org/Krea-2", "diffusion_models/krea2_turbo_fp8_scaled.safetensors", 13141730784, "checkpoint")],
        "page": "https://huggingface.co/krea/Krea-2-Turbo",
        "license": "Krea 2 Community License",
        "match": ["krea2_turbo", "krea-2-turbo", "krea2-turbo"],
        "needs": ["krea2_te", "anima_vae"],
        "optional": True,
    },
    {
        "id": "krea2_te",
        "name": "Qwen3-VL 4B text encoder (fp8)",
        "group": "encoder",
        "kind": "text_encoder",
        "family": "krea2",
        "files": [_hf("Comfy-Org/Krea-2", "text_encoders/qwen3vl_4b_fp8_scaled.safetensors", 5242467968, "text_encoder")],
        "page": "https://huggingface.co/Comfy-Org/Krea-2",
        "license": "Apache 2.0",
    },
    {
        "id": "anima_te",
        "name": "Qwen3 0.6B text encoder",
        "group": "encoder",
        "kind": "text_encoder",
        "family": "anima",
        "files": [_hf("circlestone-labs/Anima", "split_files/text_encoders/qwen_3_06b_base.safetensors", 1192135096, "text_encoder")],
        "page": "https://huggingface.co/circlestone-labs/Anima",
        "license": "CircleStone Labs non-commercial license (Qwen3 is Apache 2.0)",
    },
    {
        "id": "anima_vae",
        "name": "Qwen-Image VAE",
        "group": "encoder",
        "kind": "vae",
        "family": "anima",
        "families": ["anima", "krea2"],
        "files": [_hf("circlestone-labs/Anima", "split_files/vae/qwen_image_vae.safetensors", 253806246, "vae")],
        "page": "https://huggingface.co/circlestone-labs/Anima",
        "license": "Apache 2.0",
        "match": ["qwen_image_vae", "qwen-image-vae", "qwen_image", "wan_2.1_vae", "wan2.1"],
    },
    {
        "id": "sdxl_vae_fix",
        "name": "SDXL VAE fp16 fix",
        "group": "encoder",
        "kind": "asset",
        "family": "illustrious",
        "files": [
            _hf("madebyollin/sdxl-vae-fp16-fix", "config.json", 631, dest="sdxl-vae-fp16-fix/config.json"),
            _hf("madebyollin/sdxl-vae-fp16-fix", "diffusion_pytorch_model.safetensors", 334643238, dest="sdxl-vae-fp16-fix/diffusion_pytorch_model.safetensors"),
        ],
        "page": "https://huggingface.co/madebyollin/sdxl-vae-fp16-fix",
        "license": "MIT",
    },
    {
        "id": "taesdxl",
        "name": "TAESD-XL previews",
        "group": "preview",
        "kind": "asset",
        "family": "illustrious",
        "files": [
            _hf("madebyollin/taesdxl", "config.json", 597, dest="taesdxl/config.json"),
            _hf("madebyollin/taesdxl", "diffusion_pytorch_model.safetensors", 9793292, dest="taesdxl/diffusion_pytorch_model.safetensors"),
        ],
        "page": "https://huggingface.co/madebyollin/taesdxl",
        "license": "MIT",
    },
    {
        "id": "taew21",
        "name": "TAEW2.1 previews",
        "group": "preview",
        "kind": "asset",
        "family": "anima",
        "files": [_url("https://github.com/madebyollin/taehv/raw/main/safetensors/taew2_1.safetensors", "taehv/taew2_1.safetensors", 22642902)],
        "page": "https://github.com/madebyollin/taehv",
        "license": "MIT",
    },
    {
        "id": "wan_vae_2x",
        "name": "Wan 2x upscale decoder",
        "group": "encoder",
        "kind": "asset",
        "family": "anima",
        "files": [_hf("spacepxl/Wan2.1-VAE-upscale2x", "Wan2.1_VAE_upscale2x_imageonly_real_v1.safetensors", 507684560, dest="wan-vae-2x/Wan2.1_VAE_upscale2x_imageonly_real_v1.safetensors")],
        "page": "https://huggingface.co/spacepxl/Wan2.1-VAE-upscale2x",
        "license": "Apache 2.0",
        "optional": True,
    },
    {
        "id": "face_yolov8m",
        "name": "Face detector (YOLOv8m)",
        "group": "detector",
        "kind": "detector",
        "files": [_hf("Bingsu/adetailer", "face_yolov8m.pt", 52026019, "detector", "bbox")],
        "page": "https://huggingface.co/Bingsu/adetailer",
        "license": "Apache 2.0 (Ultralytics AGPL-3.0)",
        "match": ["face_yolov8m", "face_yolov8", "face_yolov9"],
    },
    {
        "id": "hand_yolov8s",
        "name": "Hand detector (YOLOv8s)",
        "group": "detector",
        "kind": "detector",
        "files": [_hf("Bingsu/adetailer", "hand_yolov8s.pt", 22507643, "detector", "bbox")],
        "page": "https://huggingface.co/Bingsu/adetailer",
        "license": "Apache 2.0 (Ultralytics AGPL-3.0)",
        "optional": True,
    },
    {
        "id": "person_yolov8m_seg",
        "name": "Person segmenter (YOLOv8m-seg)",
        "group": "detector",
        "kind": "detector",
        "files": [_hf("Bingsu/adetailer", "person_yolov8m-seg.pt", 54827683, "detector", "segm")],
        "page": "https://huggingface.co/Bingsu/adetailer",
        "license": "Apache 2.0 (Ultralytics AGPL-3.0)",
        "optional": True,
    },
    {
        "id": "animesharp",
        "name": "4x-AnimeSharp upscaler",
        "group": "upscaler",
        "kind": "upscaler",
        "files": [_hf("Kim2091/AnimeSharp", "4x-AnimeSharp.safetensors", 33467822, "upscaler")],
        "page": "https://huggingface.co/Kim2091/AnimeSharp",
        "license": "CC BY-NC-SA 4.0",
        "match": ["animesharp"],
    },
    {
        "id": "x4plus_anime",
        "name": "RealESRGAN x4plus anime 6B",
        "group": "upscaler",
        "kind": "upscaler",
        "files": [
            {
                "type": "url",
                "url": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.2.4/RealESRGAN_x4plus_anime_6B.pth",
                "size": 17938799,
                "model": "upscaler",
                "dest": "RealESRGAN_x4plus_anime_6B.pth",
            }
        ],
        "page": "https://github.com/xinntao/Real-ESRGAN",
        "license": "BSD 3-Clause",
        "match": ["x4plusanime", "x4plus_anime", "anime_6b", "anime6b"],
    },
    {
        "id": "bg_toonout",
        "name": "ToonOut background removal",
        "group": "bgremove",
        "kind": "asset",
        "files": [_hf("sprited/birefnet-toonout-onnx", "birefnet-toonout-fp16.onnx", 492381880, dest="bgremove/birefnet-toonout-fp16.onnx")],
        "page": "https://huggingface.co/sprited/birefnet-toonout-onnx",
        "license": "MIT",
        "bg": "toonout",
    },
    {
        "id": "bg_isnet",
        "name": "ISNet anime-seg background removal",
        "group": "bgremove",
        "kind": "asset",
        "files": [_hf("skytnt/anime-seg", "isnetis.onnx", 176069933, dest="bgremove/isnetis.onnx")],
        "page": "https://huggingface.co/skytnt/anime-seg",
        "license": "Apache 2.0",
        "bg": "isnet",
    },
]
BY_ID = {e["id"]: e for e in MANIFEST}
BG = {e["bg"]: e["id"] for e in MANIFEST if e.get("bg")}
BASE = [e["id"] for e in MANIFEST if e["group"] == "base"]

_lock = threading.Lock()


class Missing(FileNotFoundError):
    # a feature needs manifest entries that are not installed; the ui offers them
    def __init__(self, message: str, ids: list[str]):
        super().__init__(message)
        self.ids = ids


def _state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def skipped() -> set[str]:
    return set(_state().get("skipped") or [])


def set_skipped(ids: list[str], skip: bool) -> None:
    with _lock:
        st = _state()
        cur = set(st.get("skipped") or [])
        cur = cur | set(ids) if skip else cur - set(ids)
        st["skipped"] = sorted(i for i in cur if i in BY_ID)
        STATE_FILE.write_text(json.dumps(st, indent=1), "utf-8")


def _model_dest(f: dict) -> Path:
    # where a model-folder file lands, same rules as hugging face downloads
    if f["type"] == "hf":
        return downloads._hf_dest(f["repo"], f["path"], f["kind"], f.get("sub"))
    return Path(settings().downloadRoot) / downloads.KIND_FOLDER[f["model"]] / f["dest"]


def file_path(f: dict) -> Path:
    if f.get("kind") or f.get("model"):
        return _model_dest(f)
    return ASSETS_DIR / f["dest"]


def model_id(e: dict) -> str | None:
    if e["kind"] == "asset":
        return None
    f = e["files"][0]
    p = _model_dest(f)
    base = Path(settings().downloadRoot) / downloads.KIND_FOLDER[e["kind"]]
    return f"{e['kind']}:{p.relative_to(base).as_posix()}"


def _legacy(e: dict) -> Path | None:
    # older somnia versions fetched these into the hugging face cache on first use
    if e["id"] == "taew21":
        p = HF_CACHE / "taehv" / "taew2_1.safetensors"
        return p if p.exists() else None
    if e["id"] in ("taesdxl", "sdxl_vae_fix", "bg_toonout", "bg_isnet"):
        try:
            from huggingface_hub import try_to_load_from_cache

            f = e["files"][-1]
            hit = try_to_load_from_cache(f["repo"], f["path"], cache_dir=str(HF_CACHE))
            return Path(hit) if isinstance(hit, str) else None
        except Exception:
            return None
    return None


def local_path(asset_id: str) -> Path | None:
    # the file (or folder for multi file entries) a loader should use, None when missing
    e = BY_ID[asset_id]
    paths = [file_path(f) for f in e["files"]]
    if all(p.exists() for p in paths):
        return paths[0].parent if len(paths) > 1 else paths[0]
    return _legacy(e)


def _matches(e: dict, items: list[dict]) -> str | None:
    mid = model_id(e)
    for m in items:
        if m["id"] == mid:
            return m["id"]
    for n in e.get("match") or []:
        for m in items:
            if m["kind"] == e["kind"] and n in m["name"].lower() and (e.get("family") is None or m.get("family") in (None, e.get("family"))):
                return m["id"]
    if e["kind"] == "text_encoder":
        hit = next((m for m in items if m["kind"] == "text_encoder" and m.get("family") == e.get("family")), None)
        return hit["id"] if hit else None
    return None


def installed(asset_id: str, items: list[dict] | None = None) -> bool:
    e = BY_ID[asset_id]
    if e["kind"] == "asset":
        return local_path(asset_id) is not None
    items = models.list_models() if items is None else items
    return _matches(e, items) is not None


def _dl_for(e: dict) -> list[dict]:
    out = []
    for d in downloads.list_downloads():
        if d.get("assetId") == e["id"] and d["status"] not in ("cancelled",):
            out.append(d)
    return out


def report() -> dict:
    items = models.list_models()
    ckpts = [m for m in items if m["kind"] == "checkpoint"]
    fams = {m.get("family") for m in ckpts}
    skip = skipped()
    bg = settings().bgModel if settings().bgModel in BG else "toonout"
    out = []
    pending = set()
    for e in MANIFEST:
        have = installed(e["id"], items)
        dls = [d for d in _dl_for(e) if not (have and d["status"] == "done")]
        if e["group"] == "base" and any(d["status"] in downloads.ACTIVE for d in dls):
            pending.add(e.get("family"))
        out.append((e, have, dls))
    res = []
    for e, have, dls in out:
        tier, reason = "recommended", None
        if e["group"] == "base":
            tier, reason = ("required", "Needed to generate") if not ckpts else ("optional", None)
        elif e["id"] == "sdxl_vae_fix":
            reason = "Fast half precision decode"
            if "illustrious" not in fams and ckpts:
                tier = "optional"
        elif e["group"] == "encoder":
            users = e.get("families") or [e.get("family")]
            reason = "Needed by " + " and ".join(FAMILY_NAMES.get(f, f) for f in users)
            tier = "required" if set(users) & (fams | pending) else "optional"
        elif e["group"] == "preview":
            reason = "Live previews"
            if e.get("family") not in fams and ckpts:
                tier = "optional"
        elif e["group"] == "bgremove":
            reason = "Background removal"
            tier = "recommended" if e.get("bg") == bg else "optional"
        elif e["group"] == "detector":
            reason = "Detailer"
        elif e["group"] == "upscaler":
            reason = "Upscale and second pass"
        if e.get("optional") and tier == "recommended":
            tier = "optional"
        status = "installed" if have else "missing"
        if not have and dls:
            st = {d["status"] for d in dls}
            status = "downloading" if st & set(downloads.ACTIVE) else "error" if "error" in st else "paused" if "paused" in st else "missing"
        auth = None
        if any(f["type"] == "civitai" for f in e["files"]):
            auth = "civitai"
        res.append(
            {
                "id": e["id"],
                "name": e["name"],
                "group": e["group"],
                "kind": e["kind"],
                "family": e.get("family"),
                "size": sum(f["size"] for f in e["files"]),
                "page": e["page"],
                "license": e["license"],
                "needs": e.get("needs") or [],
                "tier": tier,
                "reason": reason,
                "status": status,
                "skipped": e["id"] in skip,
                "modelId": model_id(e),
                "downloads": [d["id"] for d in dls if d["status"] != "done"],
                "tokenMissing": auth == "civitai" and not settings().civitaiToken,
            }
        )
    root = settings().downloadRoot
    return {"items": res, "firstRun": not ckpts, "free": downloads.free_space(Path(root)), "root": root}


def _expand(ids: list[str], items: list[dict]) -> list[str]:
    out: list[str] = []
    for i in ids:
        if i not in BY_ID or i in out:
            continue
        out.append(i)
        for n in BY_ID[i].get("needs") or []:
            if n not in out and not installed(n, items):
                out.append(n)
    return out


async def download(ids: list[str]) -> dict:
    # the user approved these entries; starts every missing file and resumes paused ones
    items = models.list_models()
    started, errors = [], []
    todo = [a for a in _expand(ids, items) if not installed(a, items)]
    need = sum(f["size"] for a in todo for f in BY_ID[a]["files"] if not file_path(f).exists())
    try:
        downloads.check_disk(Path(settings().downloadRoot) / "x", need)
    except downloads.DownloadError as ex:
        return {"downloads": [], "errors": [{"id": a, "message": str(ex), "code": ex.code} for a in todo]}
    for aid in todo:
        e = BY_ID[aid]
        if installed(aid, items):
            continue
        for f in e["files"]:
            dest = file_path(f)
            if dest.exists():
                continue
            try:
                if f["type"] == "civitai":
                    d = await downloads.start(f["versionId"], f["fileId"], asset_id=aid)
                elif f["type"] == "hf" and f.get("kind"):
                    d = await downloads.start_hf(f["repo"], f["path"], f["kind"], f.get("sub"), f["size"], asset_id=aid)
                elif f["type"] == "hf":
                    d = downloads.start_url(hf.file_url(f["repo"], f["path"]), dest, "asset", f["size"], "hf", aid)
                else:
                    d = downloads.start_url(f["url"], dest, f.get("model") or "asset", f["size"], None, aid)
                started.append(d)
            except downloads.DownloadError as ex:
                errors.append({"id": aid, "message": str(ex), "code": ex.code})
            except Exception as ex:
                errors.append({"id": aid, "message": str(ex), "code": "failed"})
    if started:
        set_skipped([d["assetId"] for d in started if d.get("assetId")], False)
    notify()
    return {"downloads": started, "errors": errors}


def for_model(model_ref: str) -> list[str]:
    # manifest entries that would provide a missing model id
    for e in MANIFEST:
        if model_id(e) == model_ref:
            return [e["id"]]
    return []


def require(*ids: str) -> None:
    missing = [i for i in ids if not installed(i)]
    if missing:
        names = ", ".join(BY_ID[i]["name"] for i in missing)
        raise Missing(f"missing {names}", missing)


def http_error(e: Missing):
    from fastapi import HTTPException

    return HTTPException(424, {"message": str(e), "code": "missing_assets", "assets": e.ids})


def notify() -> None:
    try:
        from .hub import hub

        hub.broadcast({"type": "assets", **report()})
    except Exception:
        pass


def _on_download(d: dict) -> None:
    if d.get("assetId") or d["status"] == "done":
        notify()


downloads.on_change.append(_on_download)
