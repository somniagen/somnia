from __future__ import annotations

import numpy as np
import torch


def apg(dc: torch.Tensor, du: torch.Tensor, scale: float, eta: float = 0.0) -> torch.Tensor:
    """adaptive projected guidance (sadat et al. 2024) on denoised predictions: the part of the guidance parallel to
    the cond prediction mostly oversaturates, so only eta of it is kept"""
    dims = list(range(1, dc.ndim))
    g = dc - du
    unit = dc / (dc * dc).sum(dim=dims, keepdim=True).sqrt().clamp_min(1e-8)
    par = (g * unit).sum(dim=dims, keepdim=True) * unit
    return dc + (scale - 1) * (g - par + eta * par)


def rescale(d: torch.Tensor, dc: torch.Tensor, x: torch.Tensor, sigma: float, phi: float) -> torch.Tensor:
    # cfg rescale (lin et al. 2023) in noise space, the guided noise keeps the cond noise's std
    dims = list(range(1, d.ndim))
    e, ec = (x - d) / sigma, (x - dc) / sigma
    r = e * (ec.std(dim=dims, keepdim=True) / e.std(dim=dims, keepdim=True).clamp_min(1e-8))
    return x - sigma * (phi * r + (1 - phi) * e)


def detail_schedule(steps: int, amount: float, start: float = 0.2, end: float = 0.8, bias: float = 0.5, smooth: bool = True) -> np.ndarray:
    """detail daemon: per step multiplier m, the model is told sigma * (1 - m) while the sampler keeps the true sigma,
    so it removes a little less noise than it thinks and leaves more detail. a smooth bump from start to end"""
    out = np.zeros(steps)
    if steps < 2 or amount == 0:
        return out
    mid = start + bias * (end - start)
    a, m, b = (int(round(v * (steps - 1))) for v in (start, mid, end))
    up = np.linspace(0, 1, m - a + 1)
    down = np.linspace(1, 0, b - m + 1)
    if smooth:
        up, down = 0.5 * (1 - np.cos(up * np.pi)), 0.5 * (1 - np.cos(down * np.pi))
    out[a : m + 1] = up * amount
    out[m : b + 1] = down * amount
    return out
