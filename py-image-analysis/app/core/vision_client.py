"""Vision probe: what a picture actually contains, alongside its embedding.

`embedContent` cannot answer questions. A text part placed next to the image
is *embedded*, not obeyed -- the API has no instruction channel and bills both
parts as input. So everything the pipeline needs to know about a picture, as
opposed to how it compares to other pictures, has to come from a second call,
to `generateContent`.

The probe asks the whole questionnaire in one call, because the image is
re-billed on every call: it dominates the token count, so a second question
asked separately costs almost as much as the first.

**The questionnaire is `app/core/image_fields.py`** -- the field spec derived
from 979 free-form readings of a 1,000-image sample, and written up in
`docs/image_fields.md`. It replaced an eight-question construction-site probe
that had nothing to say about the 60% of this corpus which is shopfronts,
offices, roads and documents rather than building sites.

The eight names that probe answered are kept on `SceneAnalysis`, because the
match ranking, the scene CSV and the API responses are all written against
them. They are now **aliases into the new field set** rather than a separate
set of answers, so there is exactly one reading of an image, not two.
"""
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient
from app.core.image_fields import (
    LIST_SEPARATOR,
    MODEL_FIELDS,
    build_prompt,
    build_schema,
    coerce,
    salvage_json,
    validate,
)

logger = logging.getLogger(__name__)

__all__ = [
    "PROMPT",
    "RESPONSE_SCHEMA",
    "SceneAnalysis",
    "GeminiVisionClient",
    "build_prompt",
    "build_schema",
    "get_vision_client",
]



