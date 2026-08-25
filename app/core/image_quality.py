"""A free local look at the picture, taken before the paid call is made on it.

The questionnaire already reports `image_quality`, `exposure` and
`image_usable` -- but those come back *from* the generateContent call, which is
93% of what an image costs. They describe the spend; they do not prevent it. A
photograph of a pocket is billed at the same $0.0028 as a photograph of a shop,
and then answers "very_blurry, image_usable false" for the money.

This module is the part that runs first and costs nothing: decode the bytes,
scale them down, and read two numbers off them -- how much high-frequency detail
survives (blur) and how the tones are distributed (exposure). Both are
arithmetic on a 512-pixel grey copy, and the whole check is under a millisecond
of local CPU against $0.0026 of vision.

Two rules it deliberately follows:

  * **It only ever refuses.** A pass says "nothing here says don't spend the
    money", never "this image is good". Judging the picture is still the model's
    job.
  * **Bytes it cannot decode are passed, not refused.** Pillow reads fewer
    formats than Gemini does; a HEIC or an unusual progressive JPEG that fails
    here would be a *good* image thrown away to save $0.0026. An abstention
    ("undecodable") is the honest verdict and the cheap mistake.

Thresholds are in `Settings` (QUALITY_GATE_*) and were fitted against 187 images
this pipeline had already paid to have judged -- see docs/quality_gate.md for
the fit and what it rejects.
"""
from __future__ import annotations

import io
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

__all__ = ["QualityCheck", "inspect_image"]

# Every image is scaled to this long edge before the numbers are taken. Both
# measurements have to be comparable between a 480x640 selfie and a 3000x4000
# one, and Laplacian variance is not: the same scene shot at four times the
# resolution spreads its edges over sixteen times the pixels and scores lower
# for it. Fixing the working size is what makes one threshold apply to the whole
# corpus. It also caps the cost of the check -- the arithmetic is on at most
# 512x512 floats however large the file was.
WORK_EDGE = 512

# What counts as crushed black and blown white. Not 0 and 255: JPEG ringing puts
# a few levels of noise either side of a genuinely clipped pixel, so the exact
# ends of the histogram are almost never occupied even in an image that is
# visibly a black frame.
DARK_LEVEL = 16
BRIGHT_LEVEL = 240

# Below this the Laplacian window (3x3) has nothing to work on.
MIN_MEASURABLE_EDGE = 3


@dataclass(frozen=True)
class QualityCheck:
    """What the local look saw, and whether it is a reason not to spend.

    `status` is one of:

      pass          nothing here says don't pay for this image
      reject        one measurement is past its threshold; skip the vision call
      undecodable   Pillow could not read the bytes -- the gate abstains
      off           QUALITY_GATE_ENABLED is false

    Only `reject` withholds the call. `usable` says so in one place so no caller
    has to remember which of the other three are permissive.
    """

    status: str
    reason: Optional[str] = None
    blur: Optional[float] = None
    brightness: Optional[float] = None
    dark_fraction: Optional[float] = None
    bright_fraction: Optional[float] = None
    width: int = 0
    height: int = 0
    elapsed_ms: float = 0.0

    @property
    def usable(self) -> bool:
        """False only for `reject`. An abstention is not a refusal."""
        return self.status != "reject"

    def to_metadata(self) -> Dict[str, Any]:
        """The gate's findings, for the image vector's metadata.

        Recorded on every ingest, passes included: the rejections are only
        auditable -- and the thresholds only re-fittable -- if the numbers behind
        the ones that passed were kept too.
        """
        data: Dict[str, Any] = {"quality_status": self.status}
        if self.reason:
            data["quality_reason"] = self.reason
        if self.blur is not None:
            data["quality_blur"] = round(self.blur, 3)
        if self.brightness is not None:
            data["quality_brightness"] = round(self.brightness, 2)
        if self.dark_fraction is not None:
            data["quality_dark_fraction"] = round(self.dark_fraction, 4)
        if self.bright_fraction is not None:
            data["quality_bright_fraction"] = round(self.bright_fraction, 4)
        if self.width and self.height:
            data["quality_pixels"] = f"{self.width}x{self.height}"
        return data


def inspect_image(image_bytes: bytes, settings=None) -> QualityCheck:
    """Look at the bytes locally. Never raises, never calls anything.

    Every failure mode returns an abstention rather than propagating: this
    function sits in front of the money, and a gate that can itself fail an
    ingest is worse than no gate.
    """
    settings = settings or _settings()
    if not settings.quality_gate_enabled:
        return QualityCheck(status="off")

    started = time.perf_counter()
    try:
        measured = _measure(image_bytes)
    except Exception as exc:
        # Includes the empty/truncated/not-an-image cases, and any format
        # Pillow was not built with. The vision call goes ahead.
        return QualityCheck(
            status="undecodable",
            reason=f"{type(exc).__name__}: {exc}"[:200],
            elapsed_ms=_ms(started),
        )

    reason = _refusal(measured, settings)
    return QualityCheck(
        status="reject" if reason else "pass",
        reason=reason,
        blur=measured["blur"],
        brightness=measured["brightness"],
        dark_fraction=measured["dark_fraction"],
        bright_fraction=measured["bright_fraction"],
        width=measured["width"],
        height=measured["height"],
        elapsed_ms=_ms(started),
    )


