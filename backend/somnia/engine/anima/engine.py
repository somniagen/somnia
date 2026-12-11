from __future__ import annotations

import gc
import logging
import math
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from safetensors import safe_open

from .. import device as devices
from .. import mem, optim, previews
from ..base import Engine, RunContext, SampleRequest, poll
from ..noise import slerp
from .. import guidance
from ..stepcache import Forecast, GuidanceCache, StepCache
from . import lora as lora_mod
from .dit import AnimaDiT, PromptKV
from .sampling import SAMPLERS, SCHEDULERS, FlowSchedule, sample, sigmas_for
from .text import AnimaTokenizer, build_qwen3, encode_qwen_batch

log = logging.getLogger(__name__)

DEFAULT_SHIFT = 3.0
LATENT_MEAN = [-0.7571, -0.7089, -0.9113, 0.1075, -0.1745, 0.9653, -0.1517, 1.5508, 0.4134, -0.0715, 0.5517, -0.3632, -0.1922, -0.9497, 0.2503, -0.2921]
LATENT_STD = [2.8184, 1.4541, 2.3275, 2.6558, 1.2196, 1.7708, 2.6052, 2.0743, 3.2687, 2.1526, 2.8652, 1.5579, 1.6382, 1.1253, 2.8251, 1.9160]
RGB_FACTORS = [
    [-0.1299, -0.1692, 0.2932], [0.0671, 0.0406, 0.0442], [0.3568, 0.2548, 0.1747], [0.0372, 0.2344, 0.1420],
    [0.0313, 0.0189, -0.0328], [0.0296, -0.0956, -0.0665], [-0.3477, -0.4059, -0.2925], [0.0166, 0.1902, 0.1975],
    [-0.0412, 0.0267, -0.1364], [-0.1293, 0.0740, 0.1636], [0.0680, 0.3019, 0.1128], [0.0032, 0.0581, 0.0639],
    [-0.1251, 0.0927, 0.1699], [0.0060, -0.0633, 0.0005], [0.3477, 0.2275, 0.2950], [0.1984, 0.0913, 0.1861],
]
RGB_BIAS = [-0.1835, -0.0868, -0.3360]

DIT_PREFIXES = ["model.diffusion_model.", "net.", "diffusion_model.", ""]
TE_PREFIXES = ["text_encoders.qwen3_06b.transformer.", "qwen3_06b.transformer.", "text_encoder.", ""]


def _keys(path: Path) -> list[str]:
    with safe_open(str(path), framework="pt", device="cpu") as f:
        return list(f.keys())


def _dit_prefix(keys) -> str | None:
    for p in DIT_PREFIXES:
        if f"{p}blocks.0.mlp.layer1.weight" in keys and f"{p}llm_adapter.embed.weight" in keys:
            return p
    return None


def _dit_config(sd: dict[str, torch.Tensor]) -> dict:
    # bigger variants (e.g. 2.9b) only add blocks, but read every size from the weights anyway
    blocks = 1 + max(int(k.split(".")[1]) for k in sd if k.startswith("blocks."))
    ch = sd["blocks.0.self_attn.q_proj.weight"].shape[0]
    return {
        "model_channels": ch,
        "num_blocks": blocks,
        "num_heads": ch // sd["blocks.0.self_attn.q_norm.weight"].shape[0],
        "context_dim": sd["blocks.0.cross_attn.k_proj.weight"].shape[1],
    }


def _te_prefix(keys) -> str | None:
    for p in TE_PREFIXES:
        # qwen3 0.6b has 28 layers, the larger qwen3(-vl) encoders share its key names
        if f"{p}model.layers.0.self_attn.q_norm.weight" in keys and f"{p}model.layers.30.mlp.up_proj.weight" not in keys:
            return p
    return None


def _vae_prefix(keys) -> str | None:
    for p in ["vae.", "first_stage_model.", ""]:
        if f"{p}decoder.head.2.weight" in keys and f"{p}conv2.weight" in keys:
            return p
    return None


def _load(path: Path, prefix: str, device="cpu", skip=(), dtype=None, exclude=()) -> dict[str, torch.Tensor]:
    out = {}
    dev = torch.device(device)
    # safetensors can't read straight into mps, move tensor by tensor so unified memory never holds two copies
    src = "cpu" if dev.type == "mps" else str(dev)
    # async copies with the sources held until a synchronize every 512 mb
    hold, held = [], 0
    with safe_open(str(path), framework="pt", device=src) as f:
        for k in f.keys():
            if k.startswith(prefix) and not any(s in k for s in skip):
                n = k[len(prefix):]
                if exclude and n.startswith(exclude):
                    continue
                t = f.get_tensor(k)
                if dtype is not None and t.is_floating_point() and t.dtype != dtype:
                    t = t.to(dtype)
                if t.device != dev:
                    hold.append(t)
                    held += t.numel() * t.element_size()
                    t = t.to(dev, non_blocking=True)
                    if held > 2**29:
                        devices.synchronize()
                        hold, held = [], 0
                out[n] = t
    devices.synchronize()
    return out


