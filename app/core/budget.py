"""What a run is allowed to spend, reserved before it is spent.

Two callers price the same work: `scripts/ingest_from_db.py` from a terminal,
and `POST /api/v1/main/db/ingest` from the reviewer's browser. They must agree,
because the number the screen shows before the button is pressed is the promise
the ceiling then keeps -- so the estimate and the guard live here, once, rather
than being written twice and drifting apart at the fourth decimal place.

The reservation is deliberately pessimistic. See `Budget` for why the worst
case rather than the expectation is what gets claimed.
"""
from typing import Optional

from app.core.costing import IMAGE_EMBED_TOKENS, Usage

__all__ = [
    "EST_VISION_INPUT_TOKENS",
    "EST_VISION_OUTPUT_TOKENS",
    "EST_SCENE_EMBED_TOKENS",
    "Budget",
    "expected_image_usage",
    "expected_image_cost",
]

# What one image could cost if everything went the expensive way, used to
# reserve budget before a call is dispatched. Measured, not guessed:
# `image_data/fields/fields.csv` puts promptTokenCount flat at 2,223 across 100
# images -- flat because the prompt is fixed and the image is resized onto a
# fixed grid.
EST_VISION_INPUT_TOKENS = 2223

# The measured mean output over those same 100 images. This is the expectation
# the estimate is built from; the cap is what the reservation uses.
EST_VISION_OUTPUT_TOKENS = 632

# A scene answer runs ~530 characters. 1,000 tokens is roughly eight times that
# and still a rounding error next to the vision line; the reservation is meant
# to be safe, not tight.
EST_SCENE_EMBED_TOKENS = 1000

# What that answer actually embeds to, for the expectation rather than the
# reservation.
EST_SCENE_EMBED_TOKENS_TYPICAL = 134


def expected_image_usage(with_scene: bool = True) -> Usage:
    """What one image is expected to cost, from 100 measured images.

    `with_scene` false is the vector-only path: no vision call at all, so the
    only line left is the image embedding. That is the difference between
    $0.002828 and $0.000181 an image, which is the whole reason the scene probe
    is a checkbox rather than a constant.
    """
    if not with_scene:
        return Usage(image_embed_tokens=IMAGE_EMBED_TOKENS)
    return Usage(
        vision_input_tokens=EST_VISION_INPUT_TOKENS,
        vision_output_tokens=EST_VISION_OUTPUT_TOKENS,
        image_embed_tokens=IMAGE_EMBED_TOKENS,
        scene_embed_tokens=EST_SCENE_EMBED_TOKENS_TYPICAL,
    )


def expected_image_cost(settings, with_scene: bool = True) -> float:
    """`expected_image_usage`, priced."""
    return expected_image_usage(with_scene).cost_usd(settings)


class Budget:
    """Running spend, reserved before every image rather than checked after.

    A call already in flight cannot be recalled, so what has to fit under the
    ceiling is not what has been spent -- it is what has been spent, plus what
    the images currently in flight could still cost, plus the worst the next
    one could do. All three, or a run at concurrency 5 admits five images on
    the strength of a total that none of them has contributed to yet, and
    overruns the ceiling by four images' worth.

    So `reserve()` takes the worst case at dispatch and `record()` gives it
    back at completion, replacing it with what was actually spent. Check and
    claim are one method, not two, because between them is exactly where the
    race lives -- and no method here awaits, so on one event loop each runs to
    completion before another coroutine can see a half-applied total.
    """

    def __init__(self, max_cost: float, settings, with_scene: bool = True, readings: int = 1):
        """`readings` is how many times one image is read by the model.

        One for an ingest, or for a check that only searches. **Two** for a check
        that also indexes what it checked: the query is embedded as a
        RETRIEVAL_QUERY and the stored copy as a RETRIEVAL_DOCUMENT, which are
        different vectors, so the image genuinely is read twice and Google bills
        both. A ceiling that assumed one would admit twice the images it can
        afford and overrun by the whole second half.

        It multiplies the expectation and the reservation together, so the
        estimate a screen shows and the ceiling the run enforces stay the same
        arithmetic -- which is this module's entire reason to exist.
        """
        self.max_cost = max_cost
        self.settings = settings
        self.with_scene = with_scene
        self.readings = max(1, int(readings))
        self.spent_usage = Usage(estimated=False)
        self.reserved = 0.0
        self.images = 0
        self.stopped = False

    @property
    def spent(self) -> float:
        return self.spent_usage.cost_usd(self.settings)

    @property
    def committed(self) -> float:
        """Spent plus still in flight -- what the run is already on the hook for."""
        return self.spent + self.reserved

    @property
    def worst_case_image(self) -> float:
        """One image at its most expensive, times `readings`.

        Two vision calls per reading, not one: a questionnaire that runs to the
        output cap comes back as truncated JSON and is retried once at a higher
        temperature, and Google bills the discarded first answer in full.
        """
        if not self.with_scene:
            per = Usage(image_embed_tokens=IMAGE_EMBED_TOKENS).cost_usd(self.settings)
            return per * self.readings
        rungs = 1 + len(
            [t for t in (self.settings.scene_retry_temperatures or "").split(",") if t.strip()]
        )
        worst = Usage(
            vision_input_tokens=EST_VISION_INPUT_TOKENS * rungs,
            vision_output_tokens=int(self.settings.scene_max_output_tokens) * rungs,
            image_embed_tokens=IMAGE_EMBED_TOKENS,
            scene_embed_tokens=EST_SCENE_EMBED_TOKENS,
        )
        return worst.cost_usd(self.settings) * self.readings

    @property
    def expected_image(self) -> float:
        """One image at what it usually costs, times `readings`."""
        return expected_image_cost(self.settings, self.with_scene) * self.readings

    def affordable(self, count: int) -> int:
        """How many of `count` images the ceiling admits at worst case."""
        if self.max_cost <= 0:
            return count
        per = self.worst_case_image
        if per <= 0:
            return count
        return min(count, int(self.max_cost // per))

    def can_afford_one_more(self) -> bool:
        if self.max_cost <= 0:
            return True
        return self.committed + self.worst_case_image <= self.max_cost

    def reserve(self) -> bool:
        """Claim one image's worst case. False when it will not fit.

        Check and claim in one call so two coroutines cannot both pass the
        check on the strength of the same unclaimed headroom.
        """
        if not self.can_afford_one_more():
            return False
        self.reserved += self.worst_case_image
        return True

    def release(self) -> None:
        """Give back one reservation without spending against it."""
        self.reserved = max(0.0, self.reserved - self.worst_case_image)

    def record(self, usage: Optional[Usage]) -> None:
        """Release a reservation and replace it with what was actually spent."""
        if usage is not None:
            self.spent_usage = self.spent_usage + usage
        self.release()
        self.images += 1
