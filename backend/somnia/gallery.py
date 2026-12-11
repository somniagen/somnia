from __future__ import annotations

import copy
import io
import json
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from . import config, store


def uploads_dir() -> Path:
    d = config.DATA_DIR / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def delete_files(item: dict) -> None:
    out = Path(config.settings().outputDir)
    for rel in (item["url"], item["thumbUrl"]):
        f = out / rel.removeprefix("/outputs/").split("?")[0]
        try:
            f.unlink(missing_ok=True)
        except OSError:
            pass


# preset extras an imported image did not use; it states what it ran, so they start off
_NEUTRAL = {
    "pag": {"enabled": False}, "cfgRescale": 0.0, "stepCache": 0, "cfgCache": 0, "guidanceInterval": False,
    "nag": {"enabled": False}, "freeu": False, "apg": False, "detail": {"enabled": False}, "layerSkip": False,
    "vae2x": False, "variation": {"enabled": False}, "secondPass": {"enabled": False}, "upscale": {"enabled": False},
}


def _base_defaults(family: str) -> dict:
    try:
        from . import presets

        d = copy.deepcopy(presets.presets()["families"][family]["defaults"])
        for k, v in _NEUTRAL.items():
            d[k] = {**d[k], **v} if isinstance(v, dict) and isinstance(d.get(k), dict) else v
        d["detailers"] = [{**x, "enabled": False} for x in d.get("detailers") or []]
        if isinstance(d.get("upscale"), dict) and isinstance(d["upscale"].get("tiled"), dict):
            d["upscale"]["tiled"] = {**d["upscale"]["tiled"], "enabled": False}
        return d
    except Exception:
        return {
            "family": family,
            "model": "",
            "vae": None,
            "textEncoder": None,
            "prompt": "",
            "negative": "",
            "width": 1024,
            "height": 1024,
            "steps": 28,
            "cfg": 5.0,
            "sampler": "euler_a",
            "scheduler": "normal",
            "seed": -1,
            "clipSkip": 1,
            "batchSize": 1,
            "loras": [],
            "pag": {"enabled": False, "scale": 3.0},
            "cfgRescale": 0.0,
            "secondPass": {"enabled": False, "upscaler": "", "scale": 1.5, "steps": 20, "denoise": 0.5,
                           "cfg": None, "sampler": None, "scheduler": None, "model": None},
            "detailers": [],
            "upscale": {"enabled": False, "upscaler": "", "scale": 2.0},
            "init": None,
        }


_SAMPLERS = {
    "euler_a", "euler", "dpmpp_2m", "dpmpp_2m_sde", "dpmpp_3m_sde", "dpmpp_sde", "uni_pc", "heun", "ddim", "lcm", "er_sde", "res_multistep", "gradient_estimation",
    "euler_cfg_pp", "dpmpp_2m_cfg_pp",
}
_SAMPLER_ALIASES = {
    "euler_ancestral": "euler_a", "euler_ancestral_cfg_pp": "euler_a", "euler_cfgpp": "euler_cfg_pp", "unipc": "uni_pc",
    "uni_pc_bh2": "uni_pc", "dpmpp_2m_sde_gpu": "dpmpp_2m_sde", "dpmpp_2m_sde_heun": "dpmpp_2m_sde", "dpmpp_2m_sde_heun_gpu": "dpmpp_2m_sde",
    "dpmpp_3m_sde_gpu": "dpmpp_3m_sde", "dpmpp_sde_gpu": "dpmpp_sde", "dpmpp_2m_cfgpp": "dpmpp_2m_cfg_pp", "res_multistep_cfg_pp": "res_multistep",
    "res_multistep_ancestral": "res_multistep", "res_multistep_ancestral_cfg_pp": "res_multistep", "gradient_estimation_cfg_pp": "gradient_estimation",
    "er_sde_gpu": "er_sde", "dpm_2_ancestral": "euler_a", "dpmpp_2s_ancestral": "euler_a", "dpmpp_2s_a": "euler_a", "dpm2_a": "euler_a",
    "dpm_2": "heun", "dpm2": "heun", "lms": "euler", "plms": "euler", "dpm_fast": "euler", "dpm_adaptive": "euler", "dpmpp_2m_v2": "dpmpp_2m",
    "res_2m": "res_multistep", "res_2s": "res_multistep", "res_3s": "res_multistep", "ddpm": "euler_a", "uni_pc_bh1": "uni_pc", "restart": "euler",
}
_SCHEDULERS = {"normal", "karras", "exponential", "sgm_uniform", "simple", "beta", "beta57", "linear_quadratic", "ays"}
_SCHEDULER_ALIASES = {
    "align_your_steps": "ays", "align_your_steps_gits": "ays", "align_your_steps_11": "ays", "uniform": "sgm_uniform",
    "automatic": "normal", "ddim_uniform": "simple", "kl_optimal": "normal", "polyexponential": "exponential", "bong_tangent": "beta57",
}
# comfy sampler nodes named after the sampler instead of a KSamplerSelect
_SAMPLER_CLASSES = {
    "SamplerEulerAncestral": "euler_a", "SamplerEulerAncestralCFGPP": "euler_a", "SamplerDPMPP_2M_SDE": "dpmpp_2m_sde",
    "SamplerDPMPP_3M_SDE": "dpmpp_3m_sde", "SamplerDPMPP_SDE": "dpmpp_sde", "SamplerDPMPP_2S_Ancestral": "euler_a",
    "SamplerLMS": "euler", "SamplerER_SDE": "er_sde", "SamplerSASolver": "uni_pc",
}
_SCHED_CLASSES = {
    "KarrasScheduler": "karras", "ExponentialScheduler": "exponential", "PolyexponentialScheduler": "exponential",
    "BetaSamplingScheduler": "beta", "AlignYourStepsScheduler": "ays", "SDTurboScheduler": "simple", "LaplaceScheduler": "normal",
}
# nearest supported sampler / scheduler when an image used one the family lacks
_SAMPLER_FIT = {
    "anima": {"dpmpp_2m_sde": "er_sde", "dpmpp_3m_sde": "er_sde", "dpmpp_sde": "er_sde", "dpmpp_2m_cfg_pp": "euler_cfg_pp",
              "uni_pc": "dpmpp_2m", "heun": "euler", "ddim": "euler", "lcm": "euler"},
    "illustrious": {"er_sde": "dpmpp_2m_sde"},
}
_SAMPLER_FIT["krea2"] = _SAMPLER_FIT["anima"]
_SCHED_FIT = {
    "anima": {"karras": "beta", "exponential": "beta", "ays": "beta57"},
    "illustrious": {"beta57": "beta", "linear_quadratic": "normal"},
}
_SCHED_FIT["krea2"] = _SCHED_FIT["anima"]


