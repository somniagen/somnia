from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F

from ..base import poll
from ..anima.text import TOK_DIR, _escape, _unescape, token_weights
from .dit import QLinear

# qwen3-vl-4b text decoder; krea 2 reads the inputs of these layers (hf hidden_states indices)
TAPS = (2, 5, 8, 11, 14, 17, 20, 23, 26, 29, 32, 35)
PREFIX = (
    "<|im_start|>system\nDescribe the image by detailing the color, shape, size, texture, quantity, text, "
    "spatial relationships of the objects and background:<|im_end|>\n<|im_start|>user\n"
)
SUFFIX = "<|im_end|>\n<|im_start|>assistant\n"
TE_PREFIXES = ["model.language_model.", "model.", "text_encoders.qwen3vl_4b.transformer.model.", "language_model.model.", ""]


class _Norm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-6):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(dim), requires_grad=False)
        self.eps = eps

    def forward(self, x):
        return F.rms_norm(x.float(), (x.shape[-1],), weight=self.weight.float(), eps=self.eps).to(x.dtype)


def _rot(x, cos, sin):
    a, b = x.chunk(2, dim=-1)
    return (x.float() * cos + torch.cat((-b, a), dim=-1).float() * sin).to(x.dtype)


class _Attn(nn.Module):
    def __init__(self, dim: int, heads: int, kvheads: int, hd: int):
        super().__init__()
        self.heads, self.kvheads, self.hd = heads, kvheads, hd
        self.q_proj = QLinear(dim, heads * hd, bias=False)
        self.k_proj = QLinear(dim, kvheads * hd, bias=False)
        self.v_proj = QLinear(dim, kvheads * hd, bias=False)
        self.o_proj = QLinear(heads * hd, dim, bias=False)
        self.q_norm = _Norm(hd)
        self.k_norm = _Norm(hd)

    def forward(self, x, cos, sin):
        b, l, _ = x.shape
        q = _rot(self.q_norm(self.q_proj(x).view(b, l, self.heads, self.hd)).transpose(1, 2), cos, sin)
        k = _rot(self.k_norm(self.k_proj(x).view(b, l, self.kvheads, self.hd)).transpose(1, 2), cos, sin)
        v = self.v_proj(x).view(b, l, self.kvheads, self.hd).transpose(1, 2)
        r = self.heads // self.kvheads
        k, v = k.repeat_interleave(r, dim=1), v.repeat_interleave(r, dim=1)
        o = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        return self.o_proj(o.transpose(1, 2).reshape(b, l, -1))


class _Mlp(nn.Module):
    def __init__(self, dim: int, hidden: int):
        super().__init__()
        self.gate_proj = QLinear(dim, hidden, bias=False)
        self.up_proj = QLinear(dim, hidden, bias=False)
        self.down_proj = QLinear(hidden, dim, bias=False)

    def forward(self, x):
        return self.down_proj(F.silu(self.gate_proj(x)) * self.up_proj(x))


class _Layer(nn.Module):
    def __init__(self, dim, heads, kvheads, hd, hidden):
        super().__init__()
        self.input_layernorm = _Norm(dim)
        self.post_attention_layernorm = _Norm(dim)
        self.self_attn = _Attn(dim, heads, kvheads, hd)
        self.mlp = _Mlp(dim, hidden)

    def forward(self, x, cos, sin):
        x = x + self.self_attn(self.input_layernorm(x), cos, sin)
        return x + self.mlp(self.post_attention_layernorm(x))


class Qwen3VLText(nn.Module):
    """text half of qwen3-vl, only the layers krea 2 taps. text positions are equal on all three mrope axes,
    which makes the interleaved mrope a plain rope."""

    def __init__(self, vocab=151936, dim=2560, layers=35, heads=32, kvheads=8, hd=128, hidden=9728, theta=5_000_000.0):
        super().__init__()
        self.embed_tokens = nn.Embedding(vocab, dim)
        self.layers = nn.ModuleList([_Layer(dim, heads, kvheads, hd, hidden) for _ in range(layers)])
        self.hd, self.theta = hd, theta

    @torch.no_grad()
    def forward(self, ids: torch.Tensor, dtype: torch.dtype, device: torch.device) -> torch.Tensor:
        # the embedding table may stay on the cpu, only the looked up rows move
        x = self.embed_tokens(ids.to(self.embed_tokens.weight.device)).to(device, dtype)
        ids = ids.to(device)
        pos = torch.arange(ids.shape[1], device=ids.device, dtype=torch.float32)
        inv = 1.0 / self.theta ** (torch.arange(0, self.hd, 2, device=ids.device, dtype=torch.float32) / self.hd)
        f = pos[:, None] * inv[None]
        emb = torch.cat((f, f), dim=-1)
        cos, sin = emb.cos(), emb.sin()
        taps = []
        for i, layer in enumerate(self.layers):
            poll()
            if i in TAPS:
                taps.append(x)
            x = layer(x, cos, sin)
        if len(self.layers) in TAPS:
            taps.append(x)
        return torch.stack(taps, dim=2)


def te_prefix(keys) -> str | None:
    keys = set(keys)
    for p in TE_PREFIXES:
        if f"{p}layers.0.self_attn.q_norm.weight" in keys and f"{p}embed_tokens.weight" in keys and f"{p}layers.30.mlp.up_proj.weight" in keys:
            return p
    return None


class Krea2Tokenizer:
    def __init__(self):
        from transformers import Qwen2Tokenizer

        self.tok = Qwen2Tokenizer.from_pretrained(str(TOK_DIR / "qwen25_tokenizer"))
        self.prefix = self.tok(PREFIX)["input_ids"]
        self.suffix = self.tok(SUFFIX)["input_ids"]

    def __call__(self, text: str) -> tuple[list[int], int]:
        # (ids, number of leading template tokens the conditioning drops). weights are parsed off like comfy does
        # but not applied, krea 2 prompts are plain sentences
        body = "".join(_unescape(s) for s, _ in token_weights(_escape(text), 1.0))
        ids = self.prefix + (self.tok(body)["input_ids"] if body else []) + self.suffix
        return ids, len(self.prefix)
