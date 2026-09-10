"""How long the next stage should take, and whether this site is taking it.

The dossier, the one call, and the arithmetic that is set against the answer.
`app/core/forecast_model.py` holds the questionnaire and says why a model
answers this rather than a lookup table; this module assembles what it is asked
about and decides what to do with what comes back.

**No photographs are sent.** Everything in the brief was read at ingest and is
read back out of `image_scenes` -- the scope, the stage, the indicators, the
timeline. One text-only `generateContent` per site, over a brief of roughly two
thousand characters. That is the same economy `app/core/judgement.py` describes
for layer three, and it is why a forecast can be recomputed whenever the
weighting changes without re-reading a single image.

**The forecast is not the only answer on the response.** `observed_pace` below
computes, from the site's own timeline and without asking anybody, how long it
actually spent in each stage it was seen to leave. Where that overlaps the
model's estimate the two are reported side by side and their disagreement is
`pace_disagreement`. This is deliberately the same instrument
`app/core/verdict_model.py` describes for the cosine bands: the arithmetic does
not overrule the model, but a model that systematically disagrees with a site's
own measured history is a finding about the model, and it cannot become one
unless both numbers are on the record.

**A forecast is cached against the reading that produced it.** The inputs are a
scope, a slot and a last-visit date, none of which change until a new photograph
arrives, so re-asking on every request would pay repeatedly for an answer that
cannot have moved. `forecast_key` is that identity.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.core.forecast_model import FIELDS, FORECAST_BASIS, PROMPT, coerce
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient

logger = logging.getLogger(__name__)

__all__ = [
    "Forecast",
    "GeminiForecastClient",
    "SiteBrief",
    "build_brief",
    "forecast_enabled",
    "forecast_key",
    "observed_pace",
    "unavailable",
]


def forecast_enabled(settings=None) -> bool:
    """Whether the forecast layer is switched on. Off is a supported state."""
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    return bool(getattr(settings, "forecast_enabled", False))


# --- the brief ------------------------------------------------------------------


@dataclass
class SiteBrief:
    """Everything the forecast is allowed to see, as one block of text.

    Rendered rather than passed as JSON for the reason `judgement.Brief` is: the
    model reads a labelled block more reliably than it reads a nested object,
    and the block is what gets logged, so what was asked is recoverable
    verbatim from the record.
    """

    site_id: str = ""
    scope: Optional[Any] = None
    slot: Optional[Any] = None
    last_visit: Optional[str] = None
    first_visit: Optional[str] = None
    visits: int = 0
    days_in_slot: Optional[int] = None
    slot_days_observed: Dict[str, int] = field(default_factory=dict)
    indicators: Optional[Any] = None
    points: List[Dict[str, Any]] = field(default_factory=list)
    images_counted: int = 0
    images_read: int = 0

    @property
    def assessable(self) -> bool:
        """Whether asking is worth the call at all.

        A site with no stage has nothing to estimate from. Refused here, locally
        and for nothing, rather than spending a call whose only possible answer
        is `not_assessable`.

        An unread SIZE is deliberately not a refusal. It weakens the estimate and
        the brief says so loudly, but "how long will this take" is still a fair
        question about a site whose stage is known -- and the model can answer it
        with a wide range and a `size_unknown` limiting factor, which is more
        useful than silence.
        """
        return self.slot is not None and bool(getattr(self.slot, "slot", None))

    def render(self) -> str:
        scope = self.scope
        slot = self.slot
        lines: List[str] = [f"SITE {self.site_id}", ""]

        lines.append("HOW BIG THE PROJECT IS (already determined -- do not revisit)")
        if scope is not None:
            lines.append(f"  footprint band      {scope.footprint_band}")
            lines.append(f"  storeys planned     {scope.storeys_planned or 'not read'}")
            if scope.gross_area_sqft:
                lines.append(
                    f"  gross built area    about {scope.gross_area_sqft:g} sqft "
                    f"(footprint x storeys)"
                )
                lines.append(f"  size                {scope.size}")
            else:
                lines.append("  gross built area    could not be worked out")
                lines.append(
                    "  size                INDETERMINATE -- the footprint could not be "
                    "read. Do not assume a small project."
                )
            lines.append(
                f"  agreement           footprint {scope.footprint_agreement:.2f}, "
                f"structural system {scope.system_agreement:.2f}"
            )
            lines.append(f"  structural system   {scope.structural_system}")
        else:
            lines.append("  not read")
        lines.append("")

        lines.append("CURRENT STAGE (already determined -- do not revisit)")
        if slot is not None and getattr(slot, "slot", None):
            lines.append(
                f"  stage               {slot.slot} "
                f"({(slot.index or 0) + 1} of {slot.count})"
            )
            lines.append(f"  the work at it      {slot.works}")
            lines.append("  the four stages     substructure -> structure -> envelope "
                         "-> finishing")
            lines.append(f"  agreement           {slot.confidence:.2f}")
            lines.append(
                f"  next stage          {slot.next or 'none -- this is the last'}"
            )
            remaining = list(getattr(slot, "remaining", ()) or ())
            still = ", ".join(remaining) if remaining else "nothing after this stage"
            lines.append(f"  STILL TO DO         {still}")
        else:
            lines.append("  no stage could be read")
        lines.append("")

        lines.append("HISTORY")
        lines.append(f"  visits              {self.visits}")
        lines.append(f"  first visit         {self.first_visit or 'unknown'}")
        lines.append(f"  last visit          {self.last_visit or 'unknown'}")
        lines.append(
            f"  days at this stage  "
            f"{self.days_in_slot if self.days_in_slot is not None else 'unknown'}"
            f"   (measured to the last visit, not to today)"
        )
        if self.slot_days_observed:
            spans = ", ".join(
                f"{name} {days}d" for name, days in self.slot_days_observed.items()
            )
            lines.append(f"  stages it completed {spans}")
            lines.append(
                "                      These are LOWER BOUNDS. Each is measured "
                "between the first photograph showing one stage and the first "
                "showing the next, so the real duration is longer by however long "
                "the work ran unphotographed at each end. This site's own pace is "
                "the best evidence you have for its next stage -- weigh it above "
                "any general expectation."
            )
        lines.append(f"  photographs         {self.images_counted} counted "
                     f"of {self.images_read} read")
        lines.append("")

        if self.points:
            lines.append("STAGE BY VISIT DAY (oldest first)")
            for point in self.points[-14:]:
                lines.append(
                    f"  {point.get('day')}   {point.get('slot') or '-':<14}"
                    f"reached {point.get('reached') or '-'}"
                )
            if len(self.points) > 14:
                lines.append(f"  ... {len(self.points) - 14} earlier day(s) not shown")
            lines.append("")

        indicators = self.indicators
        if indicators is not None:
            lines.append("WHAT THE PHOTOGRAPHS SHOWED")
            lines.append(f"  formwork up in      {indicators.formwork_images} image(s)")
            lines.append(f"  scaffolding in      {indicators.scaffolding_images} image(s)")
            lines.append(f"  storeys visible     {indicators.storeys_max or 'not countable'}")
            for name, tally in (
                ("work activity", indicators.work_activity),
                ("equipment", indicators.equipment),
                ("materials", indicators.materials),
            ):
                if tally:
                    body = ", ".join(f"{key} x{value}" for key, value in list(tally.items())[:8])
                    lines.append(f"  {name:<19} {body}")
            lines.append("")

        lines.append(
            "The completion estimate covers EVERY stage listed under STILL TO DO, not "
            "just the next one, and it scales with the size above. All days are counted "
            "forward from the last visit."
        )
        return "\n".join(lines)


def build_brief(cluster: Any) -> SiteBrief:
    """One `SiteCluster` as a brief. Reads only what the cluster already holds."""
    points = [p.to_dict() for p in (getattr(cluster, "slot_points", None) or [])]
    return SiteBrief(
        site_id=getattr(cluster, "site_id", ""),
        scope=getattr(cluster, "scope", None),
        slot=getattr(cluster, "slot_reading", None),
        last_visit=getattr(cluster, "last_visit", None),
        first_visit=getattr(cluster, "first_visit", None),
        visits=int(getattr(cluster, "visits", 0) or 0),
        days_in_slot=getattr(cluster, "days_in_slot", None),
        slot_days_observed=dict(getattr(cluster, "slot_days_observed", {}) or {}),
        indicators=getattr(getattr(cluster, "reading", None), "indicators", None),
        points=points,
        images_counted=getattr(getattr(cluster, "reading", None), "images_counted", 0),
        images_read=getattr(getattr(cluster, "reading", None), "images_read", 0),
    )


def forecast_key(brief: SiteBrief) -> str:
    """The identity of a forecast: change any of these and it must be re-asked.

    Not a hash of the whole brief. The indicator tallies and the photograph
    counts move whenever another image of the same day is ingested, and re-asking
    because a fourth picture of an unchanged slab arrived would pay for an answer
    that cannot differ. Size, stage and the last visit are what a duration
    actually turns on.
    """
    scope = brief.scope
    slot = brief.slot
    parts = [
        brief.site_id,
        getattr(scope, "size", "") or "",
        str(getattr(scope, "gross_area_sqft", "") or ""),
        getattr(scope, "structural_system", "") or "",
        getattr(slot, "slot", "") or "",
        brief.last_visit or "",
        str(brief.days_in_slot if brief.days_in_slot is not None else ""),
    ]
    return "|".join(parts)


# --- the answer ------------------------------------------------------------------


@dataclass
class Forecast:
    """One site's forecast, and everything needed to argue with it."""

    site_id: str = ""
    available: bool = False
    reason_unavailable: str = ""

    progress_status: Optional[str] = None
    forecast_confidence: Optional[str] = None
    limiting_factor: Optional[str] = None
    days_to_completion_low: Optional[int] = None
    days_to_completion_high: Optional[int] = None
    days_to_next_stage_low: Optional[int] = None
    days_to_next_stage_high: Optional[int] = None
    expected_days_this_stage: Optional[int] = None
    expected_days_remaining_work: Optional[int] = None
    evidence_used: List[str] = field(default_factory=list)
    next_stage_works: Optional[str] = None
    completion_note: Optional[str] = None
    reason: str = ""
    # Echoed from the reading the estimate was made against, so a duration is
    # never read without the two facts it was derived from sitting beside it.
    size: Optional[str] = None
    stage: Optional[str] = None
    stages_remaining: List[str] = field(default_factory=list)

    # The counterweight. See `observed_pace`.
    observed_days_this_stage: Optional[int] = None
    pace_disagreement: Optional[str] = None

    basis: str = FORECAST_BASIS
    model: str = ""
    temperature: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    elapsed_ms: float = 0.0
    key: str = ""

    @property
    def flagged(self) -> bool:
        """Whether this site is grounds for someone to look at it.

        `slow` and `stalled` only. `not_assessable` is not a finding about the
        site -- it is a finding about the evidence, and putting it on a worklist
        of delayed sites would fill that list with sites nobody has photographed
        properly.
        """
        return self.progress_status in ("slow", "stalled")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "site_id": self.site_id,
            "available": self.available,
            "reason_unavailable": self.reason_unavailable,
            "size": self.size,
            "stage": self.stage,
            "stages_remaining": list(self.stages_remaining),
            "progress_status": self.progress_status,
            "forecast_confidence": self.forecast_confidence,
            "limiting_factor": self.limiting_factor,
            "days_to_completion": _range(
                self.days_to_completion_low, self.days_to_completion_high
            ),
            "days_to_next_stage": _range(
                self.days_to_next_stage_low, self.days_to_next_stage_high
            ),
            "expected_days_this_stage": self.expected_days_this_stage,
            "expected_days_remaining_work": self.expected_days_remaining_work,
            "observed_days_this_stage": self.observed_days_this_stage,
            "pace_disagreement": self.pace_disagreement,
            "evidence_used": list(self.evidence_used),
            "next_stage_works": self.next_stage_works,
            "completion_note": self.completion_note,
            "reason": self.reason,
            "flagged": self.flagged,
            "basis": self.basis,
            "model": self.model,
            "temperature": self.temperature,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


