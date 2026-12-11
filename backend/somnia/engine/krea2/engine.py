from __future__ import annotations

import gc
import logging
import math
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from safetensors import safe_open

from .. import device as devices
from .. import guidance, mem, previews
from ..anima.engine import LATENT_MEAN, LATENT_STD, RGB_BIAS, RGB_FACTORS, _find_sibling, _flatten_causal, _keys, _load, _vae_prefix
from ..anima.sampling import SAMPLERS, SCHEDULERS, FlowSchedule, sample, sigmas_for
from ..base import Engine, RunContext, SampleRequest, poll
from ..noise import slerp
from . import lora as lora_mod
from .dit import Krea2DiT, QLinear, config_from
from .text import Krea2Tokenizer, Qwen3VLText, te_prefix

log = logging.getLogger(__name__)

# comfy samples krea 2 with a fixed flux time shift mu = 1.15 (raw and turbo alike)
SHIFT = math.exp(1.15)
DIT_PREFIXES = ["", "model.diffusion_model.", "diffusion_model."]
GiB = 2**30


def dit_prefix(keys) -> str | None:
    keys = set(keys)
    for p in DIT_PREFIXES:
        if f"{p}txtfusion.projector.weight" in keys and f"{p}blocks.0.attn.wq.weight" in keys:
            return p
    return None


def _find(kind: str, model_path: Path, folder: str, prefer: list[str], check) -> Path | None:
    # next to the model first, then every model root somnia scans
    hit = _find_sibling(model_path, folder, prefer, check)
    if hit is not None:
        return hit
    try:
        from ... import models

        cands = [Path(m["path"]) for m in models.list_models(kind) if str(m.get("path", "")).endswith(".safetensors")]
    except Exception:
        return None
    cands.sort(key=lambda p: min([i for i, s in enumerate(prefer) if s in p.name.lower()] or [99]))
    for c in cands:
        try:
            if check(_keys(c)) is not None:
                return c
        except Exception:
            continue
    return None


def load_into(model: nn.Module, sd: dict[str, torch.Tensor]) -> None:
    # assigns checkpoint tensors as they are (fp8 stays fp8), per tensor scales go to their QLinear
    mods = dict(model.named_modules())
    for k, t in sd.items():
        if k.endswith(".comfy_quant"):
            continue
        name, attr = k.rsplit(".", 1)
        if attr in ("weight_scale", "scale_weight"):
            if isinstance(mods.get(name), QLinear):
                mods[name].scale = t.float()
            continue
        m = mods.get(name)
        if m is None or not hasattr(m, attr):
            continue
        setattr(m, attr, nn.Parameter(t, requires_grad=False))
    left = [n for n, p in model.named_parameters() if p.is_meta]
    if left:
        raise RuntimeError(f"krea 2 weights missing: {left[:5]}")


def _bytes(m: nn.Module) -> int:
    return sum(t.numel() * t.element_size() for t in [*m.parameters(), *m.buffers()])


class _Swap:
    """a module's weights kept in pinned cpu memory and copied onto the gpu while needed. the pinned copy stays,
    so dropping the gpu side is free and copies run async on the compute stream."""

    def __init__(self, m: nn.Module, dev: torch.device):
        self.dev = dev
        self.items = []
        for t in [*m.parameters(), *m.buffers()]:
            c = t.data if t.device.type == "cpu" else t.data.cpu()
            if dev.type == "cuda":
                try:
                    c = c.pin_memory()
                except RuntimeError:
                    pass
            t.data = c
            self.items.append((t, c))
        self.on = False

    def gpu(self) -> None:
        if not self.on:
            for t, c in self.items:
                t.data = c.to(self.dev, non_blocking=True)
            self.on = True

    def park(self) -> None:
        if self.on:
            for t, c in self.items:
                t.data = c
            self.on = False


