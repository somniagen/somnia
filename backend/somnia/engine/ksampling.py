from __future__ import annotations

import math
from typing import Callable

import numpy as np
import torch

# k-diffusion style samplers in variance exploding space (x = x0 + sigma * eps) for eps / v prediction unets.
# model(x, sigma, i) returns the denoised prediction, cfg++ samplers also read model.uncond (the uncond prediction)

SAMPLERS = [
    "euler_a", "euler", "dpmpp_2m", "dpmpp_2m_sde", "dpmpp_3m_sde", "dpmpp_sde", "uni_pc", "heun", "ddim", "lcm",
    "res_multistep", "gradient_estimation", "euler_cfg_pp", "dpmpp_2m_cfg_pp",
]
SCHEDULERS = ["normal", "karras", "exponential", "sgm_uniform", "simple", "beta", "ays"]

# align your steps sigmas for sdxl (10 steps), log linear interpolated to other counts
AYS_SDXL = [14.6146, 6.3184, 3.7682, 2.1811, 1.3405, 0.8621, 0.5551, 0.3799, 0.2332, 0.1114, 0.0292]

Denoiser = Callable[[torch.Tensor, float, int], torch.Tensor]


def sigma_table(alphas_cumprod: torch.Tensor) -> torch.Tensor:
    # zero terminal snr schedules end at alpha 0, clamp like comfy so sigma_max stays finite
    ac = alphas_cumprod.double().clamp_min(4.8973451890853435e-08)
    return ((1 - ac) / ac).sqrt().float()


class Schedule:
    def __init__(self, table: torch.Tensor):
        self.sigmas = table
        self.log_sigmas = table.log()

    @property
    def sigma_min(self) -> float:
        return float(self.sigmas[0])

    @property
    def sigma_max(self) -> float:
        return float(self.sigmas[-1])

    def t(self, sigma: float) -> float:
        # fractional timestep for a sigma, linear in log sigma
        ls = self.log_sigmas.numpy()
        return float(np.interp(math.log(max(sigma, 1e-10)), ls, np.arange(len(ls))))

    def sigma(self, t: float) -> float:
        ls = self.log_sigmas.numpy()
        return float(np.exp(np.interp(t, np.arange(len(ls)), ls)))


def _beta_ppf(q, a, b):
    from .anima.sampling import _beta_ppf as f

    return f(q, a, b)


def get_sigmas(sched: Schedule, name: str, steps: int) -> torch.Tensor:
    n = len(sched.sigmas)
    smin, smax = sched.sigma_min, sched.sigma_max
    if name == "karras":
        ramp = np.linspace(0, 1, steps)
        rho = 7.0
        lo, hi = smin ** (1 / rho), smax ** (1 / rho)
        sig = list((hi + ramp * (lo - hi)) ** rho)
    elif name == "exponential":
        sig = list(np.exp(np.linspace(math.log(smax), math.log(smin), steps)))
    elif name == "sgm_uniform":
        sig = [sched.sigma(t) for t in np.linspace(n - 1, 0, steps + 1)[:-1]]
    elif name == "simple":
        ss = n / steps
        sig = [float(sched.sigmas[-(1 + int(x * ss))]) for x in range(steps)]
    elif name == "beta":
        ts = np.rint(_beta_ppf(1 - np.linspace(0, 1, steps, endpoint=False), 0.6, 0.6) * (n - 1))
        sig, last = [], -1
        for t in ts:
            if t != last:
                sig.append(float(sched.sigmas[int(t)]))
            last = t
    elif name == "ays":
        ys = np.log(np.array(AYS_SDXL))
        sig = list(np.exp(np.interp(np.linspace(0, 1, steps + 1), np.linspace(0, 1, len(ys)), ys)))[:-1]
    else:
        sig = [sched.sigma(t) for t in np.linspace(n - 1, 0, steps)]
    return torch.tensor([float(s) for s in sig] + [0.0])


def sigmas_for(sched: Schedule, name: str, steps: int, denoise: float, total: int = 0) -> torch.Tensor:
    if denoise >= 0.9999:
        return get_sigmas(sched, name, steps)
    if denoise <= 0:
        return torch.tensor([])
    total = max(steps, total or int(steps / denoise))
    return get_sigmas(sched, name, total)[-(steps + 1):]


def _noise(x: torch.Tensor, seed: int):
    g = torch.Generator("cpu").manual_seed(int(seed) + 1)
    return lambda: torch.randn(x.shape, generator=g, dtype=torch.float32).to(x.device)