def _compact_context(context, bias, length):
    # zero keys and values have identical logits, so one weighted token represents the whole suffix
    padding = context.shape[1] - length
    if padding <= 1:
        return context, bias
    if bias is None:
        bias = context.new_zeros((1, 1, 1, length + 1))
    else:
        bias = bias[..., :length + 1].to(context.dtype).clone()
    bias[..., -1] = math.log(padding)
    return context[:, :length + 1], bias


def _flatten_causal(vae) -> None:
    # a single image is the first frame of a causal video, every 3d conv sees zero padding in time and only its last
    # temporal kernel slice touches data, so it runs as a 2d conv (same result, a third of the work)
    from diffusers.models.autoencoders.autoencoder_kl_wan import WanCausalConv3d

    for m in vae.modules():
        if isinstance(m, WanCausalConv3d) and m._padding[4] == m.kernel_size[0] - 1:

            def fwd(x, cache_x=None, m=m):
                if cache_x is None and x.shape[2] == 1:
                    left, right, top, bottom = m._padding[:4]
                    frame = x[:, :, 0]
                    if left != right or top != bottom:
                        frame = F.pad(frame, (left, right, top, bottom))
                        top = left = 0
                    return F.conv2d(frame, m.weight[:, :, -1], m.bias, m.stride[1:], (top, left))[:, :, None]
                return WanCausalConv3d.forward(m, x, cache_x)

            m.forward = fwd


def _inserted_blocks(path: Path, prefix: str, n: int, base: int = 28) -> list[int]:
    # llama pro style depth expansion: every added block is a copy placed right after its source block (zeroed
    # output projections, only the copies trained), so the later block of each look alike pair is the added one
    if n <= base:
        return []
    want = n - base
    try:
        sims = []
        with safe_open(str(path), framework="pt", device="cpu") as f:
            a = f.get_tensor(f"{prefix}blocks.0.self_attn.q_proj.weight").float().flatten()
            for j in range(1, n):
                b = f.get_tensor(f"{prefix}blocks.{j}.self_attn.q_proj.weight").float().flatten()
                sims.append((float(F.cosine_similarity(a, b, dim=0)), j))
                a = b
        top = sorted(sims, reverse=True)[:want]
        if top[-1][0] < 0.5:
            log.info("anima %d blocks: no clear depth expansion copies, layer skip off", n)
            return []
        found = sorted(j for _, j in top)
    except KeyError:
        return []
    log.info("anima %d blocks: added blocks %s", n, found)
    return found


def _find_sibling(model_path: Path, folder: str, prefer: list[str], check) -> Path | None:
    cands = []
    for root in {model_path.parent.parent, model_path.parent}:
        d = root / folder
        if d.is_dir():
            cands += sorted(d.rglob("*.safetensors"))
    cands.sort(key=lambda p: min([i for i, s in enumerate(prefer) if s in p.name.lower()] or [99]))
    for c in cands:
        try:
            if check(_keys(c)) is not None:
                return c
        except Exception:
            continue
    return None


