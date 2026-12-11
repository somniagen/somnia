from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from PIL import Image


class Cancelled(Exception):
    pass


_probe = threading.local()


def set_probe(fn: Callable[[], bool] | None) -> None:
    # the running job's cancel test for this thread, so model loops can stop mid step
    _probe.fn = fn


def poll() -> None:
    """raises Cancelled once the job running on this thread is cancelled. cheap, called between model blocks"""
    fn = getattr(_probe, "fn", None)
    if fn is not None and fn():
        raise Cancelled()


@dataclass
class SampleRequest:
    model: str
    prompt: str
    negative: str
    width: int
    height: int
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    seed: int
    batch_size: int = 1
    clip_skip: int = 1
    loras: list[tuple[str, float]] = field(default_factory=list)
    vae: str | None = None
    text_encoder: str | None = None
    pag_scale: float = 0.0
    cfg_rescale: float = 0.0
    # reuse deep model work between similar steps: 0 off, 1 light, 2 fast
    step_cache: int = 0
    # run only the cond half on some steps, reusing the last guidance direction: 0 off, 1 light, 2 fast
    cfg_cache: int = 0
    # guidance only where it matters: illustrious runs cfg for sigma in (0.28, 5.42] and cond alone elsewhere,
    # anima reuses the last guidance direction below sigma 0.5
    guidance_interval: bool = False
    # normalized attention guidance with the negative prompt inside cross attention (anima), 0 off
    nag_scale: float = 0.0
    # freeu v2 backbone / skip reweighting (illustrious)
    freeu: bool = False
    # adaptive projected guidance: drops the oversaturating part of cfg
    apg: bool = False
    # detail daemon amount (0 off): the model is told a slightly lower sigma mid run, leaving more fine detail
    detail: float = 0.0
    # anima-2.9b: skip the 12 blocks it added to the base 28 on the layout steps (sigma > 0.75)
    layer_skip: bool = False
    # anima: decode with the 2x upscale wan decoder and downscale back (supersampled, less speckle)
    vae_2x: bool = False
    # img2img / inpaint: init images are already at width x height, mask is L mode (white = repaint)
    init_images: list[Image.Image] | None = None
    mask: Image.Image | None = None
    denoise: float = 1.0
    phase: str = "sample"
    # latent img2img: engine-space latents (cpu tensor, already at the target size); overrides init_images
    init_latents: Any = None
    # keep the final latents in engine.last_latents (cpu); decode=False skips vae decoding and returns []
    keep_latents: bool = False
    decode: bool = True
    # variation seed: base noise is slerped toward noise from this seed (only on the base pass)
    variation_seed: int | None = None
    variation_strength: float = 0.0
    # random source: "" somnia (comfy compatible), "gpu" / "cpu" draw like a1111 / forge (per image seeds,
    # ancestral noise from seed + ensd, gpu emulated so every device matches)
    rng: str = ""
    ensd: int = 0
    # img2img: length of the schedule the run takes its last steps from, 0 = steps / denoise
    schedule_steps: int = 0


@dataclass
class RunContext:
    # progress(phase, step, total, preview, label=None, region=None) where preview is a PIL image or None
    progress: Callable[..., None]
    is_cancelled: Callable[[], bool]
    resolve: Callable[[str], Path]
    preview_every: int = 2
    wants_preview: Callable[[], bool] = lambda: True

    def check(self) -> None:
        if self.is_cancelled():
            raise Cancelled()

    def should_preview(self, step: int, total: int) -> bool:
        return bool(self.preview_every and step < total and step % max(1, self.preview_every) == 0 and self.wants_preview())


class Engine(ABC):
    family: str
    supports_latents: bool = False
    # pixels per latent cell and the pixel multiple sizes must snap to
    latent_scale: int = 8
    size_multiple: int = 8
    # engines naming the same latent space can hand latents to each other (anima and krea 2 share wan 2.1's)
    latent_space: str = ""
    last_latents: Any = None

    @abstractmethod
    def sample(self, req: SampleRequest, ctx: RunContext) -> list[Image.Image]:
        """txt2img when init_images is None, img2img when set, inpaint when mask is also set.
        must call ctx.progress per step (with a cheap preview every ctx.preview_every steps)
        and ctx.check() per step."""

    @abstractmethod
    def unload(self) -> None: ...

    def samplers(self) -> list[str]:
        return ["euler", "euler_a"]

    def schedulers(self) -> list[str]:
        return ["normal"]