def __getattr__(name: str):
    # Re-exported from image_fields on first use: building them reads the stage
    # table, and importing this module must not open a database connection.
    if name in ("PROMPT", "RESPONSE_SCHEMA"):
        from app.core import image_fields

        return getattr(image_fields, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# The metadata document is capped per vector, and the legacy `summary` is a
# label, not prose. The questionnaire's own bounds live in app/core/image_fields.py.
SUMMARY_MAX_CHARS = 500


@dataclass(frozen=True)
class SceneAnalysis:
    """What the vision model reported about one image.

    The first eight attributes are the ones every consumer of this class was
    written against. `fields` carries the full questionnaire -- every name in
    `app/core/image_fields.MODEL_FIELDS` -- and the eight are derived from it by
    `from_answer`, so the two can never disagree about the same picture.
    """

    people_count: int
    scene: str
    construction_state: str
    summary: str
    equipment: List[str] = field(default_factory=list)
    materials: List[str] = field(default_factory=list)
    activity_level: str = "none"
    # A list, not the old Yes/Partially/No label: the questionnaire asks which
    # protective equipment is being worn, and "helmet, no vest" is a different
    # answer from "vest, no helmet" that one label cannot hold.
    ppe_observed: List[str] = field(default_factory=list)
    model: str = ""
    total_tokens: Optional[int] = None
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    thought_tokens: Optional[int] = None
    # The whole answer, keyed by field name. Empty for an analysis built by
    # hand (a test fixture, a record rebuilt from an older vector).
    fields: Dict[str, Any] = field(default_factory=dict)
    # Names the answer got wrong -- off-enum, wrong type, a null where the
    # schema forbids one. Recorded, never raised: fifty good fields are not
    # worth discarding over one bad one.
    schema_problems: List[str] = field(default_factory=list)
    # Which rung of the temperature ladder produced this row, so a row obtained
    # the unusual way is visible rather than implied.
    answer_temperature: float = 0.0
    # True when the answer was cut off and the complete fields were recovered
    # from the partial JSON. The row is real but short: the fields after the
    # cut are null because they were never written, not because they were
    # answered null, and nothing downstream should read them as an observation.
    truncated: bool = False

    @classmethod
    def from_answer(cls, answer: Dict[str, Any], model: str = "", usage: Optional[Dict[str, Any]] = None, temperature: float = 0.0, truncated: bool = False) -> "SceneAnalysis":
        """Build one from a raw model answer, coercing and aliasing as it goes."""
        problems = validate(answer)
        values = coerce(answer)
        usage = usage or {}
        return cls(
            people_count=values.get("people_count") or 0,
            scene=values.get("primary_subject") or "other",
            # Null when nothing is under construction, which is an answer, not
            # a gap; the CSV and the metadata want a word rather than a blank.
            construction_state=values.get("construction_stage") or "none",
            summary=(values.get("description") or "")[:SUMMARY_MAX_CHARS],
            equipment=list(values.get("equipment_present") or []),
            materials=list(values.get("materials_present") or []),
            activity_level=values.get("work_activity") or "none",
            ppe_observed=list(values.get("ppe_observed") or []),
            model=model,
            total_tokens=usage.get("totalTokenCount"),
            prompt_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            thought_tokens=usage.get("thoughtsTokenCount"),
            fields=values,
            schema_problems=problems,
            answer_temperature=temperature,
            truncated=truncated,
        )

    # --- the two derived views ----------------------------------------------

    def to_text(self) -> str:
        """The paragraph that gets embedded and indexed as the scene vector.

        Written the way someone would search for it: labels first, so a query
        like "dealer shop, cement bags, no people" lines up term for term, and
        the prose description last so it cannot crowd the labels out of a short
        embedding window.

        Only fields with something to say are included. A null and an empty
        list are both silence here -- "sky_condition: not_visible" on an indoor
        photograph is noise that makes every indoor photograph look alike.
        """
        if not self.fields:
            return self._legacy_text()

        get = self.fields.get
        parts: List[str] = []

        subject = _words(get("primary_subject"))
        if get("secondary_subject"):
            subject += f" and {_words(get('secondary_subject'))}"
        parts.append(f"Subject: {subject}.")
        parts.append(f"Setting: {_words(get('setting'))}, {_words(get('locale'))}.")

        if get("construction_present"):
            stage = f"Construction: {_words(get('construction_stage')) or 'under way'}"
            if get("storeys_visible"):
                stage += f", {get('storeys_visible')} storeys"
            if get("work_activity"):
                stage += f", {_words(get('work_activity'))}"
            parts.append(stage + ".")

        if get("materials_present"):
            parts.append(f"Materials: {_join(get('materials_present'))}.")
        if get("steel_visible"):
            steel = f"Steel: {_words(get('steel_form')) or 'present'}"
            if get("steel_quantity_band"):
                steel += f", {_words(get('steel_quantity_band'))}"
            parts.append(steel + ".")
        if get("cement_bags_visible"):
            parts.append(f"Cement bags: {_words(get('cement_bag_band')) or 'present'}.")
        if get("equipment_present"):
            parts.append(f"Equipment: {_join(get('equipment_present'))}.")

        parts.append(f"People visible: {_people(get('people_count') or 0)}.")
        if get("people_count"):
            who = [_words(get("people_activity")), "selfie" if get("is_selfie") else ""]
            detail = ", ".join(w for w in who if w)
            if detail:
                parts.append(f"People: {detail}.")
        if get("ppe_observed"):
            parts.append(f"PPE observed: {_join(get('ppe_observed'))}.")

        if get("brands_visible"):
            parts.append(f"Brands: {_join(get('brands_visible'))}.")
        if get("own_brand_visible"):
            parts.append("Shyam Steel branding visible.")
        if get("competitor_brand_visible"):
            parts.append("Competitor branding visible.")
        if get("shop_name_text"):
            parts.append(f"Shop name: {get('shop_name_text')}.")
        if get("signboard_text"):
            parts.append(f"Signboard: {get('signboard_text')}")

        # Capture conditions are what make two photographs of one place on one
        # day agree, so they earn their place in the vector even though they
        # say nothing about the subject.
        parts.append(
            f"Light: {_words(get('lighting_condition'))}, {_words(get('time_of_day_estimate'))}."
        )
        if get("sky_condition") and get("sky_condition") != "not_visible":
            parts.append(f"Sky: {_words(get('sky_condition'))}.")
        if get("ground_surface") and get("ground_surface") != "not_visible":
            parts.append(f"Ground: {_words(get('ground_surface'))}.")

        flags = [
            name.replace("_", " ")
            for name in ("watermark_present", "timestamp_overlay_present",
                         "rephotograph_suspected", "mirrored_text_present")
            if get(name)
        ]
        if flags:
            parts.append(f"Image notes: {', '.join(flags)}.")
        if get("description"):
            parts.append(get("description"))
        return " ".join(parts)

    def _legacy_text(self) -> str:
        """Scene text for an analysis carrying no questionnaire.

        Test fixtures and records rebuilt from a vector written before the
        questionnaire existed both land here.
        """
        parts = [
            f"Scene: {self.scene}.",
            f"Construction state: {self.construction_state}.",
            f"People visible: {_people(self.people_count)}.",
            f"Activity level: {self.activity_level}.",
            f"PPE observed: {LIST_SEPARATOR.join(self.ppe_observed) or 'none'}.",
        ]
        if self.equipment:
            parts.append(f"Equipment: {', '.join(self.equipment)}.")
        if self.materials:
            parts.append(f"Materials: {', '.join(self.materials)}.")
        if self.summary:
            parts.append(self.summary)
        return " ".join(parts)

    def to_metadata(self) -> Dict[str, Any]:
        """Scene fields for the image vector's metadata.

        Scalars only, so a filter can be evaluated against them. Lists are
        comma-joined rather than JSON-encoded so a substring filter still reads
        naturally. The whole questionnaire goes on the vector, not a summary of
        it: that is what makes a search hit answerable from the vector row
        alone, with no join and no second query.
        """
        meta: Dict[str, Any] = {
            "people_count": self.people_count,
            "scene": self.scene,
            "construction_state": self.construction_state,
            "activity_level": self.activity_level,
            "ppe_observed": ", ".join(self.ppe_observed),
            "equipment": ", ".join(self.equipment),
            "materials": ", ".join(self.materials),
            "summary": self.summary,
            "scene_model": self.model,
            "answer_temperature": self.answer_temperature,
            "scene_truncated": self.truncated,
        }
        for name in MODEL_FIELDS:
            if name not in self.fields:
                continue
            value = self.fields[name]
            # None is dropped by sanitize_metadata anyway; dropping it here as
            # well keeps the two paths honest about "absent means null".
            if value is None:
                continue
            meta[name] = ", ".join(str(v) for v in value) if isinstance(value, list) else value
        return meta

    def to_row(self) -> Dict[str, Any]:
        """The questionnaire as scene-CSV columns."""
        return {name: self.fields.get(name) for name in MODEL_FIELDS}


def _words(value: Any) -> str:
    """`dealer_shop_exterior` -> `dealer shop exterior`, for the embedded text."""
    return str(value).replace("_", " ") if value else ""


def _join(values) -> str:
    return ", ".join(_words(v) for v in (values or []) if v)


def _people(n: int) -> str:
    if n == 0:
        return "no people"
    return "1 person" if n == 1 else f"{n} people"


def _temperature_ladder(setting: str) -> List[float]:
    """Parse "0.5,1.0" into the rungs a truncated answer is retried at."""
    rungs = []
    for part in (setting or "").split(","):
        try:
            rungs.append(float(part.strip()))
        except ValueError:
            continue
    return rungs


USAGE_KEYS = (
    "promptTokenCount", "candidatesTokenCount", "thoughtsTokenCount", "totalTokenCount",
)


def _sum_usage(reports: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Add several usageMetadata blocks together. One image, several attempts."""
    if not reports:
        return {}
    if len(reports) == 1:
        return reports[0]
    summed = {key: sum(int(r.get(key) or 0) for r in reports) for key in USAGE_KEYS}
    # The mark that says which provider billed the counts. Without it a sum of
    # Claude attempts reads as Gemini and is priced at Gemini's rates.
    provider = reports[0].get("provider")
    if provider and all(r.get("provider") == provider for r in reports):
        summed["provider"] = provider
    return summed


def _thinking_config(setting: str) -> Optional[Dict[str, Any]]:
    """Map one setting onto whichever thinking field the model understands.

    Gemini 2.5 takes `thinkingBudget` (an integer); Gemini 3.x replaced it with
    `thinkingLevel` and answers the old field with `400 Request contains an
    invalid argument`. A numeric setting means the former, a word means the
    latter, and blank sends neither.
    """
    value = setting.strip()
    if not value:
        return None
    try:
        return {"thinkingBudget": int(value)}
    except ValueError:
        return {"thinkingLevel": value.upper()}


def _resolve_stage_version():
    """The live stage-definitions version, or None. Never raises.

    Read beside `build_prompt()` so the two cannot disagree about which wording
    is in force. A failure here costs provenance on the rows this process
    writes, and must not cost the process its ability to read photographs.
    """
    try:
        from app.core.stage_prompt import get_stage_prompt_store

        return get_stage_prompt_store().active_version()
    except Exception as exc:  # noqa: BLE001 -- provenance must not fail a read
        logger.warning("Could not resolve the active stage version: %s", exc)
        return None


class GeminiVisionClient(GeminiHTTPClient):
    """Asks the image-fields questionnaire against generateContent."""

    def __init__(self):
        settings = get_settings()
        super().__init__(settings.gemini_vision_model)
        # `build_prompt()` and not the module-level PROMPT, which is frozen at
        # import. The stage definitions are publishable at runtime -- see
        # `app/core/stage_prompt.py` -- and this client is cached one per
        # process, so reading the constant here meant a publish took effect on
        # the next DEPLOY rather than the next photograph.
        # `reset_vision_client()` after a publish is what closes the gap.
        self.prompt = build_prompt()
        # Which published wording that prompt came from, resolved in the same
        # breath as the prompt itself and then carried.
        #
        # **Not looked up again when a scene row is written.** The prompt is
        # fixed at construction and this client lives for the life of the
        # process, so a version read at write time is the version live THEN --
        # which after a republish is a different one, and the row would record
        # wording that never saw the photograph. Snapshotting it here is what
        # makes `image_scenes.stage_prompt_version` mean what it says.
        #
        # None is the built-in definitions, and it is also what a record
        # database that could not be reached leaves behind. Those two are
        # indistinguishable on the row, which is the one honest gap here: the
        # WARNING from `active_body` is the only place the difference shows.
        self.stage_prompt_version = _resolve_stage_version()
        # Built fresh rather than shared for a second reason too:
        # `_drop_array_bounds` edits this in place, and the module-level
        # RESPONSE_SCHEMA is also read by scripts/extract_fields.py and
        # scripts/compare_models.py.
        self.schema = build_schema()
        self.thinking = _thinking_config(settings.scene_thinking)
        self.temperature = settings.scene_temperature
        self.max_output_tokens = settings.scene_max_output_tokens
        self.retry_temperatures = _temperature_ladder(settings.scene_retry_temperatures)

    async def analyse_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> SceneAnalysis:
        """Ask the questionnaire, retrying hotter only if the answer truncated.

        A truncated answer is the one failure a different temperature is known
        to fix. Everything else -- a 400, a block, a transport failure -- is
        final, because asking the same question again at 0.5 will not change it.

        Tokens burned by a discarded attempt are carried on the returned
        analysis, and on the raised error when every rung fails: Google bills
        for a runaway answer whether or not we could parse it.
        """
        spent: List[Dict[str, Any]] = []
        cut_off: Optional[Dict[str, Any]] = None
        ladder = [self.temperature, *self.retry_temperatures]

        for attempt, temperature in enumerate(ladder):
            body = None
            try:
                body = await self._call(image_bytes, mime_type, temperature)
                return self._parse(body, temperature=temperature, wasted=spent)
            except GeminiAPIError as exc:
                if exc.usage:
                    spent.append(exc.usage)
                # A 400 is the model rejecting the request, not the picture. If
                # it is the array bound it can be given up; anything else is
                # final, and so is a 400 that survives dropping it.
                if exc.status_code == 400 and self._drop_array_bounds():
                    body = await self._call(image_bytes, mime_type, temperature)
                    return self._parse(body, temperature=temperature, wasted=spent)
                if "MAX_TOKENS" not in str(exc):
                    exc.usage = _sum_usage(spent)
                    raise
                cut_off = body
                if attempt < len(ladder) - 1:
                    logger.warning(
                        "Vision answer truncated at temperature %s; retrying hotter", temperature
                    )

        # Every rung truncated. Keep what was written rather than nothing: the
        # fields come back in a fixed order, so an answer that died inside a
        # transcription still has every subject, material, people and lighting
        # field before it correctly filled in.
        salvaged = self._salvage(cut_off, ladder[-1], spent)
        if salvaged is not None:
            return salvaged
        raise GeminiAPIError(
            f"Vision model '{self.model}' truncated at every temperature and "
            f"nothing could be salvaged",
            usage=_sum_usage(spent),
        )

    def _drop_array_bounds(self) -> bool:
        """Strip `maxItems` from the schema and say whether anything changed.

        Same shape of problem as `_thinking_config`: the schema dialect differs
        between model versions, and the failure mode is a flat 400 that would
        take *every* ingest down rather than the few images the bound exists to
        protect. `maxItems` is documented on Gemini's Schema type, so this is
        expected never to fire -- but "expected" is not a thing to bet the whole
        pipeline on, and the cost of being wrong is total.

        Loop protection is not lost when this fires: `MAX_LIST_ITEMS` still
        trims in `coerce`, and the temperature ladder and salvage still run.
        Only the structural stop goes.
        """
        properties = self.schema.get("properties", {})
        dropped = [name for name, node in properties.items() if node.pop("maxItems", None) is not None]
        if dropped:
            logger.warning(
                "Vision model '%s' rejected the schema; retrying without maxItems on %d array(s). "
                "Repetition loops now rely on the temperature ladder alone.",
                self.model, len(dropped),
            )
        return bool(dropped)

    def _salvage(self, body: Optional[Dict[str, Any]], temperature: float, spent: List[Dict[str, Any]]) -> Optional[SceneAnalysis]:
        """Recover the complete fields from the last truncated answer."""
        if not body:
            return None
        candidate = (body.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        answer = salvage_json(text or "")
        if answer is None:
            return None
        logger.warning(
            "Vision answer truncated at every temperature; salvaged %d of %d fields",
            len(answer), len(MODEL_FIELDS),
        )
        return SceneAnalysis.from_answer(
            answer,
            model=self.model,
            usage=_sum_usage(spent),
            temperature=temperature,
            truncated=True,
        )

    async def _call(self, image_bytes: bytes, mime_type: str, temperature: float) -> Dict[str, Any]:
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        generation_config: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseSchema": self.schema,
            # Same picture, same row, every time: these answers are counted and
            # compared across the corpus, so a sampled one is not usable data.
            "temperature": temperature,
            # A ceiling, not a reservation -- a call capped at 10,000 that used
            # 1,343 bills 1,343. It is set high because the failure it prevents
            # is total: an image dense with signage runs long, the JSON is cut
            # off mid-string, and the whole answer is lost rather than trimmed.
            "maxOutputTokens": self.max_output_tokens,
        }
        if self.thinking is not None:
            # Thought tokens bill at the output rate and this task does not need
            # them; unconstrained, the flash models spent 150-710 per image.
            generation_config["thinkingConfig"] = self.thinking
        payload = {
            "contents": [{"parts": [
                {"inlineData": {"mimeType": mime_type, "data": encoded}},
                {"text": self.prompt},
            ]}],
            "generationConfig": generation_config,
        }
        return await self.post("generateContent", payload)

    def _parse(self, body: Dict[str, Any], temperature: float = 0.0, wasted: Optional[List[Dict[str, Any]]] = None) -> SceneAnalysis:
        usage = body.get("usageMetadata") or {}
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(
                f"Vision model '{self.model}' returned nothing ({reason})", usage=usage
            )

        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"Vision model '{self.model}' returned no text part "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            )

        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            # Structured output should make this impossible; a truncated
            # response (finishReason=MAX_TOKENS) is the way it still happens.
            raise GeminiAPIError(
                f"Vision model '{self.model}' returned malformed JSON "
                f"(finishReason={candidate.get('finishReason', 'unknown')})",
                usage=usage,
            ) from None
        if not isinstance(parsed, dict):
            raise GeminiAPIError(
                f"Vision model '{self.model}' did not return an object", usage=usage
            )

        analysis = SceneAnalysis.from_answer(
            parsed,
            model=self.model,
            # The attempts that truncated on the way here are billed too, so
            # they are folded into this image's usage rather than written off.
            usage=_sum_usage([*(wasted or []), usage]),
            temperature=temperature,
        )
        if analysis.schema_problems:
            logger.info(
                "Vision answer had %d off-schema field(s): %s",
                len(analysis.schema_problems), "; ".join(analysis.schema_problems[:5]),
            )
        return analysis


_vision_client: Optional[GeminiVisionClient] = None


def get_vision_client() -> GeminiVisionClient:
    """The cached client, rebuilt when the stage definitions in force have moved on.

    `reset_vision_client()` after a publish only reaches the process that handled
    the publish. Every other process -- a second worker, another replica -- kept
    reading under the old prompt and, now that stages can be added and renamed,
    the old enum too, until it restarted. Comparing the client's version with the
    one in force (re-read at most every few seconds, see `stage_ladder.current`)
    closes that gap for all of them.
    """
    global _vision_client
    if _vision_client is not None and not _vision_client_is_current(_vision_client):
        _vision_client = None
    if _vision_client is None:
        _vision_client = GeminiVisionClient()
    return _vision_client


def _vision_client_is_current(client: GeminiVisionClient) -> bool:
    try:
        from app.core.stage_ladder import current

        return int(client.stage_prompt_version or 0) == current().version
    except Exception:  # noqa: BLE001 -- a staleness check must never fail a read
        return True


def reset_vision_client() -> None:
    """Drop the cached client. Used by tests and on config change."""
    global _vision_client
    _vision_client = None
