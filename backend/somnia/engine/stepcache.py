from __future__ import annotations

import torch


class StepCache:
    """step cache. each step runs the model's cheap outer part, compares a probe tensor to the one from the last full
    step and when the relative l1 change stays under threshold the expensive inner part is reused. without a
    threshold it reuses on a fixed rhythm, max_skip steps after every full one"""

    def __init__(self, threshold: float | None, max_skip: int = 3):
        self.threshold = threshold
        self.max_skip = max_skip
        self.ref: torch.Tensor | None = None
        self.skipped = 0
        self.hits = 0
        # the sampler turns this off for steps that must run in full (composition forming, the last step)
        self.allow = False
        # set on guidance cached steps: the batch is cond only, so run in full and leave the cached state alone
        self.bypass = False

    def window(self, i: int, total: int) -> None:
        self.allow = total * 0.2 <= i < total - 1

    def check(self, probe: torch.Tensor) -> bool:
        r = self.ref
        hit = (
            self.allow
            and r is not None
            and r.shape == probe.shape
            and self.skipped < self.max_skip
            # float() keeps this working on mlx arrays too
            and (self.threshold is None or float((probe - r).abs().mean()) / max(float(r.abs().mean()), 1e-8) < self.threshold)
        )
        if hit:
            self.skipped += 1
            self.hits += 1
        else:
            self.ref = probe
            self.skipped = 0
        return hit


class Forecast:
    """spectrum style step forecast: after a warmup of full steps the block stack output is predicted on most steps
    from its history (chebyshev ridge fit over step time blended with a first order newton step) and the blocks are
    skipped. full steps come on a window that grows after each one, the last steps always run in full. the forecast is
    a weighted sum of stored tensors, so it works on torch and mlx alike"""

    def __init__(self, total: int, warmup: int = 6, window: float = 2.0, flex: float = 0.25, w: float = 0.3, m: int = 3, lam: float = 0.1, tail: int = 3, keep: int = 4):
        self.total, self.warmup, self.tail = total, warmup, tail
        self.win, self.flex, self.w, self.m, self.lam, self.keep = window, flex, w, m, lam, keep
        self.hist: list[tuple[float, tuple[str, ...], object]] = []
        self.eligible: list[tuple[float, tuple[str, ...], object]] = []
        self.kinds: tuple[str, ...] = ()
        self.i = 0
        self.next_full = 0
        self.full = True
        self.hits = 0

    def _tau(self, i: int) -> float:
        return 2.0 * i / max(self.total - 1, 1) - 1.0

    def step(self, i: int, kinds: list[str]) -> None:
        self.i = i
        self.kinds = tuple(kinds)
        self.eligible = [item for item in self.hist if all(k in item[1] for k in kinds)]
        tail = i >= self.total - self.tail or i < self.warmup
        self.full = tail or len(self.eligible) < 2 or i >= self.next_full

    def reset(self) -> None:
        self.hist.clear()
        self.eligible.clear()
        self.full = True

    def record(self, h) -> None:
        self.hist.append((self._tau(self.i), self.kinds, h))
        del self.hist[: -self.keep]
        if self.i >= self.warmup - 1:
            self.next_full = self.i + max(1, round(self.win))
            self.win += self.flex

    def predict(self, concat):
        import numpy as np

        taus = np.array([t for t, _, _ in self.eligible], dtype=np.float64)
        t = self._tau(self.i)
        X = np.polynomial.chebyshev.chebvander(taus, self.m)
        x = np.polynomial.chebyshev.chebvander(np.array([t]), self.m)
        a = (x @ np.linalg.solve(X.T @ X + self.lam * np.eye(self.m + 1), X.T))[0]
        n = np.zeros_like(a)
        t1, t0 = taus[-1], taus[-2]
        r = (t - t1) / (t1 - t0) if t1 != t0 else 0.0
        n[-1], n[-2] = 1 + r, -r
        a = self.w * a + (1 - self.w) * n
        out = None
        for c, (_, kinds, h) in zip(a, self.eligible):
            batch = h.shape[0] // len(kinds)
            if self.kinds == kinds[:len(self.kinds)]:
                h = h[: batch * len(self.kinds)]
            else:
                # When CFG is cached, PAG still needs its own history after the cond rows.
                indices = [kinds.index(k) for k in self.kinds]
                h = concat([h[i * batch : (i + 1) * batch] for i in indices], 0)
            out = h * float(c) if out is None else out + h * float(c)
        self.hits += 1
        return out


