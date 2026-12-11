from __future__ import annotations

import copy
import re

SDXL_BUCKETS: list[tuple[int, int]] = [
    (1024, 1024),
    (1024, 1536),
    (896, 1152),
    (832, 1216),
    (768, 1344),
    (640, 1536),
    (1152, 896),
    (1216, 832),
    (1344, 768),
    (1536, 640),
]

from .engine.ksampling import SAMPLERS as ILLUSTRIOUS_SAMPLERS
from .engine.ksampling import SCHEDULERS as ILLUSTRIOUS_SCHEDULERS
ANIMA_SAMPLERS = ["er_sde", "euler_a", "euler", "res_multistep", "dpmpp_2m"]
ANIMA_SCHEDULERS = ["simple", "normal", "sgm_uniform", "beta", "beta57", "linear_quadratic"]


def _models(kind: str) -> list[dict]:
    try:
        from . import models

        return models.list_models(kind)
    except Exception:
        return []


def _vkey(name: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]


def _pick(kind: str, needles: list[str], family: str | None = None, exclude: list[str] | None = None) -> str:
    items = _models(kind)
    for n in needles:
        hits = [
            m
            for m in items
            if n in m["name"].lower()
            and (family is None or m.get("family") in (None, family))
            and not any(x in m["name"].lower() for x in exclude or [])
        ]
        if hits:
            hits.sort(key=lambda m: _vkey(m["name"]))
            return hits[-1]["id"]
    return ""


def _pick_family(kind: str, family: str) -> str:
    items = [m for m in _models(kind) if m.get("family") == family]
    return items[0]["id"] if items else ""


def _upscaler(prefer: list[str]) -> str:
    return _pick("upscaler", prefer) or "latent"


def _face_detector() -> str:
    return _pick("detector", ["face_yolov8m", "face_yolov8", "face"]) or "detector:bbox/face_yolov8m.pt"


def _detailer(prompt: str = "") -> dict:
    return {
        "enabled": False,
        "detector": _face_detector(),
        "prompt": prompt,
        "negative": "",
        "confidence": 0.3,
        "dilate": 4,
        "blur": 6,
        "denoise": 0.4,
        "steps": 20,
        "padding": 48,
        "appendPrompt": False,
    }


# what the pipeline assumes for a missing field, filled into every job so saved params list everything that ran
GEN_FALLBACK = {
    "vae": None,
    "textEncoder": None,
    "steps": 28,
    "cfg": 6.0,
    "sampler": "euler_a",
    "scheduler": "normal",
    "clipSkip": 2,
    "batchSize": 1,
    "loras": [],
    "pag": {"enabled": False, "scale": 0.0},
    "cfgRescale": 0.0,
    "stepCache": 0,
    "cfgCache": 0,
    "guidanceInterval": False,
    "nag": {"enabled": False, "scale": 0.0},
    "freeu": False,
    "apg": False,
    "detail": {"enabled": False, "amount": 0.0},
    "layerSkip": False,
    "vae2x": False,
    "variation": {"enabled": False, "seed": -1, "strength": 0.0},
    "secondPass": {"enabled": False},
    "detailers": [],
    "upscale": {"enabled": False},
    "init": None,
}


def complete(params: dict) -> dict:
    out = dict(params)
    for k, v in GEN_FALLBACK.items():
        if k not in out:
            out[k] = copy.deepcopy(v)
    return out


def illustrious_defaults() -> dict:
    model = _pick("checkpoint", ["waiillustrious", "wai-illustrious", "wai_illustrious"], "illustrious") or _pick_family(
        "checkpoint", "illustrious"
    )
    hires = _upscaler(["x4plusanime", "animesharp", "anime6b", "ultrasharp"])
    return {
        "family": "illustrious",
        "model": model,
        "vae": None,
        "textEncoder": None,
        "prompt": "masterpiece, best quality, amazing quality, ",
        "negative": "bad quality, worst quality, worst detail, sketch, censor, ",
        "width": 1024,
        "height": 1536,
        "steps": 28,
        "cfg": 6.0,
        "sampler": "euler_a",
        "scheduler": "normal",
        "seed": -1,
        "clipSkip": 2,
        "batchSize": 1,
        "loras": [],
        "pag": {"enabled": False, "scale": 3.0},
        "cfgRescale": 0.0,
        "stepCache": 0,
        "cfgCache": 0,
        # full cfg keeps a1111 / forge proportions, the interval is ~15% faster
        "guidanceInterval": False,
        # forge / a1111 gpu noise, so seeds match images made there
        "rng": "gpu",
        "nag": {"enabled": False, "scale": 2.0},
        "freeu": False,
        "apg": False,
        "detail": {"enabled": False, "amount": 0.1},
        "layerSkip": False,
        "vae2x": False,
        "secondPass": {
            "enabled": False,
            "upscaler": hires,
            "scale": 1.5,
            "steps": 15,
            "denoise": 0.35,
            "cfg": None,
            "sampler": None,
            "scheduler": None,
            "model": None,
        },
        "detailers": [_detailer()],
        "upscale": {
            "enabled": False,
            "upscaler": _upscaler(["animesharp", "ultrasharp", "anime6b"]),
            "scale": 2.0,
            "tiled": {"enabled": False, "denoise": 0.3, "steps": 20, "tileSize": 1024, "padding": 64},
        },
        "variation": {"enabled": False, "seed": -1, "strength": 0.1},
        "init": None,
    }


