from __future__ import annotations

import numpy as np
import torch


def slerp(a: torch.Tensor, b: torch.Tensor, t: float) -> torch.Tensor:
    # per sample spherical interpolation between two noise tensors (a1111 style variation seeds)
    if t <= 0:
        return a
    if t >= 1:
        return b
    x, y = a.flatten(1).float(), b.flatten(1).float().to(a.device)
    xn = x / x.norm(dim=1, keepdim=True).clamp(min=1e-8)
    yn = y / y.norm(dim=1, keepdim=True).clamp(min=1e-8)
    dot = (xn * yn).sum(1, keepdim=True).clamp(-1, 1)
    om = torch.acos(dot)
    so = torch.sin(om)
    res = torch.where(
        dot.abs() > 0.9995,
        (1 - t) * x + t * y,
        (torch.sin((1 - t) * om) / so.clamp(min=1e-8)) * x + (torch.sin(t * om) / so.clamp(min=1e-8)) * y,
    )
    return res.reshape(a.shape).to(a.dtype)


# a1111 / forge "GPU" random source: torch cuda randn is philox 4x32-10 with box muller, emulated in numpy so a
# seed gives the same noise on any device. cuda only matches it up to sm count * 1536 elements (a 3060 differs past
# 43008), so the emulation reproduces images from larger gpus better than the local cuda generator would
_PM = (0xD2511F53, 0xCD9E8D57)
_PW = (0x9E3779B9, 0xBB67AE85)
_INV32 = np.float32(2.3283064e-10)
_INV32_2PI = np.float32(2.3283064e-10 * 6.2831855)


def _mulhilo(a: np.ndarray, m: int) -> tuple[np.ndarray, np.ndarray]:
    p = a.astype(np.uint64) * np.uint64(m)
    return (p >> np.uint64(32)).astype(np.uint32), (p & np.uint64(0xFFFFFFFF)).astype(np.uint32)


def _philox(ctr: list[np.ndarray], key: list[np.ndarray]) -> list[np.ndarray]:
    k0, k1 = key
    for r in range(10):
        hi0, lo0 = _mulhilo(ctr[0], _PM[0])
        hi1, lo1 = _mulhilo(ctr[2], _PM[1])
        ctr = [hi1 ^ ctr[1] ^ k0, lo1, hi0 ^ ctr[3] ^ k1, lo0]
        if r < 9:
            k0 = (k0 + np.uint32(_PW[0])).astype(np.uint32)
            k1 = (k1 + np.uint32(_PW[1])).astype(np.uint32)
    return ctr


class PhiloxGenerator:
    def __init__(self, seed: int):
        self.seed = int(seed) & 0xFFFFFFFFFFFFFFFF
        self.offset = 0

    def randn(self, shape: tuple[int, ...]) -> torch.Tensor:
        n = int(np.prod(shape))
        with np.errstate(over="ignore"):
            ctr = [np.full(n, self.offset, np.uint32), np.zeros(n, np.uint32), np.arange(n, dtype=np.uint32), np.zeros(n, np.uint32)]
            key = [np.full(n, self.seed & 0xFFFFFFFF, np.uint32), np.full(n, self.seed >> 32, np.uint32)]
            self.offset += 1
            g = _philox(ctr, key)
        u = g[0].astype(np.float32) * _INV32 + _INV32 / 2
        v = g[1].astype(np.float32) * _INV32_2PI + _INV32_2PI / 2
        out = (np.sqrt(-2.0 * np.log(u)) * np.sin(v)).astype(np.float32)
        return torch.from_numpy(out.reshape(shape))


class A1111Noise:
    # per image generators like a1111's ImageRNG: first() draws the initial latent noise for seed + i,
    # next() keeps drawing from the same generators (reseeded at seed + i + ensd when ensd is set)
    def __init__(self, shape: tuple[int, ...], seeds: list[int], source: str = "gpu", ensd: int = 0):
        self.shape = tuple(shape)
        self.seeds = [int(s) for s in seeds]
        self.source = source
        self.ensd = int(ensd or 0)
        self.gens = [self._gen(s) for s in self.seeds]

    def _gen(self, seed: int):
        if self.source == "cpu":
            return torch.Generator("cpu").manual_seed(seed)
        return PhiloxGenerator(seed)

    def _draw(self, g) -> torch.Tensor:
        if isinstance(g, PhiloxGenerator):
            return g.randn(self.shape)
        return torch.randn(self.shape, generator=g, device=g.device, dtype=torch.float32).cpu()

    def first(self) -> torch.Tensor:
        x = torch.stack([self._draw(g) for g in self.gens])
        if self.ensd:
            self.gens = [self._gen(s + self.ensd) for s in self.seeds]
        return x

    def next(self) -> torch.Tensor:
        return torch.stack([self._draw(g) for g in self.gens])