def _sampler(name: str) -> tuple[str | None, str | None]:
    # a1111 ("DPM++ 2M Karras", "Euler a") and comfy ("euler_ancestral") names to ours, plus a folded scheduler
    s = name.strip().lower().replace("++", "pp").replace("+", "p")
    sched = None
    for k in ("karras", "exponential", "sgm uniform", "uniform", "beta", "simple", "normal", "align your steps"):
        if s.endswith(" " + k):
            s, sched = s[: -len(k) - 1], _scheduler(k)
            break
    s = re.sub(r"[\s-]+", "_", s)
    s = _SAMPLER_ALIASES.get(s, s)
    if s not in _SAMPLERS and "/" in s:
        # res4lyf style "multistep/res_2m"
        s = _SAMPLER_ALIASES.get(s.rsplit("/", 1)[-1], s.rsplit("/", 1)[-1])
    return (s if s in _SAMPLERS else None), sched


def _scheduler(name: str) -> str | None:
    s = re.sub(r"[\s-]+", "_", name.strip().lower())
    s = _SCHEDULER_ALIASES.get(s, s)
    return s if s in _SCHEDULERS else None


def _family_lists(fam: str) -> tuple[list[str], list[str]]:
    try:
        if fam in ("anima", "krea2"):
            from .engine.anima.sampling import SAMPLERS, SCHEDULERS
        else:
            from .engine.ksampling import SAMPLERS, SCHEDULERS
        return list(SAMPLERS), list(SCHEDULERS)
    except Exception:
        return [], []


def _fit_sampling(p: dict) -> dict:
    # keeps parsed samplers runnable on the family the params ended up on
    fam = p.get("family") or "illustrious"
    samplers, scheds = _family_lists(fam)
    if not samplers:
        return p
    base = _base_defaults(fam)

    def fit(block: dict, nullable: bool) -> None:
        s, sch = block.get("sampler"), block.get("scheduler")
        if s and s not in samplers:
            s = _SAMPLER_FIT.get(fam, {}).get(s)
            block["sampler"] = s if s in samplers else (None if nullable else base["sampler"])
        if sch and sch not in scheds:
            sch = _SCHED_FIT.get(fam, {}).get(sch)
            block["scheduler"] = sch if sch in scheds else (None if nullable else base["scheduler"])

    fit(p, False)
    if isinstance(p.get("secondPass"), dict):
        fit(p["secondPass"], True)
    if fam == "krea2" and isinstance(p.get("cfg"), (int, float)) and p["cfg"] < 1:
        p["cfg"] = 1.0
    return p


def _stem(name: str) -> str:
    return re.sub(r"\.(safetensors|ckpt|pt|pth|gguf|bin)$", "", re.split(r"[\\/]", name.strip())[-1], flags=re.I).lower()


def _loose(name: str) -> str:
    return re.sub(r"[-_ .]+", "_", _stem(name))


def _local_model(name: str, kind: str) -> dict | None:
    # matches a file name from another ui against local models of a kind
    if name.split(":", 1)[0] == kind:
        name = name.split(":", 1)[1]
    want = _stem(name)
    if not want:
        return None
    try:
        from . import models

        items = models.list_models(kind)
    except Exception:
        return None
    for m in items:
        if _stem(m["id"].split(":", 1)[-1]) == want:
            return m
    for m in items:
        if _stem(m.get("name") or "") == want:
            return m
    loose = _loose(name)
    for m in items:
        if _loose(m["id"].split(":", 1)[-1]) == loose:
            return m
    return None


