from __future__ import annotations

import math
from functools import partial

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch
import torch.nn.functional as F

from ..base import poll
from ..stepcache import Forecast, StepCache
from .dit import AnimaDiT

_MX = {torch.float16: mx.float16, torch.bfloat16: mx.bfloat16, torch.float32: mx.float32}
_F32 = mx.float32


def to_mx(t: torch.Tensor, dtype=None) -> mx.array:
    t = t.detach().to("cpu")
    if t.dtype == torch.bfloat16:
        a = mx.array(t.view(torch.int16).numpy()).view(mx.bfloat16)
    else:
        a = mx.array(t.numpy())
    return a if dtype is None else a.astype(dtype)


def to_torch(a: mx.array, device) -> torch.Tensor:
    if a.dtype != _F32:
        a = a.astype(_F32)
    mx.eval(a)
    return torch.from_numpy(np.array(a, copy=False)).to(device)


def _linear(x, w):
    return x @ w.T


# compiling the whole block made its matmuls ~40% slower on m1 max, compiling only the elementwise chains saves ~4%
@mx.compile
def _rope(q, cos, sin):
    half = q.shape[-1] // 2
    return (q * cos + mx.concatenate([q[..., half:], q[..., :half]], -1) * sin).astype(q.dtype)


@mx.compile
def _modulate(x, sh, sc):
    return (sh.astype(_F32) + mx.fast.layer_norm(x, None, None, 1e-6) * (1 + sc).astype(_F32)).astype(sh.dtype)


@mx.compile
def _gelu(h):
    return nn.gelu(h)


@mx.compile
def _gated(x, g, r):
    return x + g.astype(_F32) * r.astype(_F32)


def _kv(p, pre, ctx, heads):
    n, l, _ = ctx.shape
    k = mx.fast.rms_norm(_linear(ctx, p[pre + "k_proj.weight"]).reshape(n, l, heads, -1), p[pre + "k_norm.weight"], 1e-6)
    v = _linear(ctx, p[pre + "v_proj.weight"]).reshape(n, l, heads, -1)
    return k.transpose(0, 2, 1, 3), v.transpose(0, 2, 1, 3)


class _Context:
    def __init__(self, tensor, bias, padding, dtype, cache_kv):
        self.kv = {} if cache_kv else None
        if padding > 1:
            # Identical zero tokens have zero K/V. One zero token with log(padding)
            # added to its logit preserves their contribution to the softmax.
            length = tensor.shape[1] - padding
            tensor = tensor[:, : length + 1]
            live_bias = mx.zeros((1, 1, 1, length), dtype=_F32) if bias is None else to_mx(bias[..., :length], _F32)
            pad_bias = mx.full((*live_bias.shape[:-1], 1), math.log(padding), dtype=_F32)
            self.bias = mx.concatenate([live_bias, pad_bias], axis=-1)
        else:
            self.bias = None if bias is None else to_mx(bias, _F32)
        self.tensor = to_mx(tensor, dtype)

    def project(self, weights, block, heads):
        if self.kv is None:
            return _kv(weights, "cross_attn.", self.tensor, heads)
        pair = self.kv.get(block)
        if pair is None:
            pair = self.kv[block] = _kv(weights, "cross_attn.", self.tensor, heads)
        return pair


def _sdpa(q, k, v, bias):
    scale = 1 / math.sqrt(q.shape[-1])
    if bias is None:
        return mx.fast.scaled_dot_product_attention(q, k, v, scale=scale)
    return mx.fast.scaled_dot_product_attention(q, k, v, scale=scale, mask=bias.astype(q.dtype))


