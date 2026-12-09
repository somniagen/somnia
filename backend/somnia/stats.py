from __future__ import annotations

import re
import subprocess
import sys

import psutil

_IOREG = re.compile(rb'"(Device Utilization %|In use system memory)"=(\d+)')


def _apple_gpu() -> tuple[float | None, int | None]:
    # the gpu driver publishes utilization and resident memory through iokit, readable without root
    try:
        out = subprocess.run(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], capture_output=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None, None
    kv = {k: int(v) for k, v in _IOREG.findall(out)}
    return kv.get(b"Device Utilization %"), kv.get(b"In use system memory")


def sample() -> dict:
    """gpu utilization (%), gpu memory and system ram in bytes. fields are None when the platform can't tell"""
    from .engine import device

    vm = psutil.virtual_memory()
    out: dict = {"gpu": None, "vram": None, "ram": {"used": vm.total - vm.available, "total": vm.total}}
    if device.is_cuda():
        import torch

        try:
            free, total = torch.cuda.mem_get_info()
            out["vram"] = {"used": total - free, "total": total, "unified": False}
        except Exception:
            pass
        try:
            out["gpu"] = float(torch.cuda.utilization())
        except Exception:
            pass
    elif device.is_mps() and sys.platform == "darwin":
        util, used = _apple_gpu()
        out["gpu"] = None if util is None else float(util)
        if used is not None:
            out["vram"] = {"used": used, "total": device.total_memory() or vm.total, "unified": True}
    return out