def _apply_model(p: dict, name: str | None, unet: bool = False, anima: bool = False, family: str | None = None) -> dict:
    # rebases on the matched model's family defaults, keeping the prompts parsed so far
    m = _local_model(name, "checkpoint") if name else None
    low = (name or "").lower()
    guess = anima or ("anima" in low and (unet or bool(re.search(r"anima[-_ ]?(\d|preview|base)", low))))
    if family is None and re.search(r"krea[-_ ]?2", low):
        family = "krea2"
    fam = (m or {}).get("family") or family or ("anima" if guess else p["family"])
    if fam != p["family"]:
        keep = {k: p[k] for k in ("prompt", "negative", "loras") if k in p}
        p = {**_base_defaults(fam), **keep, "family": fam}
    if m:
        p["model"] = m["id"]
    return p


def _lora(name: str, weight: float) -> dict | None:
    m = _local_model(name, "lora")
    return {"id": m["id"], "weight": round(float(weight), 3)} if m else None


def a1111_fields(text: str) -> tuple[str, str, dict[str, str]] | None:
    lines = text.strip().split("\n")
    idx = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"\s*Steps: \d", lines[i])), None)
    if idx is None:
        return None
    neg_i = next((i for i, l in enumerate(lines) if l.startswith("Negative prompt:")), None)
    if neg_i is not None and neg_i < idx:
        prompt = "\n".join(lines[:neg_i]).strip()
        negative = "\n".join([lines[neg_i][len("Negative prompt:"):]] + lines[neg_i + 1:idx]).strip()
    else:
        prompt = "\n".join(lines[:idx]).strip()
        negative = ""
    kv: dict[str, str] = {}
    for k, v in re.findall(r"\s*([A-Za-z][A-Za-z0-9 ._/-]*): (\"(?:[^\"\\]|\\.)*\"|[^,]*)", "\n".join(lines[idx:])):
        v = v.strip()
        if v.startswith('"'):
            try:
                v = str(json.loads(v))
            except ValueError:
                v = v.strip('"')
        kv[k.strip()] = v
    return prompt, negative, kv


def parse_a1111(text: str) -> dict | None:
    f = a1111_fields(text)
    return params_from_a1111(*f) if f else None


# a1111 "Automatic" schedule type is the sampler's own default
_AUTO_SCHED = {"dpmpp_2m": "karras", "dpmpp_sde": "karras", "dpmpp_2m_sde": "exponential", "dpmpp_3m_sde": "exponential"}
_A1111_LATENT = {"latent": "latent", "latent (antialiased)": "latent", "latent (bicubic)": "latent-bicubic",
                 "latent (bicubic antialiased)": "latent-bicubic", "latent (nearest)": "latent-nearest",
                 "latent (nearest-exact)": "latent-nearest"}
_ORDINALS = ["", " 2nd", " 3rd", " 4th"]


def _num(v, cast=float):
    try:
        return cast(float(v)) if cast is int else cast(v)
    except (TypeError, ValueError):
        return None


def _upscaler_id(name: str) -> str | None:
    low = name.strip().lower()
    if low in _A1111_LATENT:
        return _A1111_LATENT[low]
    if low in ("latent-bicubic", "latent-nearest", "latent-bislerp"):
        return low
    if low.startswith("latent"):
        return "latent-nearest" if "nearest" in low else "latent"
    if ":" in name and name.split(":", 1)[0] == "upscaler":
        return name
    m = _local_model(name, "upscaler")
    return m["id"] if m else None


def _detector_id(name: str) -> str | None:
    m = _local_model(name, "detector")
    if m:
        return m["id"]
    # same kind of detector in another size (face_yolov8n -> face_yolov8m)
    want = re.sub(r"(v\d+)[nsmlx]?$", r"\1", _stem(name))
    try:
        from . import models

        items = models.list_models("detector")
    except Exception:
        return None
    for m in items:
        if re.sub(r"(v\d+)[nsmlx]?$", r"\1", _stem(m["id"].split(":", 1)[-1])) == want:
            return m["id"]
    return None