class Krea2Engine(Engine):
    family = "krea2"
    supports_latents = True
    latent_scale = 8
    size_multiple = 16
    latent_space = "wan21"

    def __init__(self, device: str | None = None):
        self.device = torch.device(device) if device else devices.get()
        self.dtype = torch.bfloat16 if self.device.type == "cpu" or devices.bf16_ok() else torch.float16
        self.tok: Krea2Tokenizer | None = None
        self.dit: Krea2DiT | None = None
        self.dit_src = None
        self.swaps: list[_Swap] = []
        self.resident = 0
        self.hooks = []
        self.te: Qwen3VLText | None = None
        self.te_src = None
        self.te_swap: list[_Swap] | None = None
        self.te_hooks = []
        self.vae = None
        self.vae_src = None
        self.vae_swap: _Swap | None = None
        self.applied: list[tuple[str, float]] = []
        self._taps: dict[str, torch.Tensor] = {}
        self.last_latents = None

    def samplers(self) -> list[str]:
        return list(SAMPLERS)

    def schedulers(self) -> list[str]:
        return list(SCHEDULERS)

    def unload(self) -> None:
        for h in self.hooks + self.te_hooks:
            h.remove()
        self.hooks, self.te_hooks = [], []
        self.dit = self.te = self.vae = None
        self.swaps = []
        self.te_swap = self.vae_swap = None
        self.dit_src = self.te_src = self.vae_src = None
        self.resident = 0
        self.applied = []
        self._taps.clear()
        self.last_latents = None
        previews.unload()
        gc.collect()
        devices.empty_cache(release=True)

    # memory: the dit's blocks are swapped in per forward, the first `resident` of them stay on the gpu

    def _streams(self) -> bool:
        return self.device.type == "cuda"

    def _free(self) -> int:
        if self.device.type != "cuda":
            return 1 << 60
        free = torch.cuda.mem_get_info(self.device)[0]
        return free + torch.cuda.memory_reserved(self.device) - torch.cuda.memory_allocated(self.device)

    def _fit(self, reserve: int) -> None:
        """keeps as many blocks resident as leave `reserve` bytes free"""
        if not self._streams() or not self.swaps:
            return
        per = max(1, _bytes(self.dit.blocks[0]))
        want = self.resident + int((self._free() - reserve) // per)
        want = max(0, min(len(self.swaps), want))
        if want < self.resident:
            for s in self.swaps[want:self.resident]:
                s.park()
            devices.empty_cache()
        else:
            for s in self.swaps[self.resident:want]:
                s.gpu()
        if want != self.resident:
            log.info("krea2: %d of %d blocks resident", want, len(self.swaps))
        self.resident = want

    def _hook(self, i: int):
        def pre(*_):
            if i >= self.resident:
                self.swaps[i].gpu()

        def post(*_):
            if i >= self.resident:
                self.swaps[i].park()

        return pre, post

    def _ensure_models(self, req: SampleRequest, ctx: RunContext) -> None:
        mpath = Path(ctx.resolve(req.model))
        mkeys = _keys(mpath)
        dp = dit_prefix(mkeys)
        if dp is None:
            raise ValueError(f"{mpath.name} is not a krea 2 model")
        if self.dit_src != (mpath, dp):
            for h in self.hooks:
                h.remove()
            self.hooks, self.swaps, self.dit, self.resident = [], [], None, 0
            self.applied = []
            mem.flush()
            ctx.progress("load", 0, 1, None)
            sd = _load(mpath, dp, exclude=("text_encoders.", "vae."))
            with torch.device("meta"):
                m = Krea2DiT(**config_from(sd))
            load_into(m, sd)
            del sd
            m.eval().requires_grad_(False)
            if self._streams():
                for name, child in m.named_children():
                    if name != "blocks":
                        mem.to_gpu(child, dev=self.device)
                for i, b in enumerate(m.blocks):
                    poll()
                    self.swaps.append(_Swap(b, self.device))
                    pre, post = self._hook(i)
                    self.hooks += [b.register_forward_pre_hook(pre), b.register_forward_hook(post)]
            else:
                m.to(self.device)
            self.dit = m
            self.dit_src = (mpath, dp)
            mem.flush()

        tpath, tp, bad = None, None, None
        if req.text_encoder:
            tpath = Path(ctx.resolve(req.text_encoder))
            tp = te_prefix(_keys(tpath))
            if tp is None:
                bad, tpath = tpath.name, None
        if tp is None:
            tpath = _find("text_encoder", mpath, "text_encoders", ["qwen3vl_4b", "qwen3-vl-4b", "qwen3_vl_4b", "qwen3vl"], te_prefix)
            tp = te_prefix(_keys(tpath)) if tpath else None
        if tp is None:
            if bad:
                raise ValueError(f"{bad} is not the qwen3-vl 4b text encoder krea 2 needs")
            from ...assets import Missing

            raise Missing("krea 2 needs the qwen3-vl 4b text encoder", ["krea2_te"])
        if self.te_src != (tpath, tp):
            for h in self.te_hooks:
                h.remove()
            self.te, self.te_swap, self.te_hooks = None, None, []
            self._taps.clear()
            mem.flush()
            sd = _load(tpath, tp, skip=("visual.", "lm_head."))
            n = 1 + max(int(k.split(".")[1]) for k in sd if k.startswith("layers."))
            with torch.device("meta"):
                te = Qwen3VLText(layers=min(n, 35))
            load_into(te, {k: v for k, v in sd.items() if not k.startswith("layers.") or int(k.split(".")[1]) < 35})
            del sd
            self.te = te.eval().requires_grad_(False)
            if self._streams():
                # layer by layer, a prompt is encoded once and cached, so the te never needs its 4+ gb at once
                self.te_swap = [_Swap(layer, self.device) for layer in self.te.layers]
                for sw, layer in zip(self.te_swap, self.te.layers):
                    self.te_hooks += [layer.register_forward_pre_hook(lambda *_, sw=sw: sw.gpu()), layer.register_forward_hook(lambda *_, sw=sw: sw.park())]
            else:
                self.te.to(self.device)
            self.te_src = (tpath, tp)

        if req.vae:
            vpath = Path(ctx.resolve(req.vae))
        else:
            vpath = _find("vae", mpath, "vae", ["qwen_image_vae", "qwen_image", "wan_2.1", "wan2.1", "wan"], _vae_prefix)
            if vpath is None:
                from ...assets import Missing

                raise Missing("krea 2 needs the qwen image vae", ["anima_vae"])
        vp = _vae_prefix(_keys(vpath))
        if vp is None:
            raise ValueError(f"{vpath.name} is not a qwen image / wan 2.1 vae")
        if self.vae_src != (vpath, vp):
            from diffusers import AutoencoderKLWan
            from diffusers.loaders.single_file_utils import convert_wan_vae_to_diffusers

            self.vae = self.vae_swap = None
            sd = convert_wan_vae_to_diffusers(_load(vpath, vp, dtype=self.dtype))
            with torch.device("meta"):
                v = AutoencoderKLWan()
            v.load_state_dict(sd, strict=True, assign=True)
            del sd
            self.vae = v.eval().requires_grad_(False)
            self.vae.enable_slicing()
            _flatten_causal(self.vae)
            if self._streams():
                self.vae_swap = _Swap(self.vae, self.device)
            else:
                self.vae.to(self.device)
            self.vae_src = (vpath, vp)
        if self.tok is None:
            self.tok = Krea2Tokenizer()

    def _apply_loras(self, loras: list[tuple[str, float]], ctx: RunContext) -> None:
        want = [(i, float(s)) for i, s in loras if s != 0]
        if want == self.applied:
            return
        targets = {n: m for n, m in self.dit.named_modules() if isinstance(m, QLinear)}
        for m in targets.values():
            m.loras = []
        self.applied = []
        if not want:
            return
        aliases = {n: lora_mod.aliases(n) for n in targets}
        for lid, strength in want:
            sd = lora_mod.read_lora(Path(ctx.resolve(lid)))
            hits, unused = lora_mod.lora_deltas(sd, aliases)
            if not hits:
                log.warning("lora %s: no matching keys for krea 2", lid)
            for n, h in hits.items():
                up, down, scale = lora_mod.factors(h, strength)
                m = targets[n]
                # a full diff lora comes back with no down factor and runs as one extra matmul
                m.loras.append((None if down is None else down.to(self.device, self.dtype), up.to(self.device, self.dtype), scale))
            log.info("lora %s: %d krea 2 layers, %d keys unused", lid, len(hits), unused)
        self.applied = want

    @torch.no_grad()
    def _encode(self, prompts: list[str]) -> list[torch.Tensor]:
        todo = [p for p in dict.fromkeys(prompts) if p not in self._taps]
        if todo:
            if self.te_swap is not None:
                self._fit(_bytes(self.te.layers[0]) * 2 + GiB)
            for p in todo:
                ids, skip = self.tok(p)
                taps = self.te(torch.tensor([ids]), self.dtype, self.device)[:, skip:]
                if len(self._taps) >= 8:
                    self._taps.pop(next(iter(self._taps)))
                self._taps[p] = taps.cpu()
        return [self._taps[p] for p in prompts]

    def _norm(self, z):
        m = torch.tensor(LATENT_MEAN, device=z.device).view(1, 16, 1, 1, 1)
        s = torch.tensor(LATENT_STD, device=z.device).view(1, 16, 1, 1, 1)
        return (z - m) / s

    def _denorm(self, z):
        m = torch.tensor(LATENT_MEAN, device=z.device).view(1, 16, 1, 1, 1)
        s = torch.tensor(LATENT_STD, device=z.device).view(1, 16, 1, 1, 1)
        return z * s + m

    def _vae_on(self) -> None:
        if self.vae_swap is not None:
            self._fit(int(2.5 * GiB))
            self.vae_swap.gpu()

    def _vae_off(self) -> None:
        if self.vae_swap is not None:
            self.vae_swap.park()

    def _tiling(self, w: int, h: int) -> None:
        if w * h > 640 * 640:
            self.vae.enable_tiling(512, 512, 448, 448)
        else:
            self.vae.disable_tiling()

    @torch.no_grad()
    def _vae_encode(self, imgs: list[Image.Image], w: int, h: int) -> torch.Tensor:
        arr = []
        for im in imgs:
            im = im.convert("RGB")
            if im.size != (w, h):
                im = im.resize((w, h), Image.LANCZOS)
            arr.append(torch.from_numpy(np.asarray(im).copy()).permute(2, 0, 1).float() / 127.5 - 1)
        x = torch.stack(arr)[:, :, None].to(self.device, self.dtype)
        self._vae_on()
        try:
            self._tiling(w, h)
            z = self.vae.encode(x).latent_dist.mode()
        finally:
            self._vae_off()
        return self._norm(z.float())

    @torch.no_grad()
    def _vae_decode(self, z: torch.Tensor, w: int, h: int, ctx: RunContext | None = None) -> list[Image.Image]:
        mem.flush()
        self._vae_on()
        out = []
        stop = self.vae.decoder.register_forward_pre_hook(lambda *_: poll())
        try:
            self._tiling(w, h)
            n = z.shape[0]
            for i in range(n):
                if ctx:
                    ctx.progress("decode", i, n, None)
                zi = self._denorm(z[i : i + 1].to(self.device))
                x = self.vae.decode(zi.to(self.dtype)).sample
                x = ((x[0, :, 0].float().clamp(-1, 1) + 1) * 127.5).round().byte().permute(1, 2, 0).cpu().numpy()
                out.append(Image.fromarray(x))
            if ctx:
                ctx.progress("decode", n, n, None)
        finally:
            stop.remove()
            self._vae_off()
            mem.flush()
        return out

    def _reserve(self, tokens: int, rows: int) -> int:
        # activations of one forward at this size plus a streamed block and its upcast weights
        per_tok = 2 * (self.dit.features * 12 + self.dit.blocks[0].mlp.gate.weight.shape[0] * 3)
        return int(tokens * rows * per_tok + 2 * _bytes(self.dit.blocks[0]) + 1.2 * GiB)

    @torch.no_grad()
    def sample(self, req: SampleRequest, ctx: RunContext) -> list[Image.Image]:
        ctx.check()
        self._ensure_models(req, ctx)
        self._apply_loras(req.loras, ctx)
        ctx.check()
        self.last_latents = None
        lat_in = req.init_latents
        if lat_in is not None:
            lat_in = lat_in if lat_in.ndim == 5 else lat_in[:, :, None]
            lh, lw = lat_in.shape[-2:]
            w, h = lw * 8, lh * 8
            bs = lat_in.shape[0]
        else:
            w, h = req.width // 16 * 16, req.height // 16 * 16
            lw, lh = w // 8, h // 8
            bs = max(1, req.batch_size)
        cfg = float(req.cfg)
        use_cfg = abs(cfg - 1.0) > 1e-4

        taps = self._encode([req.prompt, req.negative or ""] if use_cfg else [req.prompt])
        dt = self.dtype
        feats = [self.dit.encode_text(t.to(self.device, dt)) for t in taps]
        L = max(f.shape[1] for f in feats)
        rows_c, rows_u = feats[0].expand(bs, -1, -1), feats[-1].expand(bs, -1, -1)
        txt = torch.cat([F.pad(rows_c, (0, 0, 0, L - rows_c.shape[1])), F.pad(rows_u, (0, 0, 0, L - rows_u.shape[1]))]) if use_cfg else rows_c
        tmask = None
        if use_cfg and feats[0].shape[1] != feats[-1].shape[1]:
            tmask = torch.zeros(2 * bs, L, dtype=torch.bool, device=self.device)
            tmask[:bs, : feats[0].shape[1]] = True
            tmask[bs:, : feats[-1].shape[1]] = True
        del feats

        sched = FlowSchedule(SHIFT, 10000)
        seed = int(req.seed) & 0xFFFFFFFFFFFFFFFF
        gen = torch.Generator().manual_seed(seed)
        noise = torch.randn((bs, 16, 1, lh, lw), generator=gen, dtype=torch.float32)
        if req.variation_seed is not None and req.phase == "sample":
            vg = torch.Generator().manual_seed(int(req.variation_seed) & 0xFFFFFFFFFFFFFFFF)
            noise = slerp(noise, torch.randn(noise.shape, generator=vg, dtype=torch.float32), float(req.variation_strength))
        noise = noise.to(self.device)

        orig = mask = None
        denoise = 1.0
        if lat_in is not None:
            orig = lat_in.to(self.device, torch.float32)
            denoise = float(req.denoise)
        elif req.init_images:
            imgs = list(req.init_images)
            while len(imgs) < bs:
                imgs.append(imgs[-1])
            orig = self._vae_encode(imgs[:bs], w, h)
            denoise = float(req.denoise)
            if req.mask is not None:
                m = torch.from_numpy(np.asarray(req.mask.convert("L").resize((w, h), Image.BILINEAR)).copy()).float() / 255.0
                mask = F.interpolate(m[None, None], size=(lh, lw), mode="bilinear")[:, :, None].to(self.device)
        sigmas = sigmas_for(sched, req.scheduler, req.steps, denoise)
        if len(sigmas) < 2:
            return self._vae_decode(orig, w, h, ctx) if orig is not None and req.decode else []
        total = len(sigmas) - 1
        s0 = float(sigmas[0])
        if orig is not None:
            x = s0 * noise + (1 - s0) * orig
        else:
            x = noise * s0
            orig = torch.zeros_like(noise) if mask is not None else None

        rows = 2 * bs if use_cfg else bs
        tokens = L + (lh // 2) * (lw // 2)
        self._fit(self._reserve(tokens, rows))

        def forward(xin: torch.Tensor, sigma: float) -> torch.Tensor:
            t = torch.full((xin.shape[0],), sigma, device=xin.device, dtype=torch.float32)
            try:
                return self.dit(xin.to(dt), t, txt, tmask).float()
            except torch.OutOfMemoryError:
                log.warning("krea2: out of memory with %d resident blocks, streaming all", self.resident)
                self._fit(1 << 50)
                mem.flush()
                return self.dit(xin.to(dt), t, txt, tmask).float()

        def model(xc: torch.Tensor, sigma: float, i: int) -> torch.Tensor:
            ctx.check()
            if mask is not None:
                xc = xc * mask + (sigma * noise + (1 - sigma) * orig) * (1 - mask)
            x4 = xc[:, :, 0]
            v = forward(torch.cat([x4, x4]) if use_cfg else x4, sigma)
            d = (x4.repeat(2, 1, 1, 1) if use_cfg else x4) - v * sigma
            dc = d[:bs]
            if use_cfg:
                du = d[bs:]
                out = guidance.apg(dc, du, cfg) if req.apg else du + (dc - du) * cfg
            else:
                du = out = dc
            model.uncond = du[:, :, None]
            out = out[:, :, None]
            if mask is not None:
                out = out * mask + orig * (1 - mask)
            prev = None
            if ctx.should_preview(i + 1, total):
                try:
                    prev = previews.wan_preview(out, rgb_factors=RGB_FACTORS, rgb_bias=RGB_BIAS)
                except Exception:
                    prev = None
            ctx.progress(req.phase, i + 1, total, prev)
            return out

        x = sample(req.sampler, model, x, sigmas.to(torch.float32), sched, seed)
        del txt
        if mask is not None:
            x = x * mask + orig * (1 - mask)
        ctx.check()
        if req.keep_latents:
            self.last_latents = x.to("cpu", torch.float32)
        if not req.decode:
            return []
        return self._vae_decode(x, w, h, ctx)
