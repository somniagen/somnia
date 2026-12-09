from __future__ import annotations

import logging
import threading

import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image

from ..config import DATA_DIR

log = logging.getLogger(__name__)

HF_CACHE = DATA_DIR / "hf"
MAX_SIDE = 640
_lock = threading.Lock()
_models: dict[str, object] = {}
_failed: set[str] = set()


def _dev() -> str:
    from . import device

    return device.kind()


def _local(repo: str) -> str | None:
    from .. import assets

    p = assets.local_path("taesdxl")
    if p is None:
        return None
    # a cached hub snapshot loads by repo id, a downloaded asset folder by path
    return str(p) if p.is_dir() else repo


def taesd(repo: str = "madebyollin/taesdxl"):
    with _lock:
        if repo in _failed:
            return None
        m = _models.get(repo)
        if m is None:
            src = _local(repo)
            # not downloaded yet, the assets offer asks the user; linear previews until then
            if src is None:
                return None
            try:
                from diffusers import AutoencoderTiny

                m = AutoencoderTiny.from_pretrained(src, torch_dtype=torch.float16, cache_dir=str(HF_CACHE), local_files_only=True)
                m.encoder = None
                m.to(_dev()).eval().requires_grad_(False)
            except Exception as e:
                log.warning("taesd unavailable (%s), using linear previews", e)
                _failed.add(repo)
                return None
            _models[repo] = m
        return m


def _conv(n_in: int, n_out: int, **kw) -> nn.Conv2d:
    return nn.Conv2d(n_in, n_out, 3, padding=1, **kw)


class _Clamp(nn.Module):
    def forward(self, x):
        return torch.tanh(x / 3) * 3


class _MemBlock(nn.Module):
    def __init__(self, n_in: int, n_out: int):
        super().__init__()
        self.conv = nn.Sequential(_conv(n_in, n_out), nn.ReLU(inplace=True), _conv(n_out, n_out), nn.ReLU(inplace=True), _conv(n_out, n_out))
        self.skip = nn.Conv2d(n_in, n_out, 1, bias=False) if n_in != n_out else nn.Identity()
        self.act = nn.ReLU(inplace=True)

    def forward(self, x):
        return self.act(self.conv(x) + self.skip(x))


class _TGrow(nn.Module):
    def __init__(self, n_f: int):
        super().__init__()
        self.conv = nn.Conv2d(n_f, n_f, 1, bias=False)

    def forward(self, x):
        return self.conv(x)


def _taehv_decoder(latent_channels: int = 16) -> nn.Sequential:
    # single frame taehv decoder (time upscaling disabled, memory = zeros)
    n = [256, 128, 64, 64]
    return nn.Sequential(
        _Clamp(), _conv(latent_channels, n[0]), nn.ReLU(inplace=True),
        _MemBlock(n[0], n[0]), _MemBlock(n[0], n[0]), _MemBlock(n[0], n[0]), nn.Upsample(scale_factor=2), _TGrow(n[0]), _conv(n[0], n[1], bias=False),
        _MemBlock(n[1], n[1]), _MemBlock(n[1], n[1]), _MemBlock(n[1], n[1]), nn.Upsample(scale_factor=2), _TGrow(n[1]), _conv(n[1], n[2], bias=False),
        _MemBlock(n[2], n[2]), _MemBlock(n[2], n[2]), _MemBlock(n[2], n[2]), nn.Upsample(scale_factor=2), _TGrow(n[2]), _conv(n[2], n[3], bias=False),
        nn.ReLU(inplace=True), _conv(n[3], 3),
    )  # fmt: skip


def taew():
    key = "taew2_1"
    with _lock:
        if key in _failed:
            return None
        m = _models.get(key)
        if m is not None:
            return m
        try:
            from safetensors.torch import load_file

            from .. import assets

            path = assets.local_path("taew21")
            if path is None:
                return None
            sd = {k[len("decoder."):]: v for k, v in load_file(str(path)).items() if k.startswith("decoder.")}
            m = _taehv_decoder()
            own = m.state_dict()
            for k, v in own.items():
                if k.endswith(".conv.0.weight"):
                    # the second half multiplies the previous video frame, always zero in image previews
                    sd[k] = sd[k][:, :v.shape[1]]
                if v.shape != sd[k].shape:
                    sd[k] = sd[k][-v.shape[0]:]
            m.load_state_dict(sd)
            m = m.to(_dev(), torch.float16).eval().requires_grad_(False)
        except Exception as e:
            log.warning("taew2.1 unavailable (%s), using linear previews", e)
            _failed.add(key)
            return None
        _models[key] = m
        return m