def params_from_a1111(prompt: str, negative: str, kv: dict[str, str]) -> dict:
    p = _base_defaults("illustrious")
    loras: list[dict] = []

    # local loras move from <lora:name:w> tags into the stack, unknown ones stay in the text
    def take(m: re.Match) -> str:
        lo = _lora(m.group(1), _num(m.group(2) or 1) or 1.0)
        if lo is None:
            return m.group(0)
        if not any(x["id"] == lo["id"] for x in loras):
            loras.append(lo)
        return ""

    prompt = re.sub(r"<lora:([^:>]+)(?::([-\d.]+))?[^>]*>", take, prompt)
    p["prompt"] = re.sub(r"[ \t]{2,}", " ", prompt).strip().rstrip(",").strip()
    p["negative"] = negative
    model = kv.get("Model") or ""
    ours = model.startswith("checkpoint:")
    named = kv.get("Model family", "").strip().lower()
    named = named if named in ("illustrious", "anima", "krea2") else None
    if model or named:
        p = _apply_model(p, model or None, family=named)
    if loras:
        p["loras"] = loras
    steps = _num(kv.get("Steps"), int)
    if steps:
        p["steps"] = steps
    for key, field, cast in (("CFG scale", "cfg", float), ("Seed", "seed", int), ("Clip skip", "clipSkip", int)):
        v = _num(kv.get(key), cast)
        if v is not None:
            p[field] = v
    size = re.match(r"(\d+)x(\d+)", kv.get("Size", ""))
    if size:
        p["width"], p["height"] = int(size.group(1)), int(size.group(2))
    if "VAE" in kv and kv["VAE"].startswith("vae:"):
        p["vae"] = kv["VAE"]
    if "Text encoder" in kv and kv["Text encoder"].startswith("text_encoder:"):
        p["textEncoder"] = kv["Text encoder"]

    raw_sampler = kv.get("Sampler", "")
    if raw_sampler:
        s, sched = _sampler(raw_sampler)
        if s:
            p["sampler"] = s
        if sched:
            p["scheduler"] = sched
    st = kv.get("Schedule type", "")
    if st.lower() == "automatic":
        p["scheduler"] = _AUTO_SCHED.get(p["sampler"], "normal")
    elif st and _scheduler(st):
        p["scheduler"] = _scheduler(st)

    # a1111 / forge draw noise on the gpu unless told otherwise; somnia text names its own source
    rng = kv.get("RNG", "").lower()
    if rng in ("cpu",):
        p["rng"] = "cpu"
    elif rng in ("gpu", "nv") or (not ours and not rng):
        p["rng"] = "gpu"
    else:
        p["rng"] = None
    ensd = _num(kv.get("ENSD") or kv.get("Eta noise seed delta"), int)
    if ensd:
        p["ensd"] = ensd

    if ("Hires upscale" in kv or "Hires resize" in kv) and isinstance(p.get("secondPass"), dict):
        sp = dict(p["secondPass"], enabled=True, model=None, cfg=None, sampler=None, scheduler=None)
        scale = _num(kv.get("Hires upscale"))
        rs = re.match(r"(\d+)x(\d+)", kv.get("Hires resize", ""))
        if rs and p["width"]:
            scale = int(rs.group(1)) / p["width"]
        if scale:
            sp["scale"] = round(scale, 4)
        d = _num(kv.get("Denoising strength"))
        if d is not None:
            sp["denoise"] = d
        hs = _num(kv.get("Hires steps"), int)
        sp["steps"] = hs if hs else p["steps"]
        if kv.get("Hires upscaler"):
            up = _upscaler_id(kv["Hires upscaler"])
            if up:
                sp["upscaler"] = up
        hc = _num(kv.get("Hires CFG Scale"))
        if hc is not None and hc != p["cfg"]:
            sp["cfg"] = hc
        if kv.get("Hires sampler") and kv["Hires sampler"] != "Use same sampler":
            sp["sampler"] = _sampler(kv["Hires sampler"])[0]
        if kv.get("Hires schedule type") and kv["Hires schedule type"] != "Use same scheduler":
            sp["scheduler"] = _scheduler(kv["Hires schedule type"])
        if kv.get("Hires checkpoint") and kv["Hires checkpoint"] != "Use same checkpoint":
            m = _local_model(kv["Hires checkpoint"], "checkpoint")
            sp["model"] = m["id"] if m else None
            if m and m.get("family") and m["family"] != p["family"]:
                sp["family"] = m["family"]
        if kv.get("Hires prompt"):
            sp["prompt"] = kv["Hires prompt"]
        if kv.get("Hires loras"):
            sp["loras"] = [lo for lo in (_lora(a, _num(b) or 1.0) for a, _, b in (x.strip().rpartition("=") for x in kv["Hires loras"].split(";")) if a) if lo]
        p["secondPass"] = sp

    dets = []
    tmpl = (p.get("detailers") or [None])[0] or {}
    for suf in _ORDINALS:
        name = kv.get("ADetailer model" + suf)
        if not name:
            continue
        det = _detector_id(name)
        if not det:
            continue
        a = lambda k: kv.get(f"ADetailer {k}{suf}")
        dn = _num(a("denoising strength")) or 0.4
        steps = _num(a("steps"), int) if (a("use separate steps") or "").lower() == "true" else None
        dets.append({
            **tmpl, "enabled": True, "detector": det,
            "prompt": a("prompt") or "", "negative": a("negative prompt") or "", "appendPrompt": False,
            "confidence": _num(a("confidence")) or 0.3, "dilate": _num(a("dilate erode"), int) or 4,
            "blur": _num(a("mask blur"), int) or 4, "denoise": dn, "padding": _num(a("inpaint padding"), int) or 32,
            # the a1111 schedule length; with rng set the pipeline runs its a1111 tail of it
            "steps": steps or p["steps"],
        })
    if dets:
        p["detailers"] = dets

    try:
        if "Variation seed" in kv and float(kv.get("Variation seed strength", 0)) > 0:
            p["variation"] = {"enabled": True, "seed": int(kv["Variation seed"]), "strength": float(kv["Variation seed strength"])}
        elif "Variation seed" not in kv and "Subseed" in kv and float(kv.get("Subseed strength", 0)) > 0:
            p["variation"] = {"enabled": True, "seed": int(kv["Subseed"]), "strength": float(kv["Subseed strength"])}
        if "PAG scale" in kv:
            p["pag"] = {"enabled": True, "scale": float(kv["PAG scale"])}
        for key in ("CFG rescale", "CFG Rescale phi"):
            if key in kv:
                p["cfgRescale"] = float(kv[key])
        if "Step cache" in kv:
            p["stepCache"] = int(kv["Step cache"])
        if "Guidance cache" in kv:
            p["cfgCache"] = int(kv["Guidance cache"])
        if "Guidance interval" in kv:
            p["guidanceInterval"] = kv["Guidance interval"].lower() in ("true", "1", "on")
        if "NAG scale" in kv:
            p["nag"] = {"enabled": True, "scale": float(kv["NAG scale"])}
        for key, field in (("FreeU", "freeu"), ("APG", "apg"), ("Layer skip", "layerSkip"), ("VAE 2x", "vae2x")):
            if key in kv:
                p[field] = kv[key].lower() in ("true", "1", "on")
        if "Detail daemon" in kv:
            p["detail"] = {"enabled": True, "amount": float(kv["Detail daemon"])}
        if "Upscale" in kv and isinstance(p.get("upscale"), dict):
            up = _upscaler_id(kv.get("Upscaler", "")) if kv.get("Upscaler") else None
            p["upscale"] = dict(p["upscale"], enabled=True, scale=float(kv["Upscale"]), **({"upscaler": up} if up else {}))
    except ValueError:
        pass
    return _fit_sampling(p)