def _ancestral(s: float, sn: float, eta: float = 1.0) -> tuple[float, float]:
    if not sn or not eta:
        return sn, 0.0
    up = min(sn, eta * (sn**2 * (s**2 - sn**2) / s**2) ** 0.5)
    return (sn**2 - up**2) ** 0.5, up


@torch.no_grad()
def sample(name: str, model: Denoiser, x: torch.Tensor, sigmas: torch.Tensor, seed: int, noise_fn=None) -> torch.Tensor:
    sig = [float(s) for s in sigmas]
    n = len(sig) - 1
    noise = noise_fn or _noise(x, seed)
    if name in ("euler", "ddim"):
        for i in range(n):
            d0 = model(x, sig[i], i)
            x = d0 if sig[i + 1] == 0 else x + (x - d0) / sig[i] * (sig[i + 1] - sig[i])
        return x
    if name == "euler_a":
        for i in range(n):
            d0 = model(x, sig[i], i)
            down, up = _ancestral(sig[i], sig[i + 1])
            x = x + (x - d0) / sig[i] * (down - sig[i])
            if up:
                x = x + noise() * up
        return x
    if name == "heun":
        for i in range(n):
            s, sn = sig[i], sig[i + 1]
            d0 = model(x, s, i)
            d = (x - d0) / s
            if sn == 0:
                x = d0
                continue
            x2 = x + d * (sn - s)
            d2 = (x2 - model(x2, sn, i)) / sn
            x = x + (d + d2) / 2 * (sn - s)
        return x
    if name == "lcm":
        for i in range(n):
            x = model(x, sig[i], i)
            if sig[i + 1] > 0:
                x = x + noise() * sig[i + 1]
        return x
    if name == "gradient_estimation":
        old = None
        for i in range(n):
            d = (x - model(x, sig[i], i)) / sig[i]
            dt = sig[i + 1] - sig[i]
            x = x + (d if old is None else d + (d - old)) * dt
            old = d
        return x
    if name == "euler_cfg_pp":
        for i in range(n):
            d0 = model(x, sig[i], i)
            x = d0 + (x - model.uncond) / sig[i] * sig[i + 1]
        return x
    if name in ("dpmpp_2m", "res_multistep", "dpmpp_2m_cfg_pp"):
        return _multistep(name, model, x, sig)
    if name == "dpmpp_2m_sde":
        return _dpmpp_2m_sde(model, x, sig, noise)
    if name == "dpmpp_3m_sde":
        return _dpmpp_3m_sde(model, x, sig, noise)
    if name == "dpmpp_sde":
        return _dpmpp_sde(model, x, sig, noise)
    if name == "uni_pc":
        return _uni_pc(model, x, sig)
    raise ValueError(f"unknown sampler {name}")


def _multistep(name: str, model: Denoiser, x, sig):
    old = old_u = None
    h_last = None
    for i in range(len(sig) - 1):
        d0 = model(x, sig[i], i)
        s, sn = sig[i], sig[i + 1]
        if sn == 0:
            x = d0
            old = d0
            continue
        h = math.log(s / sn)
        if name == "dpmpp_2m_cfg_pp":
            u = model.uncond
            mix = -math.exp(-h) * u
            if old_u is not None:
                mix = mix - math.expm1(-h) * (1 / (2 * (h_last / h))) * (d0 - old_u)
            x = d0 + mix + math.exp(-h) * x
            old_u, h_last = u, h
            continue
        if old is None:
            x = (sn / s) * x - math.expm1(-h) * d0
        elif name == "dpmpp_2m":
            r = math.log(sig[i - 1] / s) / h
            x = (sn / s) * x - math.expm1(-h) * ((1 + 1 / (2 * r)) * d0 - (1 / (2 * r)) * old)
        else:
            c2 = -math.log(sig[i - 1] / s) / h
            phi1 = math.expm1(-h) / -h
            phi2 = (phi1 - 1.0) / -h
            b2 = phi2 / c2
            x = (sn / s) * x + h * ((phi1 - b2) * d0 + b2 * old)
        old = d0
    return x


