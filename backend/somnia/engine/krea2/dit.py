from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F

from ..base import poll

# krea 2 single stream mmdit, module names follow the comfy checkpoints so state dicts load as is


class QLinear(nn.Module):
    """linear whose weight may be stored as fp8 with a per tensor scale (comfy "fp8 scaled"), upcast per call.
    loras run as a low rank side path, so quantized weights never get rounded deltas."""

    def __init__(self, in_f: int, out_f: int, bias: bool = True):
        super().__init__()
        self.weight = nn.Parameter(torch.empty(out_f, in_f), requires_grad=False)
        self.bias = nn.Parameter(torch.empty(out_f), requires_grad=False) if bias else None
        self.register_buffer("scale", None)
        self.loras: list[tuple[torch.Tensor, torch.Tensor, float]] = []

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        w = self.weight
        if w.dtype != x.dtype:
            w = w.to(x.dtype)
        if self.scale is not None:
            w = w * self.scale.to(x.dtype)
        b = self.bias.to(x.dtype) if self.bias is not None else None
        y = F.linear(x, w, b)
        for down, up, s in self.loras:
            h = x if down is None else F.linear(x, down.to(x.dtype))
            y = y + F.linear(h, up.to(x.dtype)) * s
        return y


class RMSNorm(nn.Module):
    # zero centered scale, the multiplier is 1 + scale
    def __init__(self, dim: int, eps: float = 1e-5):
        super().__init__()
        self.scale = nn.Parameter(torch.zeros(dim), requires_grad=False)
        self.eps = eps

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.rms_norm(x.float(), (x.shape[-1],), weight=self.scale.float() + 1.0, eps=self.eps).to(x.dtype)


