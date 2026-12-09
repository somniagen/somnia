from __future__ import annotations

import gc

import torch

from ..config import settings
from . import device


def flush(release: bool = False) -> None:
    # a full collection costs ~90 ms, on unified memory there is no vram to hand back between phases
    if release or not device.unified():
        gc.collect()
    device.empty_cache(release)
    if device.is_cuda():
        try:
            torch._C._host_emptyCache()
        except Exception:
            pass


def vram_total() -> int:
    return device.total_memory()


def tight() -> bool:
    if device.unified():
        return False
    return vram_total() < 20 * 2**30


def offload_mode() -> str:
    """"model" swaps whole components onto the gpu while they run, "sequential" streams layer by layer, "" keeps them resident.
    on apple silicon idle components leave the metal working set so macos can compress them, unless there is ram to spare:
    every swap is a full copy through the same memory (~1.8s per sdxl image)."""
    s = settings()
    if device.is_mps():
        ram = device.system_memory()
        if getattr(s, "sequentialOffload", False) or 0 < ram < 16 * 2**30:
            return "sequential"
        return "model" if s.lowVram or ram < 24 * 2**30 else ""
    if device.is_cuda() and s.lowVram:
        return "model"
    return ""


def to_gpu(*modules: torch.nn.Module, dev: torch.device | None = None) -> None:
    """moves modules onto the gpu with async copies, ~3x faster on mps where each blocking copy waits for the queue.
    the source tensors are held until the copies finished, they may be freed (or unmapped) right after."""
    dev = dev or device.get()
    if dev.type == "cpu":
        for m in modules:
            m.to(dev)
        return
    hold = []
    for m in modules:
        for t in [*m.parameters(), *m.buffers()]:
            if t.device.type != dev.type:
                hold.append(t.data)
                t.data = t.data.to(dev, non_blocking=True)
    device.synchronize()
    hold.clear()


class Parked:
    """keeps a module's weights in (pinned) cpu memory and swaps them onto the gpu on demand.
    weights must not be modified in place while they are on the gpu."""

    def __init__(self, module: torch.nn.Module, pin: bool = True):
        self.m = module
        self.dev = device.get()
        self.pin = pin and device.is_cuda()
        self.cpu: dict[int, tuple[torch.Tensor, torch.Tensor]] = {}
        self.on_gpu = any(p.device.type == self.dev.type for p in module.parameters())

    def _tensors(self):
        yield from self.m.parameters()
        yield from self.m.buffers()

    def gpu(self) -> None:
        if self.on_gpu or not device.gpu():
            return
        # sources stay referenced until the synchronize, so the copies can be async on mps too
        hold = []
        for t in self._tensors():
            if t.device.type != self.dev.type:
                hold.append(t.data)
                t.data = t.data.to(self.dev, non_blocking=self.pin or device.is_mps())
        device.synchronize()
        hold.clear()
        if device.unified():
            # a cpu copy kept next to the gpu one would hold the weights twice in the same ram
            self.cpu = {}
        self.on_gpu = True

    def park(self) -> None:
        keep: dict[int, tuple[torch.Tensor, torch.Tensor]] = {}
        for t in self._tensors():
            hit = self.cpu.get(id(t))
            if hit is not None and hit[1].shape == t.shape and hit[1].dtype == t.dtype:
                c = hit[1]
            elif t.device.type == "cpu" and (not self.pin or t.data.is_pinned()):
                c = t.data
            else:
                c = t.data.to("cpu")
                if self.pin:
                    try:
                        c = c.pin_memory()
                    except Exception:
                        self.pin = False
            keep[id(t)] = (t, c)
            t.data = c
        self.cpu = keep
        self.on_gpu = False
        device.empty_cache()


class Streamed:
    """keeps each block of a module list parked and moves it onto the gpu only for its own forward."""

    def __init__(self, blocks):
        self.parks = [Parked(b, pin=False) for b in blocks]
        self.handles = []
        for b, p in zip(blocks, self.parks):
            p.park()
            self.handles.append(b.register_forward_pre_hook(lambda *_, p=p: p.gpu()))
            self.handles.append(b.register_forward_hook(lambda *_, p=p: p.park()))

    def remove(self) -> None:
        for h in self.handles:
            h.remove()
        self.handles = []
        for p in self.parks:
            p.gpu()