def _range(low: Optional[int], high: Optional[int]) -> Optional[Dict[str, int]]:
    """A duration as `{low, high}`, or null. Never a bare number.

    The shape is the point. A caller that wants to print "about 3 weeks" has to
    reach into a range to do it, and one that renders the object gets the width
    of the estimate for free.
    """
    if low is None or high is None:
        return None
    return {"low": int(low), "high": int(high)}


def unavailable(site_id: str, reason: str) -> Forecast:
    """A forecast that was not produced, and why. A first-class outcome."""
    return Forecast(site_id=site_id, available=False, reason_unavailable=reason)


# --- the arithmetic set against it -----------------------------------------------


def observed_pace(brief: SiteBrief, expected: Optional[int]) -> Optional[str]:
    """Whether the model's yardstick matches what this site has actually done.

    Compares `expected_days_this_stage` against the days this site really spent
    in the stages it was seen to complete. Returns None when there is nothing to
    compare -- which is the common case, because a site has to be photographed
    both entering and leaving a stage before it has a measured duration at all.

    A disagreement is not an error in either number. The measured spans are
    lower bounds taken between first sightings, and a site that genuinely built
    faster than typical is the thing this service would want to notice. It is
    reported so the two can be counted against each other across the corpus.
    """
    if expected is None or expected <= 0:
        return None
    spans = [days for days in brief.slot_days_observed.values() if days > 0]
    if not spans:
        return None
    typical = sum(spans) / len(spans)
    if typical <= 0:
        return None
    ratio = typical / float(expected)
    if ratio >= 2.0:
        return (
            f"This site's completed stages took about {typical:.0f} days each, "
            f"more than twice the {expected} the forecast calls typical."
        )
    if ratio <= 0.5:
        return (
            f"This site's completed stages took about {typical:.0f} days each, "
            f"less than half the {expected} the forecast calls typical."
        )
    return None


