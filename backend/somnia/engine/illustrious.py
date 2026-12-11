from __future__ import annotations

import logging
import math
import re
import threading
from dataclasses import dataclass, field

import numpy as np
import torch
from PIL import Image

from . import device, guidance, ksampling, mem, previews
from .base import Engine, RunContext, SampleRequest, poll
from .ksampling import SAMPLERS, SCHEDULERS
from .noise import A1111Noise, slerp
from .stepcache import GuidanceCache, StepCache, attach_unet

HF_CACHE = str(previews.HF_CACHE)
log = logging.getLogger(__name__)



_re_attention = re.compile(r"\\\(|\\\)|\\\[|\\]|\\\\|\\|\(|\[|:\s*([+-]?[.\d]+)\s*\)|\)|]|[^\\()\[\]:]+|:")
_re_break = re.compile(r"\s*\bBREAK\b\s*", re.S)


def parse_attention(text: str) -> list[tuple[str, float]]:
    res: list[list] = []
    rb: list[int] = []
    sb: list[int] = []

    def mul(start: int, m: float) -> None:
        for p in range(start, len(res)):
            if res[p][1] >= 0:
                res[p][1] *= m

    for m in _re_attention.finditer(text):
        t = m.group(0)
        w = m.group(1)
        if t.startswith("\\"):
            res.append([t[1:], 1.0])
        elif t == "(":
            rb.append(len(res))
        elif t == "[":
            sb.append(len(res))
        elif w is not None and rb:
            try:
                mul(rb.pop(), float(w))
            except ValueError:
                pass
        elif t == ")" and rb:
            mul(rb.pop(), 1.1)
        elif t == "]" and sb:
            mul(sb.pop(), 1 / 1.1)
        else:
            for i, part in enumerate(_re_break.split(t)):
                if i > 0:
                    res.append(["", -1.0])
                if part:
                    res.append([part, 1.0])
    for p in rb:
        mul(p, 1.1)
    for p in sb:
        mul(p, 1 / 1.1)
    out: list[tuple[str, float]] = []
    for t, w in res:
        if out and out[-1][1] == w and w >= 0:
            out[-1] = (out[-1][0] + t, w)
        else:
            out.append((t, w))
    return out


_re_emb = re.compile(r"embedding:([^\s,()\[\]:]+)", re.I)
_re_item = re.compile(r"^(\s*[(\[]*\s*)([^\s,()\[\]:]+)(\s*(?::\s*[+-]?[.\d]+\s*)?[)\]]*\s*)$")


def find_embeddings(text: str, names: set[str], bare: set[str]) -> set[str]:
    # `embedding:name` anywhere, or a comma separated item that is exactly an embedding name
    found = {m.group(1).lower() for m in _re_emb.finditer(text) if m.group(1).lower() in names}
    for piece in re.split(r"[,\n]", text):
        m = _re_item.match(piece)
        if m and m.group(2).lower() in bare:
            found.add(m.group(2).lower())
    return found


def expand_embeddings(text: str, sub: dict[str, str], bare: set[str]) -> str:
    if not sub:
        return text
    text = _re_emb.sub(lambda m: sub.get(m.group(1).lower()) or m.group(0), text)
    parts = re.split(r"([,\n])", text)
    for i in range(0, len(parts), 2):
        m = _re_item.match(parts[i])
        if m and m.group(2).lower() in bare and sub.get(m.group(2).lower()):
            parts[i] = m.group(1) + sub[m.group(2).lower()] + m.group(3)
    return "".join(parts)


def _read_embedding(path) -> dict[str, torch.Tensor] | None:
    path = str(path)
    if path.lower().endswith(".safetensors"):
        from safetensors.torch import load_file

        sd = load_file(path)
    else:
        sd = torch.load(path, map_location="cpu", weights_only=True)
    if not isinstance(sd, dict) or "clip_l" not in sd or "clip_g" not in sd:
        return None
    return {"clip_l": sd["clip_l"], "clip_g": sd["clip_g"]}


_fix_vae = None


def _fp16_vae():
    global _fix_vae
    if _fix_vae is None:
        from .. import assets

        p = assets.local_path("sdxl_vae_fix")
        # offered as an asset, upcast decode until it is downloaded
        if p is None:
            return None
        try:
            from diffusers import AutoencoderKL

            src = str(p) if p.is_dir() else "madebyollin/sdxl-vae-fp16-fix"
            _fix_vae = AutoencoderKL.from_pretrained(src, torch_dtype=device.half(), cache_dir=HF_CACHE, local_files_only=True)
            _fix_vae.register_to_config(force_upcast=False)
        except Exception:
            _fix_vae = False
    return _fix_vae or None