def _area(x: torch.Tensor, size: tuple[int, int]) -> torch.Tensor:
    # mps has no area pooling for non divisible sizes, antialiased bilinear is just as smooth
    if x.device.type == "mps":
        return F.interpolate(x, size=size, mode="bilinear", antialias=True, align_corners=False)
    return F.interpolate(x, size=size, mode="area")


def to_pil(x: torch.Tensor, max_side: int = MAX_SIDE) -> Image.Image:
    h, w = x.shape[-2:]
    if max(h, w) > max_side:
        k = max_side / max(h, w)
        x = _area(x[None].float(), (max(1, int(h * k)), max(1, int(w * k))))[0]
    x = x.float().clamp(0, 1).mul(255).round().byte().permute(1, 2, 0).cpu().numpy()
    img = Image.fromarray(x)
    s = max_side / max(img.size)
    if s < 1:
        img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.BILINEAR)
    return img


def _shrink(lat: torch.Tensor, max_side: int) -> torch.Tensor:
    h, w = lat.shape[-2:]
    lim = max(8, max_side // 5)
    if max(h, w) <= lim:
        return lat
    s = lim / max(h, w)
    return _area(lat, (max(1, round(h * s)), max(1, round(w * s))))


def _strips(fn, lat: torch.Tensor, max_px: int = 1_100_000, pad: int = 8) -> torch.Tensor:
    # decode in horizontal strips so big latents never spike vram; tiny vaes have a small receptive field
    h, w = lat.shape[-2:]
    rows = max(16, max_px // (w * 64))
    if rows >= h:
        return fn(lat)
    parts = []
    for y in range(0, h, rows):
        y0, y1 = max(0, y - pad), min(h, y + rows + pad)
        out = fn(lat[..., y0:y1, :])
        sc = out.shape[-2] // (y1 - y0)
        parts.append(out[..., (y - y0) * sc : (y - y0 + min(rows, h - y)) * sc, :])
    return torch.cat(parts, dim=-2)


def _preview_latent(lat: torch.Tensor, max_side: int):
    h, w = lat.shape[-2:]
    scale = min(8.0, max_side / max(h, w))
    size = (max(1, int(w * scale)), max(1, int(h * scale)))
    if scale < 8:
        # decode only enough cells for the displayed preview, including partial edge cells
        lat = _area(lat.float(), ((size[1] + 7) // 8, (size[0] + 7) // 8)).to(lat.dtype)
    return lat, size


def _preview_image(rgb: torch.Tensor, size: tuple[int, int]) -> Image.Image:
    image = to_pil(rgb, max(rgb.shape[-2:]))
    return image if image.size == size else image.resize(size, Image.Resampling.BILINEAR)


@torch.no_grad()
def sdxl_preview(latents: torch.Tensor, max_side: int = MAX_SIDE) -> Image.Image | None:
    # latents: unet space (scaled) sdxl latents, ideally the predicted x0
    m = taesd()
    if m is None:
        return _linear(_shrink(latents[:1].float(), max_side)[0], _SDXL_RGB, None, max_side)
    lat = latents[:1].to(m.device, torch.float16)
    lat, size = _preview_latent(lat, max_side)
    out = _strips(lambda z: m.decode(z).sample, lat)[0]
    return _preview_image((out + 1) / 2, size)


@torch.no_grad()
def wan_preview(latents: torch.Tensor, max_side: int = MAX_SIDE, rgb_factors=None, rgb_bias=None) -> Image.Image | None:
    # latents: (b, 16, 1, h, w) normalized wan 2.1 latents, ideally the predicted x0
    m = taew()
    if m is None:
        if rgb_factors is None:
            return None
        lat = _shrink(latents[:1, :, 0].float(), max_side)
        return _linear(lat[0], torch.tensor(rgb_factors), torch.tensor(rgb_bias), max_side)
    lat = latents[:1, :, 0].to(next(m.parameters()).device, torch.float16)
    lat, size = _preview_latent(lat, max_side)
    out = _strips(m, lat)[0]
    return _preview_image(out, size)


_SDXL_RGB = torch.tensor(
    [[0.3651, 0.4232, 0.4341], [-0.2533, -0.0042, 0.1068], [0.1076, 0.1111, -0.0362], [-0.3165, -0.2492, -0.2188]]
)


def _linear(lat: torch.Tensor, factors: torch.Tensor, bias: torch.Tensor | None, max_side: int) -> Image.Image:
    rgb = torch.einsum("chw,cr->rhw", lat.float().cpu(), factors.float())
    if bias is not None:
        rgb = rgb + bias.float().view(3, 1, 1)
    img = to_pil((rgb + 1) / 2, 4096)
    s = max_side / max(img.size)
    return img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.BILINEAR)


def unload() -> None:
    with _lock:
        _models.clear()