def _refusal(m: Dict[str, Any], settings) -> Optional[str]:
    """The one sentence saying why not to spend, or None to go ahead.

    Ordered cheapest-to-argue-with first, and it stops at the first hit: the
    reason is written into the record and read by a person, so "68x68, smaller
    than the 96x96 floor" is more use than a list of everything also wrong with
    a thumbnail.
    """
    if min(m["width"], m["height"]) < settings.quality_gate_min_edge:
        return (
            f"{m['width']}x{m['height']}, shorter edge under the "
            f"{settings.quality_gate_min_edge}px floor"
        )
    blur = m["blur"]
    if blur is not None and blur < settings.quality_gate_min_blur:
        return (
            f"blur score {blur:.1f}, under the {settings.quality_gate_min_blur:g} floor "
            f"(no edge detail to read)"
        )
    if m["dark_fraction"] > settings.quality_gate_max_dark_fraction:
        return (
            f"{m['dark_fraction'] * 100:.0f}% of pixels at or below level {DARK_LEVEL}, "
            f"over the {settings.quality_gate_max_dark_fraction * 100:.0f}% limit"
        )
    if m["brightness"] < settings.quality_gate_min_brightness:
        return (
            f"mean brightness {m['brightness']:.0f}, under the "
            f"{settings.quality_gate_min_brightness:g} floor"
        )
    if m["bright_fraction"] > settings.quality_gate_max_bright_fraction:
        return (
            f"{m['bright_fraction'] * 100:.0f}% of pixels at or above level {BRIGHT_LEVEL}, "
            f"over the {settings.quality_gate_max_bright_fraction * 100:.0f}% limit"
        )
    return None


def _measure(image_bytes: bytes) -> Dict[str, Any]:
    """Decode small, then read blur and exposure off the grey copy.

    Raises on anything it cannot decode; the caller turns that into an
    abstention.
    """
    from PIL import Image
    import numpy as np

    if not image_bytes:
        raise ValueError("no bytes")

    with Image.open(io.BytesIO(image_bytes)) as image:
        width, height = image.size
        # JPEG can be decoded at 1/2, 1/4 or 1/8 scale straight out of the DCT
        # coefficients, which is most of the check's cost avoided rather than
        # spent and then thrown away by a resize. It is a no-op on other
        # formats. `draft` only ever undershoots the requested size in whole
        # powers of two, so the resize below still runs.
        try:
            image.draft("L", (WORK_EDGE, WORK_EDGE))
        except Exception:
            pass
        grey = image.convert("L")

    long_edge = max(grey.size)
    if long_edge > WORK_EDGE:
        scale = WORK_EDGE / float(long_edge)
        grey = grey.resize(
            (max(1, round(grey.size[0] * scale)), max(1, round(grey.size[1] * scale))),
            # Bilinear, not Lanczos: a sharpening kernel would put edge energy
            # back into a blurred image and flatter exactly the pictures this
            # exists to catch.
            Image.BILINEAR,
        )

    pixels = np.asarray(grey, dtype=np.float32)
    blur: Optional[float] = None
    if min(pixels.shape) >= MIN_MEASURABLE_EDGE:
        # Variance of the 4-neighbour Laplacian -- the standard blur estimator.
        # A sharp photograph has edges, edges are where the second derivative is
        # large, and a blurred one has a Laplacian that is nearly flat. Written
        # as slices because a 512x512 convolution through PIL's filter machinery
        # costs more than the whole rest of the check.
        centre = pixels[1:-1, 1:-1]
        laplacian = (
            4.0 * centre
            - pixels[:-2, 1:-1]
            - pixels[2:, 1:-1]
            - pixels[1:-1, :-2]
            - pixels[1:-1, 2:]
        )
        blur = float(laplacian.var())

    return {
        "blur": blur,
        "brightness": float(pixels.mean()),
        "dark_fraction": float((pixels <= DARK_LEVEL).mean()),
        "bright_fraction": float((pixels >= BRIGHT_LEVEL).mean()),
        # The dimensions of the file as submitted, not of the working copy: the
        # size floor is a statement about the original.
        "width": width,
        "height": height,
    }


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 3)


def _settings():
    from app.config import get_settings

    return get_settings()