class QKNorm(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.qnorm = RMSNorm(dim)
        self.knorm = RMSNorm(dim)


def apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    # x (b, h, l, d), adjacent pairs rotate together (flux layout); cos / sin (l, d / 2)
    xf = x.float().unflatten(-1, (-1, 2))
    a, b = xf[..., 0], xf[..., 1]
    out = torch.stack((a * cos - b * sin, a * sin + b * cos), dim=-1)
    return out.flatten(-2).to(x.dtype)


class Attention(nn.Module):
    def __init__(self, dim: int, heads: int, kvheads: int):
        super().__init__()
        self.heads, self.kvheads = heads, kvheads
        self.hd = dim // heads
        self.wq = QLinear(dim, self.hd * heads, bias=False)
        self.wk = QLinear(dim, self.hd * kvheads, bias=False)
        self.wv = QLinear(dim, self.hd * kvheads, bias=False)
        self.gate = QLinear(dim, dim, bias=False)
        self.qknorm = QKNorm(self.hd)
        self.wo = QLinear(dim, dim, bias=False)

    def forward(self, x: torch.Tensor, rope=None, mask: torch.Tensor | None = None) -> torch.Tensor:
        b, l, _ = x.shape
        q = self.qknorm.qnorm(self.wq(x).view(b, l, self.heads, self.hd)).transpose(1, 2)
        k = self.qknorm.knorm(self.wk(x).view(b, l, self.kvheads, self.hd)).transpose(1, 2)
        v = self.wv(x).view(b, l, self.kvheads, self.hd).transpose(1, 2)
        if rope is not None:
            q, k = apply_rope(q, *rope), apply_rope(k, *rope)
        if self.kvheads != self.heads:
            r = self.heads // self.kvheads
            k, v = k.repeat_interleave(r, dim=1), v.repeat_interleave(r, dim=1)
        o = F.scaled_dot_product_attention(q, k, v, attn_mask=mask)
        del q, k, v
        o = o.transpose(1, 2).reshape(b, l, -1)
        return self.wo(o * torch.sigmoid(self.gate(x)))


class SwiGLU(nn.Module):
    def __init__(self, dim: int, hidden: int):
        super().__init__()
        self.gate = QLinear(dim, hidden, bias=False)
        self.up = QLinear(dim, hidden, bias=False)
        self.down = QLinear(hidden, dim, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = F.silu(self.gate(x))
        h.mul_(self.up(x))
        return self.down(h)


class TextFusionBlock(nn.Module):
    def __init__(self, dim: int, heads: int, kvheads: int, hidden: int):
        super().__init__()
        self.prenorm = RMSNorm(dim)
        self.postnorm = RMSNorm(dim)
        self.attn = Attention(dim, heads, kvheads)
        self.mlp = SwiGLU(dim, hidden)

    def forward(self, x, mask=None):
        x = x + self.attn(self.prenorm(x), mask=mask)
        return x + self.mlp(self.postnorm(x))


class TextFusion(nn.Module):
    def __init__(self, layers: int, dim: int, heads: int, kvheads: int, hidden: int):
        super().__init__()
        self.layerwise_blocks = nn.ModuleList([TextFusionBlock(dim, heads, kvheads, hidden) for _ in range(2)])
        self.projector = QLinear(layers, 1, bias=False)
        self.refiner_blocks = nn.ModuleList([TextFusionBlock(dim, heads, kvheads, hidden) for _ in range(2)])

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x (b, l, layers, dim): attends across the tapped layers per token, collapses them, then across tokens
        b, l, n, d = x.shape
        x = x.reshape(b * l, n, d)
        for blk in self.layerwise_blocks:
            x = blk(x.contiguous())
        x = self.projector(x.reshape(b, l, n, d).transpose(2, 3)).squeeze(-1)
        for blk in self.refiner_blocks:
            x = blk(x)
        return x


class Block(nn.Module):
    def __init__(self, dim: int, heads: int, kvheads: int, hidden: int):
        super().__init__()
        self.mod = nn.Module()
        self.mod.lin = nn.Parameter(torch.zeros(6 * dim), requires_grad=False)
        self.prenorm = RMSNorm(dim)
        self.postnorm = RMSNorm(dim)
        self.attn = Attention(dim, heads, kvheads)
        self.mlp = SwiGLU(dim, hidden)

    def forward(self, x, vec, rope, mask=None):
        m = (vec + self.mod.lin.to(vec.dtype)).chunk(6, dim=-1)
        prescale, preshift, pregate, postscale, postshift, postgate = m
        x = x + pregate * self.attn((1 + prescale) * self.prenorm(x) + preshift, rope, mask)
        return x + postgate * self.mlp((1 + postscale) * self.postnorm(x) + postshift)


class LastLayer(nn.Module):
    def __init__(self, dim: int, out: int):
        super().__init__()
        self.norm = RMSNorm(dim)
        self.linear = QLinear(dim, out, bias=True)
        self.modulation = nn.Module()
        self.modulation.lin = nn.Parameter(torch.zeros(2, dim), requires_grad=False)

    def forward(self, x, t):
        scale, shift = (t + self.modulation.lin.to(t.dtype)).chunk(2, dim=1)
        return self.linear((1 + scale) * self.norm(x) + shift)


def timestep_embedding(t: torch.Tensor, dim: int, max_period: float = 10000.0) -> torch.Tensor:
    t = t.float() * 1000.0
    half = dim // 2
    freqs = torch.exp(-math.log(max_period) * torch.arange(half, dtype=torch.float32, device=t.device) / half)
    args = t[:, None] * freqs[None]
    return torch.cat([torch.cos(args), torch.sin(args)], dim=-1)


def _rope(pos: torch.Tensor, axes: list[int], theta: float) -> tuple[torch.Tensor, torch.Tensor]:
    # pos (l, 3) -> cos / sin (l, sum(axes) / 2)
    angles = []
    for i, d in enumerate(axes):
        omega = 1.0 / theta ** (torch.arange(0, d, 2, dtype=torch.float64, device=pos.device) / d)
        angles.append(pos[:, i].double()[:, None] * omega[None])
    a = torch.cat(angles, dim=-1)
    return torch.cos(a).float(), torch.sin(a).float()


class Krea2DiT(nn.Module):
    def __init__(self, features=6144, heads=48, kvheads=12, hidden=16384, layers=28, channels=16, patch=2,
                 tdim=256, txtdim=2560, txtlayers=12, txtheads=20, txtkvheads=20, txthidden=6912, theta=1000.0):
        super().__init__()
        self.features, self.patch, self.channels, self.tdim, self.theta = features, patch, channels, tdim, theta
        hd = features // heads
        self.axes = [hd - 12 * (hd // 16), 6 * (hd // 16), 6 * (hd // 16)]
        self.first = QLinear(channels * patch * patch, features, bias=True)
        self.blocks = nn.ModuleList([Block(features, heads, kvheads, hidden) for _ in range(layers)])
        self.tmlp = nn.Sequential(QLinear(tdim, features), nn.GELU(approximate="tanh"), QLinear(features, features))
        self.txtfusion = TextFusion(txtlayers, txtdim, txtheads, txtkvheads, txthidden)
        self.txtmlp = nn.Sequential(RMSNorm(txtdim), QLinear(txtdim, features), nn.GELU(approximate="tanh"), QLinear(features, features))
        self.last = LastLayer(features, patch * patch * channels)
        self.tproj = nn.Sequential(nn.GELU(approximate="tanh"), QLinear(features, features * 6))
        self._rope_cache: dict = {}

    def encode_text(self, h: torch.Tensor) -> torch.Tensor:
        # (b, l, layers, txtdim) tapped encoder states to (b, l, features); timestep independent, so cached per prompt
        return self.txtmlp(self.txtfusion(h))

    def rope(self, txtlen: int, gh: int, gw: int, device) -> tuple[torch.Tensor, torch.Tensor]:
        key = (txtlen, gh, gw, str(device))
        hit = self._rope_cache.get(key)
        if hit is None:
            img = torch.zeros(gh, gw, 3, device=device)
            img[..., 1] = torch.arange(gh, device=device)[:, None]
            img[..., 2] = torch.arange(gw, device=device)[None, :]
            pos = torch.cat([torch.zeros(txtlen, 3, device=device), img.reshape(-1, 3)])
            hit = _rope(pos, self.axes, self.theta)
            self._rope_cache = {key: hit}
        return hit

    def forward(self, x: torch.Tensor, sigma: torch.Tensor, txt: torch.Tensor, mask: torch.Tensor | None = None) -> torch.Tensor:
        # x (b, c, h, w) normalized latents, txt (b, l, features) from encode_text, mask (b, l) bool for padded text
        b, c, h, w = x.shape
        p = self.patch
        dt = txt.dtype
        ph, pw = -h % p, -w % p
        if ph or pw:
            x = F.pad(x, (0, pw, 0, ph), mode="circular")
        gh, gw = x.shape[-2] // p, x.shape[-1] // p
        img = x.reshape(b, c, gh, p, gw, p).permute(0, 2, 4, 1, 3, 5).reshape(b, gh * gw, c * p * p)
        img = self.first(img.to(dt))
        t = self.tmlp(timestep_embedding(sigma, self.tdim).unsqueeze(1).to(dt))
        vec = self.tproj(t)
        L = txt.shape[1]
        seq = torch.cat([txt, img], dim=1)
        del img
        rope = self.rope(L, gh, gw, x.device)
        am = None
        if mask is not None and not bool(mask.all()):
            keep = torch.cat([mask, mask.new_ones(b, seq.shape[1] - L)], dim=1)
            am = keep[:, None, None, :]
        lag = []
        for blk in self.blocks:
            poll()
            seq = blk(seq, vec, rope, am)
            if seq.is_cuda:
                # python stays at most two blocks ahead of the gpu, so a cancel does not wait for a queued step
                e = torch.cuda.Event()
                e.record()
                lag.append(e)
                if len(lag) > 2:
                    lag.pop(0).synchronize()
        out = self.last(seq[:, L:], t)
        del seq
        out = out.reshape(b, gh, gw, c, p, p).permute(0, 3, 1, 4, 2, 5).reshape(b, c, gh * p, gw * p)
        return out[:, :, :h, :w]


def config_from(sd: dict[str, torch.Tensor]) -> dict:
    layers = 1 + max(int(k.split(".")[1]) for k in sd if k.startswith("blocks."))
    first = sd["first.weight"]
    hd = 128
    return {
        "features": first.shape[0],
        "channels": first.shape[1] // 4,
        "layers": layers,
        "heads": sd["blocks.0.attn.wq.weight"].shape[0] // hd,
        "kvheads": sd["blocks.0.attn.wk.weight"].shape[0] // hd,
        "hidden": sd["blocks.0.mlp.gate.weight"].shape[0],
        "txtlayers": sd["txtfusion.projector.weight"].shape[1],
        "txtdim": sd["txtfusion.layerwise_blocks.0.prenorm.scale"].shape[0],
        "txtheads": sd["txtfusion.layerwise_blocks.0.attn.wq.weight"].shape[0] // hd,
        "txtkvheads": sd["txtfusion.layerwise_blocks.0.attn.wk.weight"].shape[0] // hd,
        "txthidden": sd["txtfusion.layerwise_blocks.0.mlp.gate.weight"].shape[0],
    }