def cap_vram(margin_mb: int = 384) -> None:
    if not device.is_cuda():
        return
    free, total = torch.cuda.mem_get_info()
    frac = (free + torch.cuda.memory_reserved() - margin_mb * 2**20) / total
    torch.cuda.set_per_process_memory_fraction(min(1.0, max(0.3, frac)))


def _tile_count(vae, lat: torch.Tensor) -> int:
    if not getattr(vae, "use_tiling", False):
        return 1
    tl = vae.tile_latent_min_size
    if lat.shape[-1] <= tl and lat.shape[-2] <= tl:
        return 1
    ov = int(tl * (1 - vae.tile_overlap_factor))
    return math.ceil(lat.shape[-2] / ov) * math.ceil(lat.shape[-1] / ov)


@torch.no_grad()
def decode_latents(vae, latents: torch.Tensor, progress=None) -> list[Image.Image]:
    h, w = latents.shape[-2] * 8, latents.shape[-1] * 8
    # untiled is ~35% faster, past ~1.3 mp its mid block attention starts swapping on unified memory
    roomy = (device.unified() and device.system_memory() >= 24 * 2**30) or (device.is_cuda() and not mem.tight())
    big = w * h > (1160 * 1160 if roomy else 800 * 800)
    out: list[Image.Image] = []
    n = latents.shape[0]
    state = {"k": 0, "total": 1}

    def hook(*_):
        state["k"] += 1
        if progress:
            progress(min(state["k"], state["total"]), state["total"])

    # an offloaded vae sits on the cpu (or meta when sequential) until its hooks move it, inputs go to the execution device
    dev = device.get() if hasattr(vae, "_hf_hook") or vae.device.type == "meta" else vae.device
    handle = vae.decoder.register_forward_hook(hook)
    try:
        for i in range(n):
            lat = latents[i : i + 1].to(dev) / vae.config.scaling_factor
            x = None
            for attempt in range(2):
                try:
                    if big or attempt:
                        vae.enable_tiling()
                    else:
                        vae.disable_tiling()
                    per = _tile_count(vae, lat)
                    state["k"], state["total"] = i * per, n * per
                    x = vae.decode(lat.to(vae.dtype)).sample
                    if vae.dtype == torch.float16 and not torch.isfinite(x).all():
                        del x
                        vae.to(torch.float32)
                        try:
                            x = vae.decode(lat.float()).sample
                        finally:
                            vae.to(torch.float16)
                    break
                except (torch.OutOfMemoryError, RuntimeError) as e:
                    # mps reports oom as a plain RuntimeError
                    if not isinstance(e, torch.OutOfMemoryError) and "out of memory" not in str(e).lower():
                        raise
                    x = None
                    mem.flush()
                    if attempt:
                        raise
            x = (x[0].float() / 2 + 0.5).clamp(0, 1).mul(255).round().byte().permute(1, 2, 0).cpu().numpy()
            out.append(Image.fromarray(x))
            del x, lat
    finally:
        handle.remove()
        vae.disable_tiling()
    return out


def _offload(pipe, mode: str) -> None:
    dev = device.get()
    if mode == "sequential":
        pipe.enable_sequential_cpu_offload(device=dev)
    else:
        pipe.enable_model_cpu_offload(device=dev)


@dataclass
class _Loaded:
    id: str
    pipe: object
    base_vae: object
    vae_id: str | None = None
    loras: dict[str, str] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    # lora id -> weight merged into the unet weights (unfused lora layers cost ~25% per step)
    fused: dict[str, float] = field(default_factory=dict)
    path: str = ""
    offload: str = ""
    te: list = field(default_factory=list)
    # lowercase embedding name -> space separated tokens ("" when it failed to load)
    embeds: dict[str, str] = field(default_factory=dict)
    packed_attention: bool = False