# widget order of the ui workflow format for the node types read below
_WIDGETS = {
    "KSampler": ["seed", None, "steps", "cfg", "sampler_name", "scheduler", "denoise"],
    "KSamplerAdvanced": ["add_noise", "noise_seed", None, "steps", "cfg", "sampler_name", "scheduler", "start_at_step", "end_at_step", "return_with_leftover_noise"],
    "CLIPTextEncode": ["text"],
    "CheckpointLoaderSimple": ["ckpt_name"],
    "UNETLoader": ["unet_name", "weight_dtype"],
    "EmptyLatentImage": ["width", "height", "batch_size"],
    "LoraLoader": ["lora_name", "strength_model", "strength_clip"],
    "LoraLoaderModelOnly": ["lora_name", "strength_model"],
    "CLIPSetLastLayer": ["stop_at_clip_layer"],
    "LatentUpscaleBy": ["upscale_method", "scale_by"],
    "PrimitiveNode": ["value"],
    "SamplerCustom": ["add_noise", "noise_seed", None, "cfg"],
    "RandomNoise": ["noise_seed", None],
    "KSamplerSelect": ["sampler_name"],
    "BasicScheduler": ["scheduler", "steps", "denoise"],
    "CFGGuider": ["cfg"],
    "KarrasScheduler": ["steps", "sigma_max", "sigma_min", "rho"],
    "ExponentialScheduler": ["steps", "sigma_max", "sigma_min"],
    "BetaSamplingScheduler": ["steps", "alpha", "beta"],
    "AlignYourStepsScheduler": ["model_type", "steps", "denoise"],
    "SDTurboScheduler": ["steps", "denoise"],
    "EmptySD3LatentImage": ["width", "height", "batch_size"],
    "CLIPLoader": ["clip_name", "type", "device"],
}
_SAMPLER_NODES = ("KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced")
_LATENT_IN = ("samples", "latent_image", "latent")
# latent or pixel links between a first pass and a second pass (some savers pass images through)
_CHAIN_IN = (*_LATENT_IN, "pixels", "image", "images")


def _workflow_to_prompt(wf: dict) -> dict:
    links = {l[0]: l for l in wf.get("links") or [] if isinstance(l, list) and len(l) >= 3}
    out: dict = {}
    for n in wf.get("nodes") or []:
        vals = n.get("widgets_values") if isinstance(n.get("widgets_values"), list) else []
        ins = {k: v for k, v in zip(_WIDGETS.get(n.get("type"), []), vals) if k}
        for i in n.get("inputs") or []:
            l = links.get(i.get("link"))
            if l:
                ins[i["name"]] = [str(l[1]), l[2]]
        out[str(n.get("id"))] = {"class_type": n.get("type"), "inputs": ins}
    return out