# --- the client --------------------------------------------------------------------


class GeminiForecastClient(GeminiHTTPClient):
    """One `generateContent` per site, over text only.

    A sibling of `GeminiJudgeClient` and `GeminiVisionClient` rather than a
    method on either, for the reason the judge client gives: a different
    question, a different schema, different inputs, and the only shared part --
    retries and sanitised errors -- is already shared in `GeminiHTTPClient`.
    """

    def __init__(self, settings=None):
        if settings is None:
            from app.config import get_settings

            settings = get_settings()
        super().__init__(
            getattr(settings, "forecast_model", None)
            or getattr(settings, "judge_model", None)
            or settings.gemini_vision_model
        )
        self.prompt = PROMPT
        # Built fresh rather than shared: `_drop_array_bounds` edits it in place.
        from app.core.image_fields import schema_for

        self.schema = schema_for(FIELDS)
        self.temperature = float(getattr(settings, "forecast_temperature", 0.0))
        self.max_output_tokens = int(getattr(settings, "forecast_max_output_tokens", 700))

    async def forecast(self, brief: SiteBrief) -> Forecast:
        """Ask once. Retry only the two failures a retry can fix.

        Narrower than the judge's temperature ladder on purpose. The judge climbs
        it because a free-text field under greedy decoding can loop; this ask has
        one long text field and a measured corpus of none, so the ladder is not
        yet earned. A 400 from the schema is retried once without array bounds,
        exactly as the judge does, because that failure is known and mechanical.
        """
        started = time.perf_counter()
        if not brief.assessable:
            return unavailable(
                brief.site_id,
                "No stage could be read for this site, so there is nothing to "
                "estimate a duration from.",
            )
        try:
            body = await self._call(brief)
        except GeminiAPIError as exc:
            if exc.status_code == 400 and self._drop_array_bounds():
                body = await self._call(brief)
            else:
                raise
        return self._parse(body, brief, started)

    def _drop_array_bounds(self) -> bool:
        """Strip `maxItems` and say whether anything changed. See the judge."""
        properties = self.schema.get("properties", {})
        dropped = [
            name for name, node in properties.items() if node.pop("maxItems", None) is not None
        ]
        if dropped:
            logger.warning(
                "The forecast model '%s' rejected the schema; retrying without maxItems "
                "on %d array(s)", self.model, len(dropped),
            )
        return bool(dropped)

    async def _call(self, brief: SiteBrief) -> Dict[str, Any]:
        # Evidence first, instruction second -- where an instruction following a
        # body of evidence belongs. Same order as the judge.
        return await self.post("generateContent", {
            "contents": [{"parts": [{"text": brief.render()}, {"text": self.prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": self.schema,
                "temperature": self.temperature,
                "maxOutputTokens": self.max_output_tokens,
            },
        })

    def _parse(self, body: Dict[str, Any], brief: SiteBrief, started: float) -> Forecast:
        usage = body.get("usageMetadata") or {}
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"The forecast model '{self.model}' returned nothing ({reason})", usage=usage
            )
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"The forecast model '{self.model}' returned no text part "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            )
        try:
            answer = json.loads(text)
        except json.JSONDecodeError:
            from app.core.image_fields import salvage_json

            answer = salvage_json(text)
            if answer is None:
                raise GeminiAPIError(
                    f"The forecast model '{self.model}' returned text that is not JSON",
                    usage=usage,
                )

        answer = coerce(answer)
        forecast = Forecast(
            site_id=brief.site_id,
            available=True,
            size=getattr(brief.scope, "size", None),
            stage=getattr(brief.slot, "slot", None),
            stages_remaining=list(getattr(brief.slot, "remaining", ()) or ()),
            progress_status=answer.get("progress_status"),
            forecast_confidence=answer.get("forecast_confidence"),
            limiting_factor=answer.get("limiting_factor"),
            days_to_completion_low=answer.get("days_to_completion_low"),
            days_to_completion_high=answer.get("days_to_completion_high"),
            days_to_next_stage_low=answer.get("days_to_next_stage_low"),
            days_to_next_stage_high=answer.get("days_to_next_stage_high"),
            expected_days_this_stage=answer.get("expected_days_this_stage"),
            expected_days_remaining_work=answer.get("expected_days_remaining_work"),
            evidence_used=list(answer.get("evidence_used") or []),
            next_stage_works=answer.get("next_stage_works"),
            completion_note=answer.get("completion_note"),
            reason=answer.get("reason") or "",
            observed_days_this_stage=brief.days_in_slot,
            model=self.model,
            temperature=self.temperature,
            input_tokens=int(usage.get("promptTokenCount") or 0),
            output_tokens=int(usage.get("candidatesTokenCount") or 0),
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            key=forecast_key(brief),
        )
        forecast.pace_disagreement = observed_pace(brief, forecast.expected_days_this_stage)
        return forecast