class GuidanceCache:
    """cfg guidance cache. the guidance direction (cond - uncond) drifts slowly once the composition has formed, so cached
    steps run only the cond half and reuse the direction of the last full step: light caches every other step, fast two
    of every three. floor reuses the direction on every step below that sigma (anima's cond and uncond agree there),
    level 0 keeps only that"""

    def __init__(self, level: int, floor: float | None = None):
        self.every = (3 if level >= 2 else 2) if level >= 1 else None
        self.floor = floor
        self.delta = None
        self.reuse = False
        self.k = 0
        self.hits = 0

    def window(self, i: int, total: int, sigma: float | None = None) -> None:
        if self.floor is not None and sigma is not None and sigma < self.floor and self.delta is not None:
            self.reuse = True
            self.hits += 1
            return
        # few step runs move too far per step for a stale direction, and the composition forms over the first ~40%
        if self.every is None or total < 12 or not (total * 0.4 <= i < total - 1) or self.delta is None:
            self.k = 0
            self.reuse = False
            return
        self.k += 1
        self.reuse = self.k % self.every != 0
        self.hits += self.reuse

    def guide(self, cond, cfg: float):
        # uncond + (cond - uncond) * cfg, with the cached direction
        return cond + self.delta * (cfg - 1)


def attach_guidance(unet, gc: GuidanceCache, off=None):
    """diffusers runs uncond and cond as one batch (uncond first). on cached steps only the cond half goes through the
    unet and the uncond half is rebuilt from the cached direction. off(timestep) true turns guidance off for that step
    (cond only, uncond = cond). returns a detach function"""
    orig = unet.forward

    def fwd(sample, timestep, encoder_hidden_states, *a, added_cond_kwargs=None, return_dict=True, **k):
        n = sample.shape[0] // 2
        skip = off is not None and off(timestep)
        if not gc.reuse and not skip:
            out = orig(sample, timestep, encoder_hidden_states, *a, added_cond_kwargs=added_cond_kwargs, return_dict=False, **k)
            gc.delta = out[0][n:] - out[0][:n]
        else:

            def half(t):
                return t[n:] if torch.is_tensor(t) and t.ndim and t.shape[0] == 2 * n else t

            ac = {kk: half(v) for kk, v in (added_cond_kwargs or {}).items()} if added_cond_kwargs is not None else None
            c = orig(half(sample), half(timestep), half(encoder_hidden_states), *a, added_cond_kwargs=ac, return_dict=False, **k)[0]
            if skip:
                gc.hits += 1
            out = (torch.cat([c if skip else c - gc.delta, c]),)
        if return_dict:
            from diffusers.models.unets.unet_2d_condition import UNet2DConditionOutput

            return UNet2DConditionOutput(sample=out[0])
        return out

    # offload hooks also live in the instance's forward
    had = unet.__dict__.get("forward")
    unet.forward = fwd

    def detach():
        if had is None:
            unet.__dict__.pop("forward", None)
        else:
            unet.forward = had
        gc.delta = None

    return detach


def attach_unet(unet, cache: StepCache):
    """deepcache style for sdxl: the first down block is the probe, on a hit every deeper block returns what it gave on
    the last full step and only the last up block runs, on fresh skip connections. returns a detach function"""
    down0 = unet.down_blocks[0]
    deep = [*unet.down_blocks[1:], unet.mid_block, *unet.up_blocks[:-1]]
    state = {"hit": False}
    saved: dict[int, object] = {}
    orig = {}
    instance_forwards = {}

    def probe_fwd(*a, **k):
        out = orig[id(down0)](*a, **k)
        state["hit"] = not cache.bypass and cache.check(out[0])
        return out

    def wrap(m):
        f = orig[id(m)]

        def fwd(*a, **k):
            if cache.bypass:
                return f(*a, **k)
            if state["hit"] and id(m) in saved:
                return saved[id(m)]
            out = f(*a, **k)
            saved[id(m)] = out
            return out

        return fwd

    for m in [down0, *deep]:
        orig[id(m)] = m.forward
        if "forward" in m.__dict__:
            instance_forwards[id(m)] = m.__dict__["forward"]
    down0.forward = probe_fwd
    for m in deep:
        m.forward = wrap(m)

    def detach():
        for m in [down0, *deep]:
            if id(m) in instance_forwards:
                m.forward = instance_forwards[id(m)]
            else:
                m.__dict__.pop("forward", None)
        saved.clear()

    return detach