def _attn(p, pre, x, kv, cos, sin, heads, bias=None, nag=None, pag_rows: int = 0, qkv=None):
    b, n, _ = x.shape
    if qkv is None:
        q = _linear(x, p[pre + "q_proj.weight"])
        k, v = kv
    else:
        q, k, v = mx.split(_linear(x, qkv), 3, axis=-1)
        k = mx.fast.rms_norm(k.reshape(b, n, heads, -1), p[pre + "k_norm.weight"], 1e-6)
        # rotate half form with sign folded into sin, fp32 math like the torch dit
        k = _rope(k, cos, sin).transpose(0, 2, 1, 3)
        v = v.reshape(b, n, heads, -1).transpose(0, 2, 1, 3)
    q = mx.fast.rms_norm(q.reshape(b, n, heads, -1), p[pre + "q_norm.weight"], 1e-6)
    if qkv is not None:
        q = _rope(q, cos, sin)
    q = q.transpose(0, 2, 1, 3)
    o = _sdpa(q, k, v, bias)
    if pag_rows:
        # see dit.Attention
        o = mx.concatenate([o[:-pag_rows], o[-pag_rows:] + 0.75 * (v[-pag_rows:] - o[-pag_rows:])], axis=0)
    o = o.transpose(0, 2, 1, 3).reshape(b, n, -1)
    if nag is not None:
        # see dit._nag
        (kn, vn), nbias, s, tau, alpha = nag
        r = kn.shape[0]
        on = _sdpa(q[:r], kn, vn, nbias).transpose(0, 2, 1, 3).reshape(r, n, -1).astype(_F32)
        op = o[:r].astype(_F32)
        z = op + s * (op - on)
        ratio = mx.abs(z).sum(-1, keepdims=True) / mx.maximum(mx.abs(op).sum(-1, keepdims=True), 1e-6)
        z = z * (mx.minimum(ratio, tau) / mx.maximum(ratio, 1e-6))
        z = (alpha * z + (1 - alpha) * op).astype(o.dtype)
        o = mx.concatenate([z, o[r:]], axis=0) if r < b else z
    return _linear(o, p[pre + "output_proj.weight"])


def _block(p, x, time_features, qkv, kv, cos, sin, lora, bias=None, nag=None, pag_rows=0, *, heads):
    # x is the fp32 residual stream (b, tokens, d), everything else runs in the weights' dtype
    def mod(pre):
        return mx.split(_linear(_linear(time_features, p[pre + ".1.weight"]), p[pre + ".2.weight"]) + lora, 3, axis=-1)

    sh, sc, g = mod("adaln_modulation_self_attn")
    x = _gated(x, g, _attn(p, "self_attn.", _modulate(x, sh, sc), None, cos, sin, heads, pag_rows=pag_rows, qkv=qkv))
    sh, sc, g = mod("adaln_modulation_cross_attn")
    x = _gated(x, g, _attn(p, "cross_attn.", _modulate(x, sh, sc), kv, None, None, heads, bias, nag))
    sh, sc, g = mod("adaln_modulation_mlp")
    h = _linear(_gelu(_linear(_modulate(x, sh, sc), p["mlp.layer1.weight"])), p["mlp.layer2.weight"])
    return _gated(x, g, h)