def parse_comfy(graph: dict) -> dict | None:
    nodes = {str(k): v for k, v in graph.items() if isinstance(v, dict) and "class_type" in v}

    def node(ref):
        return nodes.get(str(ref[0])) if isinstance(ref, list) and ref else None

    def value(v, depth=0, key=None):
        # a literal input or a link to a primitive / string / settings node, preferring an input named like the one asked for
        if isinstance(v, dict) and isinstance(v.get("__value__"), list) and v["__value__"]:
            return v["__value__"][0]
        n = node(v)
        if n is None:
            return v
        if depth > 8:
            return None
        ins = n.get("inputs", {})
        for k in (key, key and key + "_total", "value", "text", "string", "result", "seed", "noise_seed", "int", "float", "Text"):
            if k and k in ins:
                return value(ins[k], depth + 1, key)
        return None

    def switched(n: dict):
        # the input a switch node passes on (impact "select" + inputN, kj on_true / on_false, boolean "switch")
        ins = n.get("inputs", {})
        sel = value(ins.get("select"))
        if isinstance(sel, int) and isinstance(ins.get(f"input{sel}"), list):
            return ins[f"input{sel}"]
        flag = value(ins.get("switch", ins.get("boolean")))
        if isinstance(flag, bool):
            for k in (("on_true", "on_false"), ("input_true", "input_false")):
                if k[0] in ins or k[1] in ins:
                    return ins.get(k[0] if flag else k[1])
        return None

    def upstream(ref, keys):
        for _ in range(32):
            n = node(ref)
            if n is None:
                return
            sw = switched(n)
            if isinstance(sw, list):
                ref = sw
                continue
            yield n
            ins = n.get("inputs", {})
            ref = next((ins[k] for k in keys if isinstance(ins.get(k), list)), None)

    def text(ref, depth=0) -> str:
        n = node(ref)
        if n is None or depth > 16:
            return ""
        ins = n.get("inputs", {})
        if "text" in ins or "text_g" in ins:
            t = value(ins.get("text", ins.get("text_g")))
            return t if isinstance(t, str) else ""
        keys = ("conditioning", "conditioning_1", "conditioning_2", "conditioning_to", "conditioning_from", "positive", "negative")
        parts = [text(ins[k], depth + 1) for k in keys if isinstance(ins.get(k), list)]
        return ", ".join(t for t in parts if t)

    def is_sampler(n: dict) -> bool:
        # custom ksamplers (res4lyf, efficiency...) carry the same inputs as KSampler
        ins = n.get("inputs", {})
        return n.get("class_type") in _SAMPLER_NODES or ("sampler_name" in ins and "steps" in ins and "positive" in ins)

    def flat(n: dict) -> dict:
        # a sampler node as KSampler style inputs, following SamplerCustom(Advanced) noise / guider / sampler / sigmas links
        ins = dict(n.get("inputs", {}))
        noise = node(ins.get("noise"))
        if noise is not None:
            ins.setdefault("noise_seed", noise.get("inputs", {}).get("noise_seed"))
        guider = node(ins.get("guider"))
        if guider is not None:
            gi = guider.get("inputs", {})
            for k, src in (("model", "model"), ("positive", "positive"), ("positive", "conditioning"), ("positive", "cond1"),
                           ("negative", "negative"), ("cfg", "cfg"), ("cfg", "cfg_conds")):
                if src in gi:
                    ins.setdefault(k, gi[src])
        sn = node(ins.get("sampler"))
        if sn is not None:
            si = sn.get("inputs", {})
            ins["sampler_name"] = si.get("sampler_name", _SAMPLER_CLASSES.get(sn.get("class_type"), sn.get("class_type")))
        for sg in upstream(ins.get("sigmas"), ("sigmas",)):
            gi, ct = sg.get("inputs", {}), sg.get("class_type")
            if "steps" not in gi and ct not in _SCHED_CLASSES and "scheduler" not in gi:
                continue
            for k in ("steps", "denoise", "scheduler"):
                if k in gi:
                    ins.setdefault(k, gi[k])
            if ct in _SCHED_CLASSES:
                ins.setdefault("scheduler", _SCHED_CLASSES[ct])
            ins.setdefault("model", gi.get("model"))
            break
        return ins

    samplers = {k: n for k, n in nodes.items() if is_sampler(n)}
    if not samplers:
        return None

    def fed_by(n: dict) -> str | None:
        for u in upstream(n.get("inputs", {}).get("latent_image"), _CHAIN_IN):
            for k, s in samplers.items():
                if s is u:
                    return k
        return None

    first = next((k for k, n in samplers.items() if fed_by(n) is None), next(iter(samplers)))
    ins = flat(samplers[first])
    model_name, unet, loras = None, False, []
    for n in upstream(ins.get("model"), ("model", "unet")):
        ni = n.get("inputs", {})
        # rgthree power lora loader keeps its stack as lora_N dicts
        for k in sorted((k for k in ni if re.fullmatch(r"lora_\d+", k)), key=lambda k: -int(k[5:])):
            e = ni[k]
            if isinstance(e, dict) and e.get("on") and e.get("lora"):
                try:
                    lo = _lora(str(e["lora"]), float(e.get("strength", 1)))
                except (TypeError, ValueError):
                    lo = None
                if lo:
                    loras.append(lo)
        if "lora_name" in ni:
            try:
                lo = _lora(str(value(ni["lora_name"])), float(value(ni.get("strength_model", 1))))
            except (TypeError, ValueError):
                lo = None
            if lo:
                loras.append(lo)
        if "ckpt_name" in ni or "unet_name" in ni:
            unet = "unet_name" in ni
            model_name = str(value(ni.get("ckpt_name", ni.get("unet_name"))))
            break
    # anima pairs its unet with a qwen text encoder, krea 2 with qwen3-vl loaded as clip type krea2
    clips = [(str(value(n.get("inputs", {}).get("clip_name", ""))).lower(), str(value(n.get("inputs", {}).get("type", ""))).lower()) for n in nodes.values()]
    krea = any(t == "krea2" for _, t in clips)
    qwen = any("qwen" in c and "qwen3vl" not in c and "qwen3-vl" not in c for c, _ in clips)
    p = _apply_model(_base_defaults("illustrious"), model_name, unet, anima=qwen and not krea, family="krea2" if krea else None)
    p["prompt"] = text(ins.get("positive")).strip()
    p["negative"] = text(ins.get("negative")).strip()
    if loras:
        p["loras"] = loras[::-1]
    try:
        seed = value(ins.get("seed", ins.get("noise_seed")))
        if seed is not None:
            p["seed"] = int(seed)
        if ins.get("steps") is not None:
            p["steps"] = int(value(ins["steps"], key="steps"))
        if ins.get("cfg") is not None:
            p["cfg"] = float(value(ins["cfg"], key="cfg"))
    except (TypeError, ValueError):
        pass
    s, _ = _sampler(str(value(ins.get("sampler_name"), key="sampler_name") or ""))
    if s:
        p["sampler"] = s
    sch = _scheduler(str(value(ins.get("scheduler"), key="scheduler") or ""))
    if sch:
        p["scheduler"] = sch
    for n in upstream(ins.get("latent_image"), _LATENT_IN):
        ni = n.get("inputs", {})
        w, h = value(ni.get("width")), value(ni.get("height"))
        if isinstance(w, int) and isinstance(h, int):
            p["width"], p["height"] = w, h
            break
    for n in nodes.values():
        if n.get("class_type") == "CLIPSetLastLayer":
            try:
                p["clipSkip"] = max(1, -int(value(n["inputs"].get("stop_at_clip_layer", -1))))
            except (TypeError, ValueError):
                pass
    # a sampler fed by the first one (usually through an upscale) is a second pass
    for k, n in samplers.items():
        if k == first or fed_by(n) != first or not isinstance(p.get("secondPass"), dict):
            continue
        ni = flat(n)
        sp = dict(p["secondPass"], enabled=True)
        try:
            sp["steps"] = int(value(ni.get("steps", sp["steps"]), key="steps"))
            sp["denoise"] = float(value(ni.get("denoise", sp["denoise"]), key="denoise"))
            cfg2 = value(ni.get("cfg"), key="cfg")
            if cfg2 is not None and float(cfg2) != p.get("cfg"):
                sp["cfg"] = float(cfg2)
            s2, _ = _sampler(str(value(ni.get("sampler_name"), key="sampler_name") or ""))
            if s2 and s2 != p.get("sampler"):
                sp["sampler"] = s2
            sch2 = _scheduler(str(value(ni.get("scheduler"), key="scheduler") or ""))
            if sch2 and sch2 != p.get("scheduler"):
                sp["scheduler"] = sch2
            # total scale between the passes: scale_by factors times model upscalers ("4x-..." names)
            scale = 1.0
            for u in upstream(ni.get("latent_image"), _CHAIN_IN):
                if u is samplers[first]:
                    break
                ui = u.get("inputs", {})
                if "scale_by" in ui:
                    scale *= float(value(ui["scale_by"]))
                um = node(ui.get("upscale_model"))
                if um is not None:
                    m = re.search(r"(?:^|[^\d])([1-8])x", str(value(um.get("inputs", {}).get("model_name")) or ""), re.I)
                    scale *= int(m.group(1)) if m else 4
            if scale != 1.0:
                sp["scale"] = round(scale, 3)
        except (TypeError, ValueError):
            pass
        p["secondPass"] = sp
        break
    return _fit_sampling(p)