class IllustriousEngine(Engine):
    family = "illustrious"
    supports_latents = True
    latent_scale = 8

    def __init__(self) -> None:
        self._cur: _Loaded | None = None
        self._vaes: dict[str, object] = {}
        self._cond: dict[tuple, tuple] = {}
        self._lock = threading.RLock()
        self.last_latents: torch.Tensor | None = None

    def samplers(self) -> list[str]:
        return list(SAMPLERS)

    def schedulers(self) -> list[str]:
        return list(SCHEDULERS)

    def loaded_model(self) -> str | None:
        return self._cur.id if self._cur else None

    def _free(self, ld: _Loaded | None) -> None:
        if ld is None:
            return
        try:
            if ld.offload:
                ld.pipe.remove_all_hooks()
        except Exception:
            pass
        ld.te.clear()
        ld.pipe = ld.base_vae = None
        mem.flush(release=True)

    def unload(self) -> None:
        with self._lock:
            self._free(self._cur)
            self._cur = None
            self._cond.clear()
            self._vaes.clear()
            self.last_latents = None
            if _fix_vae:
                _fix_vae.to("cpu")
            previews.unload()
            mem.flush()

    def _load(self, model_id: str, ctx: RunContext) -> _Loaded:
        from diffusers import StableDiffusionXLPipeline
        from diffusers.models.attention_processor import AttnProcessor2_0

        mode = mem.offload_mode()
        cur = self._cur
        if cur and cur.id == model_id and cur.offload == mode:
            return cur
        ctx.progress("load", 0, 1, None)
        self._free(cur)
        self._cur = None
        self._cond.clear()
        mem.flush()
        path = ctx.resolve(model_id)
        pipe = StableDiffusionXLPipeline.from_single_file(
            str(path), torch_dtype=device.half(), cache_dir=HF_CACHE, use_safetensors=str(path).endswith(".safetensors")
        )
        pipe.set_progress_bar_config(disable=True)
        if device.bf16_ok():
            # the checkpoint's own (often baked custom) vae like forge, bf16 does not overflow like fp16
            pipe.vae.to(torch.bfloat16)
        else:
            fix = _fp16_vae()
            if fix is not None:
                pipe.vae = fix
        pipe.unet.set_attn_processor(AttnProcessor2_0())
        pipe.vae.set_attn_processor(AttnProcessor2_0())
        pipe.vae.enable_slicing()
        # a cancel stops mid step and between decode tiles, not only after a whole step
        for b in [*pipe.unet.down_blocks, pipe.unet.mid_block, *pipe.unet.up_blocks, pipe.vae.decoder]:
            b.register_forward_pre_hook(lambda *_: poll())
        ld = _Loaded(id=model_id, pipe=pipe, base_vae=pipe.vae, offload=mode, path=str(path))
        if mode:
            _offload(pipe, mode)
        elif device.gpu():
            mem.to_gpu(pipe.unet, pipe.vae)
            ld.te = [mem.Parked(pipe.text_encoder), mem.Parked(pipe.text_encoder_2)]
            if not mem.tight():
                mem.to_gpu(pipe.text_encoder, pipe.text_encoder_2)
                ld.te = []
        mem.flush()
        self._cur = ld
        ctx.progress("load", 1, 1, None)
        return ld

    def _self_attention(self, ld: _Loaded, packed: bool) -> None:
        if ld.packed_attention == packed:
            return
        from diffusers.models.attention_processor import AttnProcessor2_0, FusedAttnProcessor2_0

        # mark the transition first so partially packed layers can be restored on failure
        ld.packed_attention = packed
        try:
            for name, attn in ld.pipe.unet.named_modules():
                if not name.endswith(".attn1") or attn.is_cross_attention:
                    continue
                if packed:
                    attn.fuse_projections()
                    # keep individual names as views so pag and adapter loading see the same weights
                    for proj, weight in zip((attn.to_q, attn.to_k, attn.to_v), attn.to_qkv.weight.chunk(3)):
                        proj.weight.data = weight.detach()
                    attn.set_processor(FusedAttnProcessor2_0())
                elif hasattr(attn, "to_qkv"):
                    attn.set_processor(AttnProcessor2_0())
                    del attn.to_qkv
                    attn.fused_projections = False
        except Exception:
            if packed:
                self._self_attention(ld, False)
            raise

    def _set_vae(self, ld: _Loaded, vae_id: str | None, ctx: RunContext) -> None:
        if vae_id == ld.vae_id:
            return
        pipe = ld.pipe
        if not vae_id:
            pipe.vae = ld.base_vae
            self._vaes.clear()
        else:
            from diffusers import AutoencoderKL
            from diffusers.models.attention_processor import AttnProcessor2_0

            v = self._vaes.get(vae_id)
            if v is None:
                self._vaes.clear()
                mem.flush()
                v = AutoencoderKL.from_single_file(str(ctx.resolve(vae_id)), torch_dtype=device.half(), cache_dir=HF_CACHE)
                v.set_attn_processor(AttnProcessor2_0())
                v.enable_slicing()
                self._vaes = {vae_id: v}
            pipe.vae = v
        if ld.offload:
            # offload hooks belong to the components they were set up with
            pipe.remove_all_hooks()
            ld.base_vae.to("cpu")
            _offload(pipe, ld.offload)
        else:
            pipe.vae.to(device.get())
            if vae_id and ld.base_vae is not pipe.vae:
                ld.base_vae.to("cpu")
        ld.vae_id = vae_id
        mem.flush()

    @torch.no_grad()
    def _unfuse(self, ld: _Loaded) -> None:
        if not ld.fused:
            return
        from diffusers.loaders.single_file_utils import convert_ldm_unet_checkpoint, load_single_file_checkpoint
        from peft.tuners.tuners_utils import BaseTunerLayer

        unet = ld.pipe.unet
        ld.pipe.unfuse_lora(components=["unet"])
        # unfusing subtracts the delta again in half precision, the exact weights come back from the (mmapped) checkpoint
        orig = convert_ldm_unet_checkpoint(load_single_file_checkpoint(ld.path, cache_dir=HF_CACHE), dict(unet.config))
        for n, m in unet.named_modules():
            if isinstance(m, BaseTunerLayer):
                w = m.get_base_layer().weight
                o = orig.get(n + ".weight")
                if o is None or o.shape != w.shape:
                    log.warning("no original weight for %s, kept the unfused one", n)
                    continue
                w.data.copy_(o.to(w.device, w.dtype), non_blocking=True)
        device.synchronize()
        del orig
        ld.fused = {}

    def _set_loras(self, ld: _Loaded, loras: list[tuple[str, float]], ctx: RunContext) -> None:
        pipe = ld.pipe
        want: dict[str, float] = {}
        for lid, w in loras:
            if lid and w != 0:
                want[lid] = want.get(lid, 0.0) + float(w)
        if want and want == ld.fused:
            return
        self._unfuse(ld)
        ld.weights = want
        if not want:
            if ld.loras:
                pipe.unload_lora_weights()
                ld.loras.clear()
                mem.flush()
            return
        drop = [lid for lid in ld.loras if lid not in want]
        if drop:
            pipe.delete_adapters([ld.loras.pop(lid) for lid in drop])
        for lid in want:
            if lid not in ld.loras:
                name = "l" + re.sub(r"[^a-zA-Z0-9_]", "_", lid)[-48:] + str(abs(hash(lid)) % 10000)
                pipe.load_lora_weights(str(ctx.resolve(lid)), adapter_name=name)
                ld.loras[lid] = name
        pipe.set_adapters([ld.loras[l] for l in want], adapter_weights=[want[l] for l in want])
        # sequential offload keeps the weights in its hooks, so they stay unfused there
        if ld.offload != "sequential":
            pipe.fuse_lora(components=["unet"], adapter_names=[ld.loras[l] for l in want])
            ld.fused = dict(want)
        if drop:
            mem.flush()

    def _embeddings(self, ld: _Loaded, texts: list[str], ctx: RunContext) -> tuple[dict[str, str], set[str]]:
        from .. import models

        table = {}
        bare = set()
        for m in models.list_models("embedding"):
            n = m["path"].replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
            table.setdefault(n, m)
            if m.get("family") == "illustrious":
                bare.add(n)
        need = set()
        for t in texts:
            need |= find_embeddings(t, set(table), bare)
        pipe = ld.pipe
        for n in sorted(need - set(ld.embeds)):
            ld.embeds[n] = ""
            try:
                sd = _read_embedding(ctx.resolve(table[n]["id"]))
                if sd is None:
                    log.warning("embedding %s has no clip_l/clip_g, skipped", n)
                    continue
                k = len(ld.embeds)
                toks = [f"<ti{k}v{j}>" for j in range(sd["clip_l"].shape[0])]
                if sd["clip_g"].shape[0] != len(toks):
                    continue
                pipe.load_textual_inversion(sd["clip_l"], token=toks, text_encoder=pipe.text_encoder, tokenizer=pipe.tokenizer)
                pipe.load_textual_inversion(sd["clip_g"], token=toks, text_encoder=pipe.text_encoder_2, tokenizer=pipe.tokenizer_2)
                ids = pipe.tokenizer.convert_tokens_to_ids(toks)
                if ids != pipe.tokenizer_2.convert_tokens_to_ids(toks):
                    raise RuntimeError("tokenizer ids diverged")
                ld.embeds[n] = " ".join(toks)
            except Exception:
                log.exception("failed to load embedding %s", n)
        return {n: ld.embeds[n] for n in need if ld.embeds.get(n)}, bare

    def _chunks(self, tok, text: str, embs: dict[int, int] | None = None) -> list[tuple[list[int], list[float]]]:
        # a1111 / forge tokenize_line: 75 token chunks, backtrack to a comma within 20 tokens,
        # an embedding never splits across chunks
        comma = tok.convert_tokens_to_ids(",</w>")
        embs = embs or {}
        chunks: list[tuple[list[int], list[float]]] = []
        ct: list[int] = []
        cw: list[float] = []
        last_comma = -1

        def flush() -> None:
            nonlocal ct, cw, last_comma
            chunks.append((ct, cw))
            ct, cw, last_comma = [], [], -1

        for frag, w in parse_attention(text):
            if w < 0:
                flush()
                continue
            ids = tok(frag, add_special_tokens=False, truncation=False).input_ids
            pos = 0
            while pos < len(ids):
                t = ids[pos]
                if t == comma:
                    last_comma = len(ct)
                elif len(ct) == 75 and last_comma != -1 and 75 - last_comma <= 20:
                    cut = last_comma + 1
                    rt, rw = ct[cut:], cw[cut:]
                    ct, cw = ct[:cut], cw[:cut]
                    flush()
                    ct, cw = rt, rw
                if len(ct) == 75:
                    flush()
                k = embs.get(t, 0)
                if k:
                    if len(ct) + k > 75:
                        flush()
                    ct += ids[pos : pos + k]
                    cw += [w] * k
                    pos += k
                    continue
                ct.append(t)
                cw.append(w)
                pos += 1
        if ct or not chunks:
            chunks.append((ct, cw))
        return chunks

    @torch.no_grad()
    def _encode_chunks(self, pipe, chunks, layer: int):
        tok = pipe.tokenizer
        dev = device.get()
        embs = []
        pooled = []
        for start in range(0, len(chunks), 8):
            batch = chunks[start : start + 8]
            hs = []
            for enc, tk in ((pipe.text_encoder, pipe.tokenizer), (pipe.text_encoder_2, pipe.tokenizer_2)):
                pad = tk.pad_token_id if tk.pad_token_id is not None else tk.eos_token_id
                ids = [[tok.bos_token_id] + t + [tok.eos_token_id] + [pad] * (75 - len(t)) for t, _ in batch]
                out = enc(torch.tensor(ids, device=dev), output_hidden_states=True)
                hs.append(out.hidden_states[-layer])
                if enc is pipe.text_encoder_2:
                    pooled.append(out[0])
                del out
            weighted = [any(x != 1.0 for x in w) for _, w in batch]
            if any(weighted):
                # a1111 "original" emphasis: scale, then restore each encoder's own mean
                weights = torch.tensor([[1.0] + w + [1.0] * (76 - len(t)) for t, w in batch], device=dev)
                active = torch.tensor(weighted, device=dev)[:, None, None]
                for k, h in enumerate(hs):
                    orig = h.float().mean((1, 2), keepdim=True)
                    h = h * weights[..., None].to(h.dtype)
                    scale = torch.where(active, orig / h.float().mean((1, 2), keepdim=True), 1.0)
                    hs[k] = h * scale.to(h.dtype)
            embs.append(torch.cat(hs, dim=-1))
        return torch.cat(embs), torch.cat(pooled)

    def encode(self, ld: _Loaded, prompt: str, negative: str, clip_skip: int, guided: bool = True):
        layer = max(2, int(clip_skip or 2))
        key = (prompt, negative, layer, guided, tuple(sorted(ld.weights.items())), tuple(sorted(ld.embeds.items())))
        hit = self._cond.get(key)
        if hit is not None:
            return hit
        pipe = ld.pipe
        for p in ld.te:
            p.gpu()
        try:
            ti = {}
            for v in ld.embeds.values():
                ids = pipe.tokenizer.convert_tokens_to_ids(v.split()) if v else []
                if ids:
                    ti[ids[0]] = len(ids)
            pc = self._chunks(pipe.tokenizer, prompt, ti)
            nc = self._chunks(pipe.tokenizer, negative, ti)
            n = len(pc)
            embs, pooled = self._encode_chunks(pipe, pc + nc if guided else pc, layer)
        finally:
            for p in ld.te:
                p.park()
        pe, pp = embs[:n].flatten(0, 1)[None], pooled[:1]
        # no padding to equal lengths: the unet call repeats both to a common length like comfy / forge
        ne, npool = (embs[n:].flatten(0, 1)[None], pooled[n : n + 1]) if guided else (None, None)
        res = (pe, pp, ne, npool)
        if len(self._cond) >= 8:
            self._cond.pop(next(iter(self._cond)))
        self._cond[key] = res
        return res

    def _variation_noise(self, base, req: SampleRequest, gens, n: int, w: int, h: int) -> torch.Tensor:
        from diffusers.utils.torch_utils import randn_tensor

        # same draw as diffusers prepare_latents, so the pipeline's own generator use stays identical
        shape = (n, base.unet.config.in_channels, h // base.vae_scale_factor, w // base.vae_scale_factor)
        main = randn_tensor(shape, generator=gens, device=torch.device("cpu"), dtype=base.unet.dtype)
        vg = [torch.Generator("cpu").manual_seed(int(req.variation_seed) + i) for i in range(n)]
        var = randn_tensor(shape, generator=vg, device=torch.device("cpu"), dtype=base.unet.dtype)
        return slerp(main, var, float(req.variation_strength))

    def sample(self, req: SampleRequest, ctx: RunContext) -> list[Image.Image]:
        with self._lock:
            return self._sample(req, ctx)

    @torch.no_grad()
    def _encode_images(self, base, imgs: list[Image.Image], w: int, h: int) -> torch.Tensor:
        vae = base.vae
        dev = device.get() if hasattr(vae, "_hf_hook") or vae.device.type == "meta" else vae.device
        # the stock sdxl vae overflows in fp16, the fp16 fix one doesn't
        upcast = vae.dtype == torch.float16 and getattr(vae.config, "force_upcast", False)
        if upcast:
            vae.to(torch.float32)
        if w * h > 1100 * 1100:
            vae.enable_tiling()
        out = []
        try:
            for im in imgs:
                im = im.convert("RGB")
                if im.size != (w, h):
                    im = im.resize((w, h), Image.LANCZOS)
                x = torch.from_numpy(np.asarray(im).copy()).permute(2, 0, 1).float()[None] / 127.5 - 1
                out.append(vae.encode(x.to(dev, vae.dtype)).latent_dist.mode().float())
        finally:
            vae.disable_tiling()
            if upcast:
                vae.to(torch.float16)
        return torch.cat(out) * vae.config.scaling_factor

    def _sample(self, req: SampleRequest, ctx: RunContext) -> list[Image.Image]:
        ld = self._load(req.model, ctx)
        self._set_vae(ld, req.vae, ctx)
        if req.loras:
            self._self_attention(ld, False)
        self._set_loras(ld, req.loras, ctx)
        self._self_attention(ld, device.is_mps() and not ld.offload and not ld.loras)
        base = ld.pipe
        cfg = float(req.cfg)
        cfgpp = req.sampler.endswith("_cfg_pp")
        guided = abs(cfg - 1.0) > 1e-4 or cfgpp
        ctx.check()
        ctx.progress("encode", 0, 1, None)
        sub, bare = self._embeddings(ld, [req.prompt, req.negative], ctx)
        prompt = expand_embeddings(req.prompt, sub, bare)
        negative = expand_embeddings(req.negative, sub, bare)
        pe, pp, ne, npool = self.encode(ld, prompt, negative, req.clip_skip, guided)
        self.last_latents = None

        init = req.init_images
        lat_in = req.init_latents
        if lat_in is not None:
            n = lat_in.shape[0]
            h, w = lat_in.shape[-2] * 8, lat_in.shape[-1] * 8
        else:
            n = len(init) if init and len(init) > 1 else max(1, req.batch_size)
            if init and len(init) == 1 and n > 1:
                init = init * n
            w = init[0].width if init else req.width
            h = init[0].height if init else req.height
            w, h = w // 8 * 8, h // 8 * 8

        unet = base.unet
        dt = unet.dtype
        dev = device.get()
        pred = getattr(base.scheduler.config, "prediction_type", "epsilon")
        sched = ksampling.Schedule(ksampling.sigma_table(base.scheduler.alphas_cumprod))
        gens = [torch.Generator("cpu").manual_seed(int(req.seed) + i) for i in range(n)]
        a1111 = None
        if req.rng in ("gpu", "cpu"):
            a1111 = A1111Noise((4, h // 8, w // 8), [int(req.seed) + i for i in range(n)], req.rng, req.ensd)
            noise = a1111.first()
            if req.variation_seed is not None and req.phase == "sample" and lat_in is None and not init:
                var = A1111Noise((4, h // 8, w // 8), [int(req.variation_seed) + i for i in range(n)], req.rng).first()
                noise = slerp(noise, var, float(req.variation_strength))
        elif req.variation_seed is not None and req.phase == "sample" and lat_in is None and not init:
            noise = self._variation_noise(base, req, gens, n, w, h)
        else:
            from diffusers.utils.torch_utils import randn_tensor

            noise = randn_tensor((n, 4, h // 8, w // 8), generator=gens, device=torch.device("cpu"), dtype=dt)
        noise = noise.float().to(dev)

        orig = mask = None
        denoise = 1.0
        if lat_in is not None:
            orig = lat_in.to(dev, torch.float32)
            denoise = float(req.denoise)
        elif init:
            ctx.progress("encode", 0, 1, None)
            orig = self._encode_images(base, init, w, h).to(dev)
            denoise = float(req.denoise)
            if req.mask is not None:
                m = torch.from_numpy(np.asarray(req.mask.convert("L").resize((w, h), Image.BILINEAR)).copy()).float() / 255.0
                mask = torch.nn.functional.interpolate(m[None, None], size=(h // 8, w // 8), mode="bilinear").to(dev)
        sigmas = ksampling.sigmas_for(sched, req.scheduler, int(req.steps), min(1.0, max(0.01, denoise)), int(req.schedule_steps or 0))
        total = len(sigmas) - 1
        s0 = float(sigmas[0])
        if orig is not None and denoise < 0.9999:
            x = orig + noise * s0
        else:
            # a1111 scales txt2img noise by sigma alone (no sgm noise multiplier)
            x = noise * (s0 if a1111 else (1 + s0**2) ** 0.5)
            if orig is None and mask is not None:
                orig = torch.zeros_like(noise)

        pag = float(req.pag_scale or 0.0)
        time_ids = torch.tensor([[h, w, 0, 0, h, w]], dtype=dt, device=dev)
        phase = req.phase
        lie = guidance.detail_schedule(total, float(req.detail)) if req.detail else None
        # the unet's shallow blocks track the noisy latent, not the prediction, so sdxl caches on a fixed rhythm
        cache = StepCache(None, max_skip=min(2, int(req.step_cache))) if req.step_cache >= 1 else None
        gcache = GuidanceCache(int(req.cfg_cache)) if req.cfg_cache >= 1 and guided and not cfgpp else None
        pag_state = {"ptb": 0}
        conditions = {}
        context_ids = set()
        inv_mask = 1 - mask if mask is not None else None

        def unet_d(xc: torch.Tensor, s: float, kinds: list[str]) -> torch.Tensor:
            k = len(kinds)
            key = tuple(kinds)
            if key not in conditions:
                es = [ne if c == "u" else pe for c in kinds]
                # repeating whole chunks leaves attention unchanged, so mixed lengths batch exactly
                L = math.lcm(*(e.shape[1] for e in es))
                enc = torch.cat([e.repeat(1, L // e.shape[1], 1).expand(n, -1, -1) for e in es]).to(dev, dt)
                te = torch.cat([(npool if c == "u" else pp).expand(n, -1) for c in kinds]).to(dev, dt)
                conditions[key] = enc, {"text_embeds": te, "time_ids": time_ids.expand(n * k, -1)}
                context_ids.add(id(enc))
            enc, added = conditions[key]
            scaled = (xc / (s**2 + 1) ** 0.5).to(dt)
            xin = scaled if k == 1 else scaled.repeat(k, 1, 1, 1)
            pag_state["ptb"] = n if "p" in kinds else 0
            # forge and comfy round to the nearest trained timestep
            t = torch.full((n * k,), float(round(sched.t(s))), device=dev, dtype=torch.float32)
            out = unet(
                xin, t, encoder_hidden_states=enc,
                added_cond_kwargs=added, return_dict=False,
            )[0].float()
            out = out.unflatten(0, (k, n))
            if pred == "v_prediction":
                return (xc / (s**2 + 1) - out * s / (s**2 + 1) ** 0.5).flatten(0, 1)
            return (xc - out * s).flatten(0, 1)

        def model(xc: torch.Tensor, sigma: float, i: int) -> torch.Tensor:
            ctx.check()
            if cache is not None:
                cache.window(i, total)
            reuse = False
            if gcache is not None:
                gcache.window(i, total)
                reuse = gcache.reuse
            if mask is not None:
                xc = xc * mask + (orig + noise * sigma) * inv_mask
            s = sigma * (1 - float(lie[min(i, total - 1)])) if lie is not None else sigma
            # guidance interval (kynkaanniemi et al. 2024, sdxl): cfg only for sigma in (0.28, 5.42]
            off = req.guidance_interval and not cfgpp and not (0.28 < sigma <= 5.42)
            kinds = ["c"] + (["u"] if guided and not off and not reuse else []) + (["p"] if pag else [])
            # A guidance-layout change forces a cache refresh through the probe's shape check.
            d = unet_d(xc, s, kinds)
            dc = d[:n]
            du = None
            if "u" in kinds:
                du = d[n : 2 * n]
                if gcache is not None:
                    gcache.delta = dc - du
            elif reuse and not off:
                du = dc - gcache.delta
            if du is not None:
                out = guidance.apg(dc, du, cfg) if req.apg else du + (dc - du) * cfg
                if req.cfg_rescale:
                    out = guidance.rescale(out, dc, xc, s, float(req.cfg_rescale))
            else:
                out = dc
            model.uncond = du if du is not None else dc
            if pag:
                out = out + (dc - d[-n:]) * pag
            if mask is not None:
                out = out * mask + orig * inv_mask
            prev = None
            if ctx.should_preview(i + 1, total):
                try:
                    prev = previews.sdxl_preview(out)
                except Exception:
                    prev = None
            ctx.progress(phase, i + 1, total, prev)
            return out

        saved = _set_pag(unet, pag_state) if pag else None
        detach = attach_unet(unet, cache) if cache is not None else None
        detach_kv = _cache_prompt_projections(unet, context_ids) if device.gpu() and not ld.offload and total > 1 else None
        if req.freeu:
            # freeu v2 values for sdxl
            unet.enable_freeu(s1=0.9, s2=0.2, b1=1.3, b2=1.4)
        try:
            lat = ksampling.sample(
                req.sampler, model, x, sigmas, int(req.seed), (lambda: a1111.next().to(x.device)) if a1111 else None
            )
        finally:
            if req.freeu:
                unet.disable_freeu()
            if detach is not None:
                detach()
                log.info("step cache reused %d steps", cache.hits)
            if detach_kv is not None:
                detach_kv()
            if gcache is not None:
                log.info("guidance cache reused %d steps", gcache.hits)
            if saved is not None:
                unet.set_attn_processor(saved)
        if mask is not None:
            lat = lat * mask + orig * inv_mask
        ctx.check()
        lat = lat.to(dt)
        if req.keep_latents:
            self.last_latents = lat.to("cpu", torch.float16)
        if not req.decode:
            del lat
            return []
        mem.flush()
        ctx.progress("decode", 0, 1, None)
        out = decode_latents(base.vae, lat, progress=lambda k, t: ctx.progress("decode", k, t, None))
        del lat
        mem.flush()
        for i, im in enumerate(out):
            im.info["seed"] = int(req.seed) + i
        return out


class _PagProc:
    """mid block self attention for pag: the trailing ptb rows get identity attention (the value projection)"""

    def __init__(self, state: dict):
        from diffusers.models.attention_processor import AttnProcessor2_0

        self.state = state
        self.base = AttnProcessor2_0()

    def __call__(self, attn, hidden_states, encoder_hidden_states=None, attention_mask=None, temb=None, *a, **k):
        p = self.state["ptb"]
        if not p:
            return self.base(attn, hidden_states, encoder_hidden_states, attention_mask, temb)
        org = self.base(attn, hidden_states[:-p], encoder_hidden_states, attention_mask, temb)
        ptb = attn.to_out[1](attn.to_out[0](attn.to_v(hidden_states[-p:])))
        return torch.cat([org, ptb])


def _set_pag(unet, state: dict):
    saved = unet.attn_processors
    proc = _PagProc(state)
    for name, mod in unet.named_modules():
        if name.startswith("mid_block") and name.endswith("attn1"):
            mod.set_processor(proc)
    return saved


def _cache_prompt_projections(unet, context_ids: set[int]):
    """Reuse text K/V for the lifetime of one sample, after the active LoRAs are set."""
    from diffusers.models.attention_processor import Attention

    remaining = 128 * 2**20
    original = []

    def wrap(forward):
        cached = {}

        def project(x, *args, **kwargs):
            nonlocal remaining
            key = id(x)
            if args or kwargs or key not in context_ids:
                return forward(x, *args, **kwargs)
            if key not in cached:
                y = forward(x)
                size = y.numel() * y.element_size()
                if size <= remaining:
                    cached[key] = y
                    remaining -= size
                return y
            return cached[key]

        return project

    for attn in unet.modules():
        if not isinstance(attn, Attention) or not attn.is_cross_attention or attn.norm_cross:
            continue
        for module in (attn.to_k, attn.to_v):
            if module is None:
                continue
            original.append((module, module.__dict__.get("forward")))
            module.forward = wrap(module.forward)

    def detach():
        for module, forward in original:
            if forward is None:
                module.__dict__.pop("forward", None)
            else:
                module.forward = forward

    return detach
