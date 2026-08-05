"""Vision probe: what a picture actually contains, alongside its embedding.

`embedContent` cannot answer questions. A text part placed next to the image
is *embedded*, not obeyed -- the API has no instruction channel and bills both
parts as input. So everything the pipeline needs to know about a picture, as
opposed to how it compares to other pictures, has to come from a second call,
to `generateContent`.

The probe asks the whole construction-site questionnaire in one call, because
the image is re-billed on every call: it dominates the token count, so a second
question asked separately costs almost as much as the first.
"""
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.gemini_client import GeminiAPIError, GeminiHTTPClient

logger = logging.getLogger(__name__)

# Pinecone caps metadata per vector, and these are labels, not prose.
SUMMARY_MAX_CHARS = 500
ITEM_MAX_CHARS = 60
MAX_ITEMS = 15

SCENES = [
    "Construction Site", "Road Construction", "Building Construction", "Demolition",
    "Industrial Site", "Residential Area", "Urban Street", "Warehouse", "Other",
]
CONSTRUCTION_STATES = [
    "Site Preparation", "Excavation", "Foundation Work", "Structural Framing",
    "Concrete Work", "Masonry", "Roofing", "Interior Work", "Finishing",
    "Road Paving", "Utility Installation", "Heavy Earthwork", "Material Storage",
    "Equipment Idle", "Completed Construction", "Unknown",
]
ACTIVITY_LEVELS = ["None", "Low", "Moderate", "High"]
PPE_ANSWERS = ["Yes", "Partially", "No", "Cannot Determine"]

PROMPT = """You are an expert construction site image analyst.

Your task is to analyze the provided image while focusing ONLY on the construction activity and relevant objects.

Ignore the following unless they directly affect the construction activity:
- Sky
- Clouds
- Trees
- Grass
- Mountains
- Distant scenery
- Background landscape
- Decorative objects

Instead, focus on:
- Workers
- Construction machinery
- Vehicles
- Building structures
- Scaffolding
- Materials
- Safety equipment
- Roads under construction
- Excavation
- Concrete work
- Cranes
- Earth-moving equipment

Instructions:

1. Count the number of visible people.
   - Count only people that are reasonably visible.
   - Ignore people that cannot be confidently identified.
   - Return an integer.

2. Determine the primary scene.
   Choose one:
   - Construction Site
   - Road Construction
   - Building Construction
   - Demolition
   - Industrial Site
   - Residential Area
   - Urban Street
   - Warehouse
   - Other

3. If the image depicts a construction-related scene:
   Determine its current state by selecting the best description:
   - Site Preparation
   - Excavation
   - Foundation Work
   - Structural Framing
   - Concrete Work
   - Masonry
   - Roofing
   - Interior Work
   - Finishing
   - Road Paving
   - Utility Installation
   - Heavy Earthwork
   - Material Storage
   - Equipment Idle
   - Completed Construction
   - Unknown

4. Briefly describe what is happening in one or two sentences.

5. List the major visible construction equipment.

6. List the major visible construction materials.

7. Estimate the activity level:
   - None
   - Low
   - Moderate
   - High

8. Estimate whether proper PPE (helmets, reflective vests, safety gear) appears to be used.
   Answer:
   - Yes
   - Partially
   - No
   - Cannot Determine

Important:
- Do not invent objects that are not visible.
- If uncertain, answer "Unknown" or "Cannot Determine."
- Ignore the weather, sky, trees, and unrelated background elements unless they affect the construction activity.

Return ONLY the following JSON:

{
  "people_count": 0,
  "scene": "",
  "construction_state": "",
  "summary": "",
  "equipment": [],
  "materials": [],
  "activity_level": "",
  "ppe_observed": ""
}"""