def _decode_comment(v) -> str:
    if isinstance(v, str):
        return v
    if not isinstance(v, (bytes, bytearray)):
        return ""
    b = bytes(v)
    head, body = b[:8], b[8:]
    if head.startswith(b"UNICODE"):
        # exif usercomment utf-16, a1111 writes big endian but some tools use little
        enc = "utf-16-le" if body[:1] != b"\x00" and body[1:2] == b"\x00" else "utf-16-be"
        return body.decode(enc, "ignore").rstrip("\x00")
    if head.startswith((b"ASCII", b"\x00" * 8)):
        return body.decode("utf-8", "ignore").rstrip("\x00")
    return b.decode("utf-8", "ignore").rstrip("\x00")


def _stealth(img: Image.Image) -> str | None:
    # stealth pnginfo: a1111/novelai text hidden in the alpha (or rgb) lsb, column major
    if img.mode not in ("RGBA", "RGB") or img.width * img.height < 64:
        return None
    import gzip

    import numpy as np

    a = np.asarray(img)
    for chans, sigs in (((3,), (b"stealth_pnginfo", b"stealth_pngcomp")), ((0, 1, 2), (b"stealth_rgbinfo", b"stealth_rgbcomp"))):
        if max(chans) >= a.shape[2]:
            continue
        bits = (a[:, :, list(chans)] & 1).transpose(1, 0, 2).reshape(-1)
        n = len(sigs[0]) * 8
        if len(bits) < n + 32:
            continue
        sig = np.packbits(bits[:n]).tobytes()
        if sig not in sigs:
            continue
        size = int("".join(map(str, bits[n:n + 32])), 2)
        if size <= 0 or n + 32 + size > len(bits):
            return None
        data = np.packbits(bits[n + 32:n + 32 + size]).tobytes()
        try:
            return (gzip.decompress(data) if sig.endswith(b"comp") else data).decode("utf-8", "ignore")
        except OSError:
            return None
    return None