class MlxDiT:
    """the anima dit's per step forward on mlx. weights are moved out of the torch module (left on meta), the llm adapter
    stays in torch since it only runs once per prompt"""

    compiled = False

    def __init__(self, dit: AnimaDiT):
        self.patch = dit.patch
        self.t_patch = dit.t_patch
        self.out_channels = dit.out_channels
        self.heads = dit.blocks[0].self_attn.heads
        self.n_blocks = len(dit.blocks)
        self.dim = dit.blocks[0].self_attn.q_proj.in_features
        half = self.dim // 2
        self._frequencies = mx.exp(-math.log(10000) * mx.arange(half, dtype=_F32) / half)
        self.pos_embedder = dit.pos_embedder
        self.w: dict[str, mx.array] = {}
        for mn, mod in dit.named_modules():
            if mn.startswith("llm_adapter"):
                continue
            for pn, prm in list(mod._parameters.items()):
                if prm is None:
                    continue
                n = f"{mn}.{pn}" if mn else pn
                self.w[n] = to_mx(prm.data)
                mx.eval(self.w[n])
                mod._parameters[pn] = torch.nn.Parameter(torch.empty(prm.shape, dtype=prm.dtype, device="meta"), requires_grad=False)
        self._split()
        self._qkv = {}
        self._rope: dict[tuple, tuple[mx.array, mx.array]] = {}
        # mx.compile fuses the elementwise work but its kernels run the block ~40% slower than eager on m1 max
        self._run = partial(_block, heads=self.heads)
        self.cache: StepCache | None = None
        self.cache_rest: mx.array | None = None
        self.forecast: Forecast | None = None
        self.skip: tuple[int, ...] = ()
        self.pag_block = -1
        self.pag_rows = 0
        self._contexts = None
        self._kv_bytes = 0

    def begin_sample(self) -> None:
        self._contexts = {}
        self._kv_bytes = 0

    def end_sample(self) -> None:
        self._contexts = None
        self._kv_bytes = 0

    def _context(self, tensor, bias, padding, dtype):
        if self._contexts is None:
            return _Context(tensor, bias, padding, dtype, False)
        key = (id(tensor), id(bias), padding, dtype)
        entry = self._contexts.get(key)
        if entry is None:
            length = tensor.shape[1] - max(0, padding - 1)
            size = 2 * tensor.shape[0] * length * self.dim * self.n_blocks * self.w["final_layer.linear.weight"].itemsize
            cache_kv = self._kv_bytes + size <= 256 * 2**20
            if cache_kv:
                self._kv_bytes += size
            ctx = _Context(tensor, bias, padding, dtype, cache_kv)
            # Keep the source tensors alive so their identities cannot be recycled.
            entry = self._contexts[key] = (tensor, bias, ctx)
        return entry[2]

    def _split(self) -> None:
        self.blocks = [{} for _ in range(self.n_blocks)]
        for k, v in self.w.items():
            if k.startswith("blocks."):
                _, i, rest = k.split(".", 2)
                self.blocks[int(i)][rest] = v

    def __contains__(self, name: str) -> bool:
        return name in self.w

    @property
    def dtype(self) -> torch.dtype:
        return next(k for k, v in _MX.items() if v == self.w["final_layer.linear.weight"].dtype)

    def to(self, dtype: torch.dtype) -> MlxDiT:
        md = _MX[dtype]
        self.w = {k: v.astype(md) for k, v in self.w.items()}
        mx.eval(self.w)
        self._split()
        self._qkv.clear()
        if self._contexts is not None:
            self.begin_sample()
        return self

    def _put(self, name: str, value: mx.array) -> None:
        mx.eval(value)
        self.w[name] = value
        if name.startswith("blocks."):
            _, i, rest = name.split(".", 2)
            self.blocks[int(i)][rest] = value
            if rest in ("self_attn.q_proj.weight", "self_attn.k_proj.weight", "self_attn.v_proj.weight"):
                self._qkv.pop(int(i), None)

    def _packed_qkv(self, block):
        packed = self._qkv.get(block)
        if packed is None:
            weights = self.blocks[block]
            keys = [f"self_attn.{part}_proj.weight" for part in ("q", "k", "v")]
            packed = self._qkv[block] = mx.concatenate([weights[k] for k in keys], axis=0)
            # Keep individual views for LoRA updates without retaining a second set of weights.
            for key, view in zip(keys, mx.split(packed, 3, axis=0)):
                weights[key] = self.w[f"blocks.{block}.{key}"] = view
        return packed

    def add(self, name: str, up: torch.Tensor, down: torch.Tensor | None, scale: float) -> None:
        # low rank deltas are expanded on the gpu
        w = self.w[name]
        d = to_mx(up, _F32) if down is None else to_mx(up, _F32) @ to_mx(down, _F32)
        self._put(name, (w.astype(_F32) + d.reshape(w.shape) * scale).astype(w.dtype))

    def set(self, name: str, value: torch.Tensor) -> None:
        self._put(name, to_mx(value, self.w[name].dtype))

    def _rope_for(self, t: int, hh: int, ww: int) -> tuple[mx.array, mx.array]:
        key = (t, hh, ww)
        hit = self._rope.get(key)
        if hit is None:
            cos, sin = self.pos_embedder(t, hh, ww, "cpu")
            self._rope.clear()
            hit = self._rope[key] = (to_mx(cos[None, :, None]), to_mx(sin[None, :, None]))
        return hit

    def __call__(self, x: torch.Tensor, timesteps: torch.Tensor | float, context: torch.Tensor, bias=None, nag=None,
                 *, padding: int = 0, nag_padding: int = 0, share_pag: bool = False) -> torch.Tensor:
        dev = x.device
        b, c, T, H, W = x.shape
        p, r = self.patch, self.t_patch
        ph, pw = (-H) % p, (-W) % p
        w = self.w
        cdt = w["final_layer.linear.weight"].dtype
        t, hh, ww = T // r, (H + ph) // p, (W + pw) // p

        ts = mx.full((b, 1), timesteps, dtype=_F32) if isinstance(timesteps, float) else to_mx(timesteps.float()).reshape(b, -1)
        e = ts[..., None] * self._frequencies
        s = mx.concatenate([mx.cos(e), mx.sin(e)], axis=-1).astype(cdt)
        lora = _linear(nn.silu(_linear(s, w["t_embedder.1.linear_1.weight"])), w["t_embedder.1.linear_2.weight"])
        emb = mx.fast.rms_norm(s, w["t_embedding_norm.weight"], 1e-6)
        time_features = nn.silu(emb)
        if t != 1:
            raise ValueError("mlx anima runs single frame images only")
        sc = self.cache
        fc = self.forecast
        if fc is not None and not fc.full:
            h = fc.predict(mx.concatenate)
        else:
            # Before the perturbed block, the PAG and conditional rows run the same
            # computation. NAG changes the conditional rows earlier than that.
            share_rows = self.pag_rows if (
                share_pag and nag is None and (sc is None or sc.bypass)
                and self.pag_block > 0 and self.pag_block not in self.skip
            ) else 0
            batch = b - share_rows
            x = x[:batch]
            if ph or pw:
                x = F.pad(x.reshape(batch, c * T, H, W), (0, pw, 0, ph), mode="circular").reshape(
                    batch, c, T, H + ph, W + pw
                )
            xm = to_mx(x, cdt)
            xm = mx.concatenate([xm, mx.zeros((batch, 1, *xm.shape[2:]), dtype=cdt)], axis=1)
            xm = xm.reshape(batch, c + 1, t, r, hh, p, ww, p).transpose(0, 2, 4, 6, 1, 3, 5, 7)
            h = _linear(xm.reshape(batch, t * hh * ww, -1), w["x_embedder.proj.1.weight"]).astype(_F32)
            cos, sin = self._rope_for(t, hh, ww)
            ctx = self._context(context, bias, padding, cdt)
            neg = self._context(nag[0], nag[1], nag_padding, cdt) if nag is not None else None

            def run_block(j, h):
                p = self.blocks[j]
                kv = ctx.project(p, j, self.heads)
                ng = (neg.project(p, j, self.heads), neg.bias, *nag[2:]) if neg is not None else None
                count = h.shape[0]
                mask = ctx.bias
                if count != b:
                    kv = (kv[0][:count], kv[1][:count])
                    mask = None if mask is None else mask[:count]
                return self._run(p, h, time_features[:count], self._packed_qkv(j), kv, cos, sin, lora[:count], mask, ng,
                                 self.pag_rows if j == self.pag_block else 0)

            def blocks(h, start=0):
                for j in range(start, self.n_blocks):
                    if j not in self.skip:
                        poll()
                        if share_rows and j == self.pag_block:
                            h = mx.concatenate([h, h[:share_rows]], axis=0)
                        h = run_block(j, h)
                        mx.async_eval(h)
                return h

            if sc is None or sc.bypass:
                h = blocks(h)
                if fc is not None and fc.full:
                    fc.record(h)
            else:
                inp = h
                h = run_block(0, h)
                if sc.check(h - inp):
                    h = h + self.cache_rest
                else:
                    start = h
                    h = blocks(h, 1)
                    self.cache_rest = h - start

        sh, sc_ = mx.split(
            _linear(_linear(time_features, w["final_layer.adaln_modulation.1.weight"]), w["final_layer.adaln_modulation.2.weight"])
            + lora[..., : 2 * self.dim],
            2,
            axis=-1,
        )
        hf = (mx.fast.layer_norm(h, None, None, 1e-6) * (1 + sc_).astype(_F32) + sh.astype(_F32)).astype(cdt)
        out = _linear(hf, w["final_layer.linear.weight"])
        out = out.reshape(b, t, hh, ww, p, p, r, self.out_channels).transpose(0, 7, 1, 6, 2, 4, 3, 5)
        out = out.reshape(b, self.out_channels, t * r, hh * p, ww * p)[:, :, :T, :H, :W]
        return to_torch(out, dev)