@dataclass(frozen=True)
class SceneAnalysis:
    """What the vision model reported about one image."""

    people_count: int
    scene: str
    construction_state: str
    summary: str
    equipment: List[str] = field(default_factory=list)
    materials: List[str] = field(default_factory=list)
    activity_level: str = "None"
    ppe_observed: str = "Cannot Determine"
    model: str = ""
    total_tokens: Optional[int] = None
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    thought_tokens: Optional[int] = None

    def to_text(self) -> str:
        """The paragraph that gets embedded and indexed as the scene vector.

        Written the way someone would search for it: the labels first, so a
        query like "excavation, no workers" lines up term for term.
        """
        if self.people_count == 0:
            people = "no people"
        elif self.people_count == 1:
            people = "1 person"
        else:
            people = f"{self.people_count} people"
        parts = [
            f"Scene: {self.scene}.",
            f"Construction state: {self.construction_state}.",
            f"People visible: {people}.",
            f"Activity level: {self.activity_level}.",
            f"PPE observed: {self.ppe_observed}.",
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

        Scalars only, so Pinecone can filter on them -- `people_count`,
        `scene` and `construction_state` are the ones worth querying directly.
        The lists are comma-joined rather than JSON-encoded so a substring
        filter still reads naturally.
        """
        return {
            "people_count": self.people_count,
            "scene": self.scene,
            "construction_state": self.construction_state,
            "activity_level": self.activity_level,
            "ppe_observed": self.ppe_observed,
            "equipment": ", ".join(self.equipment),
            "materials": ", ".join(self.materials),
            "summary": self.summary,
            "scene_model": self.model,
        }


def build_schema() -> Dict[str, Any]:
    """Force structured output, so the answer never needs parsing out of prose.

    The four label fields are enums, which is what stops the model returning a
    near-miss like "Building construction" that then fails an exact-match
    Pinecone filter.
    """
    return {
        "type": "OBJECT",
        "properties": {
            "people_count": {"type": "INTEGER"},
            "scene": {"type": "STRING", "enum": SCENES},
            "construction_state": {"type": "STRING", "enum": CONSTRUCTION_STATES},
            "summary": {"type": "STRING"},
            "equipment": {"type": "ARRAY", "items": {"type": "STRING"}},
            "materials": {"type": "ARRAY", "items": {"type": "STRING"}},
            "activity_level": {"type": "STRING", "enum": ACTIVITY_LEVELS},
            "ppe_observed": {"type": "STRING", "enum": PPE_ANSWERS},
        },
        "required": [
            "people_count", "scene", "construction_state", "summary",
            "equipment", "materials", "activity_level", "ppe_observed",
        ],
        # Without this the model is free to reorder, and the questionnaire reads
        # in the order the answers were asked for.
        "propertyOrdering": [
            "people_count", "scene", "construction_state", "summary",
            "equipment", "materials", "activity_level", "ppe_observed",
        ],
    }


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


class GeminiVisionClient(GeminiHTTPClient):
    """Asks the construction-site questionnaire against generateContent."""

    def __init__(self):
        settings = get_settings()
        super().__init__(settings.gemini_vision_model)
        self.prompt = PROMPT
        self.schema = build_schema()
        self.thinking = _thinking_config(settings.scene_thinking)

    async def analyse_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> SceneAnalysis:
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        generation_config: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseSchema": self.schema,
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
        return self._parse(await self.post("generateContent", payload))

    def _parse(self, body: Dict[str, Any]) -> SceneAnalysis:
        candidates = body.get("candidates") or []
        if not candidates:
            reason = (body.get("promptFeedback") or {}).get("blockReason", "no candidates")
            raise GeminiAPIError(f"Vision model '{self.model}' returned nothing ({reason})")

        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = next((part["text"] for part in parts if "text" in part), None)
        if text is None:
            raise GeminiAPIError(
                f"Vision model '{self.model}' returned no text part "
                f"(finishReason={candidate.get('finishReason', 'unknown')})"
            )

        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            # Structured output should make this impossible; a truncated
            # response (finishReason=MAX_TOKENS) is the way it still happens.
            raise GeminiAPIError(
                f"Vision model '{self.model}' returned malformed JSON "
                f"(finishReason={candidate.get('finishReason', 'unknown')})"
            ) from None
        if not isinstance(parsed, dict):
            raise GeminiAPIError(f"Vision model '{self.model}' did not return an object")

        usage = body.get("usageMetadata") or {}
        return SceneAnalysis(
            people_count=_count(parsed.get("people_count")),
            scene=_one_of(parsed.get("scene"), SCENES, "Other"),
            construction_state=_one_of(parsed.get("construction_state"), CONSTRUCTION_STATES, "Unknown"),
            summary=str(parsed.get("summary") or "").strip()[:SUMMARY_MAX_CHARS],
            equipment=_items(parsed.get("equipment")),
            materials=_items(parsed.get("materials")),
            activity_level=_one_of(parsed.get("activity_level"), ACTIVITY_LEVELS, "None"),
            ppe_observed=_one_of(parsed.get("ppe_observed"), PPE_ANSWERS, "Cannot Determine"),
            model=self.model,
            total_tokens=usage.get("totalTokenCount"),
            prompt_tokens=usage.get("promptTokenCount"),
            output_tokens=usage.get("candidatesTokenCount"),
            thought_tokens=usage.get("thoughtsTokenCount"),
        )


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _one_of(value: Any, allowed: List[str], fallback: str) -> str:
    """Snap a label onto the allowed set.

    The schema declares these as enums, but a model that ignores the enum would
    otherwise write a value no exact-match metadata filter can ever hit.
    """
    match = {item.lower(): item for item in allowed}.get(str(value or "").strip().lower())
    return match if match is not None else fallback


def _items(value: Any) -> List[str]:
    """Deduplicate and bound a list field.

    Observed live: a model degenerated into a repeat loop and returned 700+
    array entries of its own reasoning. Unbounded, that all lands in metadata.
    """
    if not isinstance(value, list):
        return []
    seen: List[str] = []
    for entry in value:
        item = str(entry).strip()[:ITEM_MAX_CHARS]
        if item and item not in seen:
            seen.append(item)
        if len(seen) >= MAX_ITEMS:
            break
    return seen


_vision_client: Optional[GeminiVisionClient] = None


def get_vision_client() -> GeminiVisionClient:
    global _vision_client
    if _vision_client is None:
        _vision_client = GeminiVisionClient()
    return _vision_client