def _dpmpp_2m_sde(model, x, sig, noise, eta: float = 1.0):
    old = h_last = None
    for i in range(len(sig) - 1):
        d0 = model(x, sig[i], i)
        s, sn = sig[i], sig[i + 1]
        if sn == 0:
            x = d0
        else:
            h = math.log(s / sn)
            eh = eta * h
            x = sn / s * math.exp(-eh) * x - math.expm1(-h - eh) * d0
            if old is not None:
                x = x - 0.5 * math.expm1(-h - eh) * (h / h_last) * (d0 - old)
            x = x + noise() * sn * math.sqrt(-math.expm1(-2 * eh))
            h_last = h
        old = d0
    return x


def _dpmpp_3m_sde(model, x, sig, noise, eta: float = 1.0):
    o1 = o2 = h1 = h2 = None
    for i in range(len(sig) - 1):
        d0 = model(x, sig[i], i)
        s, sn = sig[i], sig[i + 1]
        if sn == 0:
            x = d0
        else:
            h = math.log(s / sn)
            he = h * (eta + 1)
            x = math.exp(-he) * x - math.expm1(-he) * d0
            phi2 = math.expm1(-he) / he + 1
            if h2 is not None:
                r0, r1 = h1 / h, h2 / h
                a = (d0 - o1) / r0
                b = (o1 - o2) / r1
                d1 = a + (a - b) * r0 / (r0 + r1)
                d2 = (a - b) / (r0 + r1)
                x = x + phi2 * d1 - (phi2 / he - 0.5) * d2
            elif h1 is not None:
                x = x + phi2 * (d0 - o1) / (h1 / h)
            x = x + noise() * sn * math.sqrt(-math.expm1(-2 * h * eta))
            h2, h1 = h1, h
        o2, o1 = o1, d0
    return x


def _dpmpp_sde(model, x, sig, noise, r: float = 0.5):
    for i in range(len(sig) - 1):
        s, sn = sig[i], sig[i + 1]
        d0 = model(x, s, i)
        if sn == 0:
            x = d0
            continue
        t, tn = -math.log(s), -math.log(sn)
        h = tn - t
        sm = math.exp(-(t + h * r))
        down, up = _ancestral(s, sm)
        x2 = (down / s) * x - math.expm1(-(math.log(s / down))) * d0
        x2 = x2 + noise() * up
        d2 = model(x2, sm, i)
        down, up = _ancestral(s, sn)
        dd = (1 - 1 / (2 * r)) * d0 + (1 / (2 * r)) * d2
        x = (down / s) * x - math.expm1(-math.log(s / down)) * dd
        x = x + noise() * up
    return x


def _uni_pc(model, x, sig, max_order: int = 2):
    # unipc bh2 with data prediction (predictor + corrector), lower order on the last steps like diffusers
    n = len(sig) - 1
    ms: list[torch.Tensor] = []
    lams: list[float] = []
    last_x = None
    order = 1
    for i in range(n):
        s = sig[i]
        d0 = model(x, s, i)
        lam = -math.log(s)
        if last_x is not None:
            x = _unic(d0, last_x, ms, lams, order, s, sig[i - 1])
        ms.append(d0)
        lams.append(lam)
        del ms[:-3], lams[:-3]
        sn = sig[i + 1]
        if sn == 0:
            x = d0
            break
        order = min(max_order, n - i, len(ms))
        last_x = x
        h = -math.log(sn) - lam
        bh = math.expm1(-h)
        x = (sn / s) * x - bh * d0
        if order == 2:
            r1 = (lams[-2] - lam) / h
            x = x - bh * 0.5 * (ms[-2] - d0) / r1
    return x


def _unic(dt, last_x, ms, lams, order: int, s: float, s0: float):
    m0 = ms[-1]
    h = -math.log(s) - lams[-1]
    hh = -h
    phi1 = math.expm1(hh)
    bh = phi1
    rks, d1s = [], []
    for k in range(1, order):
        rk = (lams[-(k + 1)] - lams[-1]) / h
        rks.append(rk)
        d1s.append((ms[-(k + 1)] - m0) / rk)
    rks.append(1.0)
    if order == 1:
        rhos = [0.5]
    else:
        hk = phi1 / hh - 1
        fact = 1
        R, b = [], []
        for j in range(1, order + 1):
            R.append([r ** (j - 1) for r in rks])
            b.append(hk * fact / bh)
            fact *= j + 1
            hk = hk / hh - 1 / fact
        rhos = list(np.linalg.solve(np.array(R), np.array(b)))
    x = (s / s0) * last_x - phi1 * m0
    corr = sum(float(rhos[k]) * d1s[k] for k in range(len(d1s))) if d1s else 0
    return x - bh * (corr + float(rhos[-1]) * (dt - m0))
