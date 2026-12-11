from __future__ import annotations

from ..anima.lora import factors, lora_deltas, read_lora

__all__ = ["aliases", "factors", "lora_deltas", "read_lora"]

# comfy module names to diffusers ones (Krea2Transformer2DModel), for loras trained with diffusers
_DIFFUSERS = [
    ("blocks.", "transformer_blocks."), ("attn.wq", "attn.to_q"), ("attn.wk", "attn.to_k"), ("attn.wv", "attn.to_v"),
    ("attn.gate", "attn.to_gate"), ("attn.wo", "attn.to_out.0"), ("mlp.gate", "ff.gate"), ("mlp.up", "ff.up"),
    ("mlp.down", "ff.down"), ("txtfusion.", "text_fusion."), ("first", "img_in"), ("tmlp.0", "time_embed.linear_1"),
    ("tmlp.2", "time_embed.linear_2"), ("tproj.1", "time_mod_proj"), ("txtmlp.1", "txt_in.linear_1"),
    ("txtmlp.3", "txt_in.linear_2"), ("last.linear", "final_layer.linear"),
]


def _diffusers(b: str) -> str:
    for a, d in _DIFFUSERS:
        if b == a or b.startswith(a) or f".{a}" in b:
            b = b.replace(a, d, 1) if b.startswith(a) else b.replace(f".{a}", f".{d}", 1)
    return b


def aliases(name: str) -> list[str]:
    # name is a QLinear module path in comfy layout ("blocks.3.attn.wq")
    out = []
    for b in dict.fromkeys([name, _diffusers(name)]):
        out += [f"diffusion_model.{b}", f"lora_unet_{b.replace('.', '_')}", f"transformer.{b}", f"model.diffusion_model.{b}",
                f"lycoris_{b.replace('.', '_')}", b]
    return out