class AnimaEngine(Engine):
    family = "anima"
    supports_latents = True
    latent_scale = 8
    size_multiple = 16
    latent_space = "wan21"

    def __init__(self, device: str | None = None):
        self.device = torch.device(device) if device else devices.get()
        if self.device.type != "cpu" and devices.bf16_ok():
            self.dtype = torch.bfloat16
        elif self.device.type == "cuda":
            self.dtype = torch.float16
        else:
            # the wan vae overflows in fp16, keep te/vae in fp32 when bf16 is missing
            self.dtype = torch.float32
        self.tok: AnimaTokenizer | None = None
        self.dit: AnimaDiT | None = None
        self.dit_src: tuple[Path, str] | None = None
        self.te = None
        self.te_src: tuple[Path, str] | None = None
        self.vae = None
        self.vae_src: tuple[Path, str] | None = None
        self.applied: list[tuple[str, float]] = []
        self.touched_dit: set[str] = set()
        self.touched_te: set[str] = set()
        self.te_park: mem.Parked | None = None
        self.vae_park: mem.Parked | None = None
        self.dit_park: mem.Parked | None = None
        self.stream: mem.Streamed | None = None
        self.mlx = None
        self.offload: tuple[str, bool] | None = None
        self._cond: dict[tuple, tuple[torch.Tensor, torch.Tensor | None, int]] = {}
        self.last_latents: torch.Tensor | None = None
        self.fp16_ok = True
        self.compile_ok = True
        self.vae_fp16_ok = True
        # anima-2.9b: indices of the blocks it added to the base 28
        self.inserted: list[int] | None = None
        self.vae2x = None
        self.vae2x_park: mem.Parked | None = None

    def _dit_dtype(self) -> torch.dtype:
        # fp16 with fp16 accumulation is ~20% faster than bf16 on ampere consumer cards,
        # apple gpus have no fast bf16 path at all. the residual stream stays fp32 either way
        if self.fp16_ok and ((self.device.type == "cuda" and optim.enabled()) or self.device.type == "mps"):
            return torch.float16
        return self.dtype

    def _vae_dtype(self) -> torch.dtype:
        # apple gpus decode fp16 ~15% faster than bf16 and closer to fp32, overflow falls back in _vae_call
        if self.device.type == "mps" and self.vae_fp16_ok:
            return torch.float16
        return self.dtype

    def _vae_call(self, fn) -> torch.Tensor:
        out = fn(self.vae.dtype)
        if self.vae.dtype == torch.float16 and self.dtype != torch.float16 and not torch.isfinite(out).all():
            log.warning("wan vae fp16 overflow, falling back to %s", self.dtype)
            self.vae_fp16_ok = False
            self.vae.to(self.dtype)
            out = fn(self.dtype)
        return out

    def samplers(self) -> list[str]:
        return list(SAMPLERS)

    def schedulers(self) -> list[str]:
        return list(SCHEDULERS)

    def unload(self) -> None:
        self.dit = self.te = self.vae = self.vae2x = None
        self.te_park = self.vae_park = self.dit_park = self.stream = self.mlx = self.vae2x_park = None
        self.offload = None
        self._cond.clear()
        self.last_latents = None
        previews.unload()
        self.dit_src = self.te_src = self.vae_src = None
        self.applied = []
        self.touched_dit.clear()
        self.touched_te.clear()
        gc.collect()
        devices.empty_cache(release=True)

    def _parks(self) -> bool:
        return self.device.type == "cuda" or bool(self.offload and self.offload[0])

    def _ensure_models(self, req: SampleRequest, ctx: RunContext) -> None:
        mpath = Path(ctx.resolve(req.model))
        mkeys = _keys(mpath)
        dp = _dit_prefix(mkeys)
        if dp is None:
            raise ValueError(f"{mpath.name} is not an anima model")
        mode = mem.offload_mode()
        # sequential offload asks for the least memory, mlx keeps the whole dit resident
        use_mlx = optim.use_mlx() and mode != "sequential"
        if self.offload is not None and self.offload != (mode, use_mlx):
            self.unload()
        self.offload = (mode, use_mlx)
        if self.dit_src != (mpath, dp):
            self.dit = self.dit_park = self.stream = self.mlx = None
            self.touched_dit.clear()
            self._cond.clear()
            mem.flush()
            ctx.progress("load", 0, 1, None)
            ex = ("text_encoders.", "vae.", "first_stage_model.") if dp == "" else ()
            sd = _load(mpath, dp, device="cpu" if use_mlx else self.device, skip=("pos_embedder.",), dtype=self._dit_dtype(), exclude=ex)
            with torch.device("meta"):
                m = AnimaDiT(**_dit_config(sd))
            m.load_state_dict(sd, strict=True, assign=True)
            self.inserted = None
            del sd
            m.eval().requires_grad_(False)
            if use_mlx:
                from .mlx_dit import MlxDiT

                # the blocks move to mlx and stay meta in torch, the llm adapter keeps running on mps
                self.mlx = MlxDiT(m)
                self.dit = m
                m.llm_adapter.to(self.device)
            else:
                self.dit = m.to(self.device)
                if mode == "sequential":
                    self.stream = mem.Streamed(self.dit.blocks)
                elif mode == "model":
                    self.dit_park = mem.Parked(self.dit, pin=False)
            self.dit_src = (mpath, dp)
            self._restore_all()
            mem.flush()
        if self.inserted is None and (req.layer_skip or req.pag_scale):
            self.inserted = _inserted_blocks(mpath, dp, len(self.dit.blocks))

        tpath, tp, bad = None, None, None
        if req.text_encoder:
            tpath = Path(ctx.resolve(req.text_encoder))
            tp = _te_prefix(_keys(tpath))
            if tp is None:
                bad = tpath.name
        if tp is None and _te_prefix(mkeys) is not None:
            tpath, tp = mpath, _te_prefix(mkeys)
        if tp is None:
            tpath = _find_sibling(mpath, "text_encoders", ["qwen_3_06b", "qwen3", "anima"], _te_prefix)
            tp = _te_prefix(_keys(tpath)) if tpath else None
        if tp is None:
            if bad:
                raise ValueError(f"{bad} is not the qwen3 0.6b text encoder anima needs")
            from ...assets import Missing

            raise Missing("anima needs a qwen3 0.6b text encoder", ["anima_te"])
        if self.te_src != (tpath, tp):
            self.te = self.te_park = None
            self.touched_te.clear()
            self._cond.clear()
            mem.flush()
            self.te = build_qwen3(_load(tpath, tp, dtype=self.dtype), self.dtype)
            if self._parks():
                self.te_park = mem.Parked(self.te)
                self.te_park.on_gpu = True
                self.te_park.park()
            else:
                mem.to_gpu(self.te, dev=self.device)
            self.te_src = (tpath, tp)
            self._restore_all()

        if req.vae:
            vpath = Path(ctx.resolve(req.vae))
            vp = _vae_prefix(_keys(vpath))
        elif _vae_prefix(mkeys) is not None and dp != "":
            vpath, vp = mpath, _vae_prefix(mkeys)
        else:
            vpath = _find_sibling(mpath, "vae", ["qwen_image", "wan_2.1", "wan2.1", "wan"], _vae_prefix)
            if vpath is None:
                from ...assets import Missing

                raise Missing("anima needs the qwen image / wan 2.1 vae", ["anima_vae"])
            vp = _vae_prefix(_keys(vpath))
        if vp is None:
            raise ValueError(f"{vpath.name} is not a wan/qwen-image vae")
        if self.vae_src != (vpath, vp):
            from diffusers import AutoencoderKLWan
            from diffusers.loaders.single_file_utils import convert_wan_vae_to_diffusers

            self.vae = self.vae_park = None
            sd = convert_wan_vae_to_diffusers(_load(vpath, vp, dtype=self._vae_dtype()))
            with torch.device("meta"):
                v = AutoencoderKLWan()
            v.load_state_dict(sd, strict=True, assign=True)
            del sd
            self.vae = v.eval().requires_grad_(False)
            self.vae.enable_slicing()
            _flatten_causal(self.vae)
            if self._parks():
                self.vae_park = mem.Parked(self.vae)
                self.vae_park.on_gpu = True
                self.vae_park.park()
            else:
                mem.to_gpu(self.vae, dev=self.device)
            self.vae_src = (vpath, vp)

        if self.tok is None:
            self.tok = AnimaTokenizer()

    def _restore_all(self) -> None:
        if self.touched_dit and self.dit is not None:
            path, p = self.dit_src
            params = dict(self.dit.named_parameters())
            with safe_open(str(path), framework="pt", device="cpu") as f:
                for n in self.touched_dit:
                    if self.mlx is not None and n in self.mlx:
                        self.mlx.set(n, f.get_tensor(p + n))
                    else:
                        params[n].data.copy_(f.get_tensor(p + n).to(params[n].dtype))
        if self.touched_te and self.te is not None:
            path, p = self.te_src
            params = dict(self.te.named_parameters())
            with safe_open(str(path), framework="pt", device="cpu") as f:
                for n in self.touched_te:
                    params[n].data.copy_(f.get_tensor(p + "model." + n).to(params[n].dtype))
        self.touched_dit.clear()
        self.touched_te.clear()
        self.applied = []

    def _apply_loras(self, loras: list[tuple[str, float]], ctx: RunContext) -> None:
        want = [(i, float(s)) for i, s in loras if s != 0]
        if want == self.applied:
            return
        self._cond.clear()
        self._restore_all()
        if not want:
            return
        dparams = {n: p for n, p in self.dit.named_parameters() if n.endswith(".weight") and p.ndim == 2}
        tparams = {n: p for n, p in self.te.named_parameters() if n.endswith(".weight") and p.ndim == 2}
        dt = {n: lora_mod.dit_aliases(n) for n in dparams}
        tt = {n: lora_mod.te_aliases(n) for n in tparams}
        for lid, strength in want:
            sd = lora_mod.read_lora(Path(ctx.resolve(lid)))
            hits_d, _ = lora_mod.lora_deltas(sd, dt)
            hits_t, _ = lora_mod.lora_deltas(sd, tt)
            if not hits_d and not hits_t:
                log.warning("lora %s: no matching keys for anima", lid)
            for n, h in hits_d.items():
                if self.mlx is not None and n in self.mlx:
                    self.mlx.add(n, *lora_mod.factors(h, strength))
                else:
                    lora_mod.apply_delta(dparams[n], h, strength)
                self.touched_dit.add(n)
            for n, h in hits_t.items():
                lora_mod.apply_delta(tparams[n], h, strength)
                self.touched_te.add(n)
            log.info("lora %s: %d dit + %d te layers", lid, len(hits_d), len(hits_t))
        self.applied = want

    @torch.no_grad()
    def _encode_prompts(self, prompts: list[str]) -> list[tuple[torch.Tensor, torch.Tensor | None, int]]:
        # (context, log weight bias over its tokens or None). comfy only scales the adapter output by the weights,
        # which the dit's k_norm cancels on the keys, so weights also go in as cross attention logit offsets
        sig = tuple(self.applied)
        todo = [p for p in dict.fromkeys(prompts) if (p, sig) not in self._cond]
        if todo:
            gpu = self.te_park is not None
            if gpu:
                self.te_park.gpu()
            try:
                tokens = [self.tok(p) for p in todo]
                hidden = encode_qwen_batch(self.te, [q for q, _, _ in tokens], self.device)
            finally:
                if gpu:
                    self.te_park.park()
            for p, h, (_, t, w) in zip(todo, hidden, tokens):
                ids = torch.tensor([t], device=self.device)
                ddt = next(self.dit.parameters()).dtype
                wt = torch.tensor([w], device=self.device, dtype=ddt)
                if len(self._cond) >= 8:
                    self._cond.pop(next(iter(self._cond)))
                weighted = any(x != 1.0 for x in w)
                c = self.dit.encode_text(h.to(ddt), ids, wt if weighted else None)
                bias = None
                if weighted:
                    bias = torch.zeros(1, c.shape[1], device=self.device)
                    bias[0, : len(w)] = torch.tensor(w, device=self.device).clamp_min(1e-4).log()
                self._cond[(p, sig)] = (c, bias, len(t))
        return [self._cond[(p, sig)] for p in prompts]

    def _vae_on(self) -> None:
        if self.dit_park is not None:
            self.dit_park.park()
        if self.vae_park is not None:
            self.vae_park.gpu()

    def _vae_off(self) -> None:
        if self.vae_park is not None:
            self.vae_park.park()

    def _dit_on(self) -> None:
        if self.dit_park is not None:
            self.dit_park.gpu()

    def _norm(self, z):
        m = torch.tensor(LATENT_MEAN, device=z.device).view(1, 16, 1, 1, 1)
        s = torch.tensor(LATENT_STD, device=z.device).view(1, 16, 1, 1, 1)
        return (z - m) / s

    def _denorm(self, z):
        m = torch.tensor(LATENT_MEAN, device=z.device).view(1, 16, 1, 1, 1)
        s = torch.tensor(LATENT_STD, device=z.device).view(1, 16, 1, 1, 1)
        return z * s + m

    @torch.no_grad()
    def _vae_encode(self, imgs: list[Image.Image], w: int, h: int) -> torch.Tensor:
        arr = []
        for im in imgs:
            im = im.convert("RGB")
            if im.size != (w, h):
                im = im.resize((w, h), Image.LANCZOS)
            arr.append(torch.from_numpy(np.asarray(im).copy()).permute(2, 0, 1).float() / 127.5 - 1)
        x = torch.stack(arr)[:, :, None].to(self.device)
        del arr
        self._vae_on()
        try:
            self._tiling(w, h)
            z = self._vae_call(lambda dt: self.vae.encode(x.to(dt)).latent_dist.mode())
        finally:
            del x
            self._vae_off()
        return self._norm(z.float())

    def _tiling(self, w: int, h: int) -> None:
        if w * h > 640 * 640:
            self.vae.enable_tiling(512, 512, 448, 448)
        else:
            self.vae.disable_tiling()

    def _pag_block(self) -> int:
        # safe pag perturbs block 18 of the base 28
        n = len(self.dit.blocks)
        if self.inserted:
            keep = [j for j in range(n) if j not in set(self.inserted)]
            return keep[min(18, len(keep) - 1)]
        return min(n - 1, round(18 * n / 28))

    def _get_vae2x(self):
        if self.vae2x is None:
            from diffusers import AutoencoderKLWan
            from diffusers.loaders.single_file_utils import convert_wan_vae_to_diffusers

            from ... import assets

            path = assets.local_path("wan_vae_2x")
            if path is None:
                raise assets.Missing("the 2x decoder isn't downloaded", ["wan_vae_2x"])
            sd = convert_wan_vae_to_diffusers(_load(path, _vae_prefix(_keys(path)) or "", dtype=self._vae_dtype()))
            ch = next((v.shape[0] for k, v in sd.items() if k.endswith("decoder.conv_out.weight")), 12)
            with torch.device("meta"):
                v = AutoencoderKLWan(out_channels=ch)
            v.load_state_dict(sd, strict=False, assign=True)
            del sd
            v = v.eval().requires_grad_(False)
            v.enable_slicing()
            _flatten_causal(v)
            if self._parks():
                self.vae2x_park = mem.Parked(v)
                self.vae2x_park.on_gpu = True
                self.vae2x_park.park()
            else:
                mem.to_gpu(v, dev=self.device)
            self.vae2x = v
        return self.vae2x

    @torch.no_grad()
    def _vae_decode(self, z: torch.Tensor, w: int, h: int, ctx: RunContext | None = None, x2: bool = False) -> list[Image.Image]:
        if x2:
            return self._vae_decode_2x(z, w, h, ctx)
        mem.flush()
        self._vae_on()
        out = []
        # tiled decodes run the decoder per tile, a cancel stops between them
        stop = self.vae.decoder.register_forward_pre_hook(lambda *_: poll())
        try:
            self._tiling(w, h)
            n = z.shape[0]
            for i in range(n):
                if ctx:
                    ctx.progress("decode", i, n, None)
                zi = self._denorm(z[i : i + 1].to(self.device))
                x = self._vae_call(lambda dt: self.vae.decode(zi.to(dt)).sample)
                x = ((x[0, :, 0].float().clamp(-1, 1) + 1) * 127.5).round().byte().permute(1, 2, 0).cpu().numpy()
                out.append(Image.fromarray(x))
            if ctx:
                ctx.progress("decode", n, n, None)
        finally:
            stop.remove()
            self._vae_off()
            mem.flush()
        return out

    @torch.no_grad()
    def _vae_decode_2x(self, z: torch.Tensor, w: int, h: int, ctx: RunContext | None = None) -> list[Image.Image]:
        # spacepxl's 2x decoder emits 12 channels that pixel shuffle to rgb at twice the size, downscaled back to
        # the requested size it is a supersampled decode without the wan speckle
        vae = self._get_vae2x()
        mem.flush()
        if self.dit_park is not None:
            self.dit_park.park()
        if self.vae2x_park is not None:
            self.vae2x_park.gpu()
        out = []
        try:
            if w * h > 640 * 640:
                vae.enable_tiling(512, 512, 448, 448)
            else:
                vae.disable_tiling()
            n = z.shape[0]
            for i in range(n):
                if ctx:
                    ctx.progress("decode", i, n, None)
                zi = self._denorm(z[i : i + 1].to(self.device))
                x = vae.decode(zi.to(vae.dtype)).sample
                if not torch.isfinite(x).all():
                    vae.to(torch.float32)
                    x = vae.decode(zi.float()).sample
                x = F.pixel_shuffle(x[:, :, 0].float(), 2)
                x = ((x[0].clamp(-1, 1) + 1) * 127.5).round().byte().permute(1, 2, 0).cpu().numpy()
                out.append(Image.fromarray(x).resize((w, h), Image.LANCZOS))
            if ctx:
                ctx.progress("decode", n, n, None)
        finally:
            if self.vae2x_park is not None:
                self.vae2x_park.park()
            mem.flush()
        return out

    def _preview(self, x0: torch.Tensor) -> Image.Image | None:
        return previews.wan_preview(x0, rgb_factors=RGB_FACTORS, rgb_bias=RGB_BIAS)

    @torch.no_grad()
    def sample(self, req: SampleRequest, ctx: RunContext) -> list[Image.Image]:
        ctx.check()
        self._ensure_models(req, ctx)
        self._apply_loras(req.loras, ctx)
        want = self._dit_dtype()
        if next(self.dit.parameters()).dtype != want:
            self.dit.to(want)
            if self.mlx is not None:
                self.mlx.to(want)
            self._cond.clear()
        # streamed blocks swap their weights in hooks, which compiled graphs can't follow
        compile_on = optim.compile_dit() and self.compile_ok and self.stream is None and self.mlx is None
        if self.dit.compiled != compile_on:
            self.dit.compile_blocks(compile_on)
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
        nag_scale = float(req.nag_scale or 0.0)
        self._dit_on()
        enc = self._encode_prompts([req.prompt, req.negative or ""] if use_cfg or nag_scale > 0 else [req.prompt])
        L = max(c.shape[1] for c, _, _ in enc)
        conds = [F.pad(c, (0, 0, 0, L - c.shape[1])) if c.shape[1] < L else c for c, _, _ in enc]
        biases = [F.pad(b_, (0, L - b_.shape[1])) if b_ is not None and b_.shape[1] < L else b_ for _, b_, _ in enc]
        lengths = {"c": enc[0][2], "u": enc[-1][2]}
        n_ctx = 2 if use_cfg else 1
        rows = {"c": conds[0].expand(bs, -1, -1), "u": conds[-1].expand(bs, -1, -1)}
        brows = None
        if any(b_ is not None for b_ in biases[:n_ctx]):
            zero = torch.zeros(1, L, device=self.device)
            brows = {k: (zero if b_ is None else b_).expand(bs, -1)[:, None, None, :] for k, b_ in (("c", biases[0]), ("u", biases[-1]))}
        nag = None
        if nag_scale > 0:
            nb = biases[1]
            nag = (conds[1].expand(bs, -1, -1), None if nb is None else nb.expand(bs, -1)[:, None, None, :], nag_scale, 2.5, 0.5)

        sched = FlowSchedule(float(getattr(req, "shift", None) or DEFAULT_SHIFT))
        seed = int(req.seed) & 0xFFFFFFFFFFFFFFFF
        gen = torch.Generator().manual_seed(seed)
        noise = torch.randn((bs, 16, 1, lh, lw), generator=gen, dtype=torch.float32)
        if req.variation_seed is not None and req.phase == "sample":
            vg = torch.Generator().manual_seed(int(req.variation_seed) & 0xFFFFFFFFFFFFFFFF)
            noise = slerp(noise, torch.randn(noise.shape, generator=vg, dtype=torch.float32), float(req.variation_strength))
        noise = noise.to(self.device)

        orig = None
        mask = None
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
        if orig is not None:
            x = sigmas[0].item() * noise + (1 - sigmas[0].item()) * orig
        else:
            x = noise * sigmas[0].item()
            orig = torch.zeros_like(noise) if mask is not None else None

        self._dit_on()
        dit = self.mlx or self.dit
        ddt = [next(self.dit.parameters()).dtype]
        prompt_kv = PromptKV() if self.mlx is None and not self.offload[0] and total > 1 else None
        batches = {}
        nag_ready = {}
        rescale = float(req.cfg_rescale or 0.0)
        progress_phase = req.phase

        def run(xin: torch.Tensor, sigma: float, kinds: list[str], ng) -> torch.Tensor:
            # rows: c cond, u uncond, p cond through the pag perturbed block
            keys = tuple("u" if k == "u" else "c" for k in kinds)
            key = (ddt[0], keys)
            if key not in batches:
                c = (rows[keys[0]] if len(keys) == 1 else torch.cat([rows[k] for k in keys])).to(ddt[0])
                bb = None if brows is None else brows[keys[0]] if len(keys) == 1 else torch.cat([brows[k] for k in keys])
                if self.mlx is None and (self.device.type != "cuda" or bb is not None):
                    c, bb = _compact_context(c, bb, max(lengths[k] for k in keys))
                batches[key] = c, bb
            c, bb = batches[key]
            if ng is not None:
                if ddt[0] not in nag_ready:
                    nc, nb = ng[0].to(ddt[0]), ng[1]
                    if self.mlx is None and (self.device.type != "cuda" or nb is not None):
                        nc, nb = _compact_context(nc, nb, lengths["u"])
                    nag_ready[ddt[0]] = (nc, nb, *ng[2:])
                ng = nag_ready[ddt[0]]
            dit.pag_rows = bs if "p" in kinds else 0
            if self.mlx is not None:
                return self.mlx(xin.to(ddt[0]), sigma, c, bb, ng, padding=L - max(lengths[k] for k in keys),
                                nag_padding=L - lengths["u"], share_pag=True)
            t = torch.full((xin.shape[0],), sigma, device=xin.device, dtype=torch.float32)
            try:
                return dit(xin.to(ddt[0]), t, c, bb, ng, prompt_kv).float()
            except Exception:
                if not dit.compiled:
                    raise
                log.exception("compiled anima blocks failed, running eager")
                self.compile_ok = False
                dit.compile_blocks(False)
                return dit(xin.to(ddt[0]), t, c, bb, ng, prompt_kv).float()

        lie = guidance.detail_schedule(total, float(req.detail)) if req.detail else None
        pag = float(req.pag_scale or 0.0)
        dit.pag_block = self._pag_block() if pag else -1
        skip = tuple(self.inserted or ()) if req.layer_skip else ()

        def model(xc: torch.Tensor, sigma: float, i: int) -> torch.Tensor:
            ctx.check()
            if dit.cache is not None:
                dit.cache.window(i, total)
            reuse = False
            if gcache is not None:
                gcache.window(i, total, sigma)
                reuse = gcache.reuse
                if dit.cache is not None:
                    dit.cache.bypass = reuse
            if mask is not None:
                xc = xc * mask + (sigma * noise + (1 - sigma) * orig) * (1 - mask)
            s = sigma * (1 - float(lie[min(i, total - 1)])) if lie is not None else sigma
            # safe pag on the first 70%, the 2.9b's added blocks sit out the layout steps
            kinds = ["c"] + (["u"] if use_cfg and not reuse else []) + (["p"] if pag and i < total * 0.7 else [])
            if dit.forecast is not None:
                dit.forecast.step(i, kinds)
            dit.skip = skip if sigma > 0.75 else ()
            xin = xc if len(kinds) == 1 else xc.repeat(len(kinds), 1, 1, 1, 1)
            # nag acts on the layout steps, the first half
            ng = nag if nag is not None and i < total * 0.5 else None
            v = run(xin, s, kinds, ng)
            if ddt[0] == torch.float16 and not torch.isfinite(v).all():
                log.warning("anima fp16 overflow, falling back to %s", self.dtype)
                self.fp16_ok = False
                dit.to(self.dtype)
                ddt[0] = self.dtype
                if dit.forecast is not None:
                    dit.forecast.reset()
                v = run(xin, s, kinds, ng)
            d = xin - v * s
            dc = d[:bs]
            du = None
            if "u" in kinds:
                du = d[bs : 2 * bs]
                if gcache is not None:
                    gcache.delta = dc - du
            elif reuse:
                du = dc - gcache.delta
            if du is not None:
                out = guidance.apg(dc, du, cfg) if req.apg else du + (dc - du) * cfg
                if rescale > 0:
                    out = guidance.rescale(out, dc, xc, s, rescale)
            else:
                out = dc
            model.uncond = du if du is not None else dc
            if "p" in kinds:
                out = out + (dc - d[-bs:]) * pag
                dims = (1, 2, 3, 4)
                out = out * (0.2 * dc.std(dim=dims, keepdim=True) / out.std(dim=dims, keepdim=True).clamp_min(1e-8) + 0.8)
            if mask is not None:
                out = out * mask + orig * (1 - mask)
            prev = None
            if ctx.should_preview(i + 1, total):
                try:
                    prev = self._preview(out)
                except Exception:
                    prev = None
            ctx.progress(progress_phase, i + 1, total, prev)
            return out

        # step_cache 1 light, 2 fast: relative change of block 0's residual still treated as unchanged, 3 forecasts
        # the whole block stack (spectrum), measured ~1.75x on anima at 30 steps
        level = int(req.step_cache)
        dit.cache = StepCache({1: 0.08, 2: 0.15}[level]) if level in (1, 2) else None
        dit.forecast = Forecast(total) if level >= 3 and total >= 12 else None
        # guidance interval: below sigma 0.5 cond and uncond agree (cos ~0.997), the last direction is reused
        floor = 0.5 if req.guidance_interval else None
        gcache = GuidanceCache(int(req.cfg_cache), floor) if (req.cfg_cache >= 1 or floor) and use_cfg else None
        if self.mlx is not None:
            self.mlx.begin_sample()
        try:
            x = sample(req.sampler, model, x, sigmas.to(torch.float32), sched, seed)
        finally:
            if dit.cache is not None:
                log.info("step cache reused %d of %d steps", dit.cache.hits, total)
            if dit.forecast is not None:
                log.info("forecast skipped %d of %d steps", dit.forecast.hits, total)
            if gcache is not None:
                log.info("guidance cache reused %d of %d steps", gcache.hits, total)
            dit.cache = dit.cache_rest = dit.forecast = None
            dit.skip, dit.pag_block, dit.pag_rows = (), -1, 0
            if self.mlx is not None:
                self.mlx.end_sample()
        if mask is not None:
            x = x * mask + orig * (1 - mask)
        ctx.check()
        if req.keep_latents:
            self.last_latents = x.to("cpu", torch.float32)
        if not req.decode:
            return []
        return self._vae_decode(x, w, h, ctx, req.vae_2x)