def _text_info(img: Image.Image) -> dict:
    # png text chunks plus what webp/jpeg/avif writers put in exif, xmp or the pixels
    info = {k: v for k, v in (img.info or {}).items() if isinstance(v, str)}
    try:
        ex = img.getexif()
    except Exception:
        ex = None
    if ex:
        for tag in (0x010F, 0x0110, 0x010E):
            # comfy webp saves "workflow:{...}" in Make and "prompt:{...}" in Model
            s = _decode_comment(ex.get(tag))
            k, sep, rest = s.partition(":")
            if sep and k in ("prompt", "workflow") and rest.lstrip().startswith("{"):
                info.setdefault(k, rest)
            elif tag == 0x010E and "Steps:" in s:
                info.setdefault("parameters", s)
        try:
            uc = ex.get_ifd(0x8769).get(0x9286)
        except Exception:
            uc = None
        s = _decode_comment(uc).strip()
        if s:
            if s.startswith("{"):
                try:
                    j = json.loads(s)
                    if isinstance(j, dict) and isinstance(j.get("prompt"), (dict, str)):
                        info.setdefault("prompt", j["prompt"] if isinstance(j["prompt"], str) else json.dumps(j["prompt"]))
                except ValueError:
                    pass
            info.setdefault("parameters", s)
    xmp = img.info.get("xmp") if img.info else None
    if isinstance(xmp, (bytes, bytearray)):
        m = re.search(rb"<(?:exif:UserComment|dc:description)>.*?<rdf:li[^>]*>(.*?)</rdf:li>", bytes(xmp), re.S)
        if m:
            import html

            info.setdefault("parameters", html.unescape(m.group(1).decode("utf-8", "ignore")))
    if not any(k in info for k in ("somnia", "parameters", "prompt", "workflow")):
        s = _stealth(img)
        if s:
            info["parameters"] = s
    return info


def read_params(img: Image.Image) -> dict | None:
    info = _text_info(img)
    if "somnia" in info:
        try:
            return json.loads(info["somnia"])
        except ValueError:
            pass
    a1111 = parse_a1111(info["parameters"]) if "parameters" in info else None
    for key in ("prompt", "workflow"):
        if key not in info:
            continue
        try:
            g = json.loads(info[key])
            p = parse_comfy(_workflow_to_prompt(g) if key == "workflow" else g) if isinstance(g, dict) else None
        except (ValueError, TypeError, KeyError, AttributeError):
            p = None
        if p:
            # comfy savers that also write a1111 text often get sampler / seed wrong, so the graph wins
            # and the text only fills prompts the graph could not resolve
            if a1111:
                for k in ("prompt", "negative"):
                    if not p.get(k) and a1111.get(k):
                        p[k] = a1111[k]
            return p
    return a1111


def file_of(item: dict) -> Path:
    url = item["url"].split("?")[0]
    if url.startswith("/outputs/"):
        return Path(config.settings().outputDir) / url.removeprefix("/outputs/")
    return uploads_dir() / url.removeprefix("/files/uploads/")


def png_bytes(item: dict) -> tuple[str, bytes]:
    src = file_of(item)
    if src.suffix.lower() == ".png":
        return src.name, src.read_bytes()
    img = Image.open(src)
    buf = io.BytesIO()
    img.convert("RGBA" if "A" in img.getbands() else "RGB").save(buf, "PNG")
    return src.stem + ".png", buf.getvalue()


def zip_items(items: list[dict]) -> io.BytesIO:
    # pngs are already compressed, so stored entries keep this fast
    buf = io.BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for it in items:
            try:
                name, data = png_bytes(it)
            except OSError:
                continue
            base, n = name[:-4], 1
            while name in seen:
                n += 1
                name = f"{base}-{n}.png"
            seen.add(name)
            z.writestr(name, data)
    buf.seek(0)
    return buf


def save_derived(img: Image.Image, src: dict, tag: str, **extra) -> dict:
    # writes an image made from a gallery item as a new item stacked under the source's root
    out = Path(config.settings().outputDir)
    thumbs = out / "thumbs"
    thumbs.mkdir(parents=True, exist_ok=True)
    seed = src.get("seed", 0)
    stem = time.strftime("%Y%m%d-%H%M%S") + f"-{seed}-{tag}-{uuid.uuid4().hex[:4]}"
    params = copy.deepcopy(src.get("params"))
    info = PngInfo()
    if params:
        info.add_text("somnia", json.dumps(params))
    img.save(out / f"{stem}.png", "PNG", pnginfo=info)
    alpha = "A" in img.getbands()
    th = img.convert("RGBA" if alpha else "RGB")
    th.thumbnail((384, 384))
    th.save(thumbs / f"{stem}.webp", "WEBP", quality=80)
    item = {
        "id": stem,
        "url": f"/outputs/{stem}.png",
        "thumbUrl": f"/outputs/thumbs/{stem}.webp",
        "width": img.width,
        "height": img.height,
        "seed": seed,
        "createdAt": store.now_ms(),
        "params": params,
        "stackId": src.get("stackId") or src["id"],
        "sourceId": src["id"],
        **extra,
    }
    if alpha:
        item["alpha"] = True
    store.add_gallery(item)
    return item


def upload_from_gallery(item: dict) -> dict:
    # copies a gallery image into uploads server side so clients need not round-trip the png
    src = file_of(item)
    if src.suffix.lower() != ".png":
        return save_upload(src.read_bytes())
    uid = uuid.uuid4().hex[:12]
    shutil.copyfile(src, uploads_dir() / f"{uid}.png")
    return {"id": uid, "url": f"/files/uploads/{uid}.png", "width": item["width"], "height": item["height"], "params": item.get("params")}


def save_upload(data: bytes) -> dict:
    img = Image.open(io.BytesIO(data))
    img.load()
    params = read_params(img)
    uid = uuid.uuid4().hex[:12]
    mode = "L" if img.mode in ("L", "1") else ("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB")
    img.convert(mode).save(uploads_dir() / f"{uid}.png", "PNG")
    return {"id": uid, "url": f"/files/uploads/{uid}.png", "width": img.width, "height": img.height, "params": params}