def anima_defaults() -> dict:
    model = _pick("checkpoint", ["anima29b", "anima-2.9b", "anima_2.9b", "anima2.9b", "animayume"], "anima") or _pick_family("checkpoint", "anima")
    te = _pick_family("text_encoder", "anima")
    vae = _pick("vae", ["qwen_image_vae", "qwen-image-vae", "qwen_image", "wan_2.1_vae", "wan2.1"])
    d = illustrious_defaults()
    d.update(
        {
            "family": "anima",
            "model": model,
            "vae": vae or None,
            "textEncoder": te or None,
            # tuned for anima-2.9b, following the creator's own showcase workflows
            "prompt": "masterpiece, best quality, highres, absurdres, year 2025, year 2026, (@korusakku:0.7), (@luozhou pile:0.8), ",
            "negative": "worst quality, lowres, old, ancient, low quality, score_1, score_2, score_3, blurry, sepia, jpeg artifacts, "
            "low quality, worst quality, blurry, bad anatomy, extra limbs, deformed, watermark, text, signature, bad gun anatomy, bareness, "
            "artifacts, copyrights name, scan artifacts, bad hands, missing fingers, artist name, artist signature, english text, deviantart, "
            "ye-pop, dataset",
            "width": 1152,
            "height": 1536,
            "steps": 30,
            "cfg": 4.0,
            "sampler": "euler",
            "scheduler": "sgm_uniform",
            "clipSkip": 1,
            "pag": {"enabled": False, "scale": 2.0},
            # the step forecast and guidance interval are faster but visibly crunchy, so they stay opt in
            "stepCache": 0,
            "guidanceInterval": False,
        }
    )
    d["secondPass"] = dict(d["secondPass"], steps=20, denoise=0.45)
    return d


def krea2_defaults() -> dict:
    model = _pick("checkpoint", ["krea2_turbo", "krea2-turbo", "krea-2-turbo", "krea2"], "krea2") or _pick_family("checkpoint", "krea2")
    te = _pick("text_encoder", ["qwen3vl_4b", "qwen3-vl-4b"], "krea2") or _pick_family("text_encoder", "krea2")
    vae = _pick("vae", ["qwen_image_vae", "qwen-image-vae", "qwen_image", "wan_2.1_vae", "wan2.1"])
    d = illustrious_defaults()
    d.update(
        {
            "family": "krea2",
            "model": model,
            "vae": vae or None,
            "textEncoder": te or None,
            # turbo is distilled to 8 euler steps without guidance; raw wants ~50 steps at cfg 4.5
            "prompt": "",
            "negative": "",
            "width": 1024,
            "height": 1536,
            "steps": 8,
            "cfg": 1.0,
            "sampler": "euler",
            "scheduler": "simple",
            "clipSkip": 1,
            "rng": None,
            "stepCache": 0,
            "guidanceInterval": False,
        }
    )
    d["secondPass"] = dict(d["secondPass"], steps=8, denoise=0.4)
    d["detailers"] = [dict(x, steps=8) for x in d["detailers"]]
    d["upscale"] = dict(d["upscale"], tiled=dict(d["upscale"]["tiled"], steps=8))
    return d


def _anima_lists() -> tuple[list[str], list[str]]:
    try:
        from .engine.anima import AnimaEngine

        e = AnimaEngine()
        return e.samplers(), e.schedulers()
    except Exception:
        return ANIMA_SAMPLERS, ANIMA_SCHEDULERS


def presets() -> dict:
    a_s, a_sch = _anima_lists()
    res = [list(r) for r in SDXL_BUCKETS]
    return {
        "families": {
            "illustrious": {
                "family": "illustrious",
                "defaults": illustrious_defaults(),
                "samplers": ILLUSTRIOUS_SAMPLERS,
                "schedulers": ILLUSTRIOUS_SCHEDULERS,
                "resolutions": res,
            },
            "anima": {
                "family": "anima",
                "defaults": anima_defaults(),
                "samplers": a_s,
                "schedulers": a_sch,
                "resolutions": res,
            },
            "krea2": {
                "family": "krea2",
                "defaults": krea2_defaults(),
                "samplers": a_s,
                "schedulers": a_sch,
                "resolutions": res,
            },
        }
    }
