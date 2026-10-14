"""The intake questionnaire: is this photograph fit to enter the pipeline at all.

The second pipeline starts here, and it starts by refusing things. Everything
downstream of it -- the stage reading, the scope, the forecast, the take-off --
was built on the assumption that the photograph in front of it is a legible,
whole view of a building under construction. Nothing enforced that assumption.
`app/core/image_fields.py` measures it after the fact (`primary_subject`,
`is_selfie`, `image_quality`) but measuring is not gating: those answers arrive
*from* the call that already cost $0.0028, on an image that has already been
embedded, indexed and joined to a visit.

This asks the four questions that decide whether the photograph should have been
accepted, before any of that happens:

  1. can anything be read off it at all -- blurred, dark, empty frame
  2. is it construction
  3. is it a selfie
  4. is the building shown whole, from the ground to the top

and it asks them in **one** `generateContent`, because the image is re-billed on
every call: at 258 tokens of image against a prompt of this size, a second
question asked separately costs almost as much as the first. Priced at the
configured rates the whole check is about $0.0003 -- roughly a ninth of the
questionnaire it stands in front of.

**Why a model and not the free local gate.** `app/core/image_quality.py` still
runs first and still costs nothing, and it is kept for exactly what it is good
at: a frame with no detail in it. Measured against 3,327 images this pipeline
had already paid to have judged, its blur floor recovers 27% of the images the
model itself called `very_blurry`, at 73% precision -- because the Laplacian
distributions of `sharp` and `very_blurry` overlap (very_blurry p75 = 350,
sharp p25 = 320). It is a junk filter, not a blur classifier, and no threshold
makes it one. Questions 2 to 4 are not measurable locally at all.

**Every name here is distinct from the layer-two questionnaire.** `legibility`
and not `image_quality`, `selfie_framing` and not `is_selfie`,
`shows_construction` and not `construction_present`. The two answers travel
together on the same image and a field meaning "what we let in" must never be
confused with one meaning "what the picture showed" -- the same rule
`app/core/verdict_model.py` follows for the same reason.

**`REUPLOAD_RULES` is the only definition of a refusal.** The verdict, the
messages shown to whoever has to take the photograph again, the API's rule
listing and the tests all read that one table, so there is no second place where
"a selfie is not acceptable" could be written differently.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from app.core.image_fields import (
    coerce_with,
    enum,
    flag,
    number,
    render_fields,
    schema_for,
    text,
    validate_against,
)

__all__ = [
    "ACCEPT",
    "BUILDING_FRAMINGS",
    "FIELDS",
    "LEGIBILITIES",
    "PROMPT",
    "PROMPT_HEADER",
    "RESPONSE_SCHEMA",
    "REUPLOAD",
    "REUPLOAD_RULES",
    "Rule",
    "build_prompt",
    "build_schema",
    "coerce",
    "reasons_for",
    "rule_catalogue",
    "validate",
    "verdict_for",
]

# The two verdicts. There is no third: an image this check cannot reach a
# decision about is an *error* on the response, not a verdict on the picture,
# and the caller decides whether a failed check blocks an upload. Inventing a
# "maybe" here would put the ambiguity somewhere nobody looks at it.
ACCEPT = "accept"
REUPLOAD = "reupload"

LEGIBILITIES = ["clear", "soft", "blurred", "unreadable"]

# `groundworks_no_building_yet` is sixth and `no_building` stays LAST, and that
# order is load-bearing rather than tidy. `image_fields._as_enum` falls back to
# `allowed[-1]` for a value it cannot parse, on the principle that the last
# member is the indeterminate end -- and the last member is currently one that
# REFUSES. Putting a passing value there would turn every unparseable framing
# answer into an accept, silently. See the test that pins this.
BUILDING_FRAMINGS = [
    "whole_building",
    "top_cut_off",
    "base_cut_off",
    "top_and_base_cut_off",
    "close_up_detail",
    "groundworks_no_building_yet",
    "no_building",
]

# Three values and two of them pass, for the same reason `SELFIE_FRAMINGS` has
# three. "Is the whole building in the frame" answered against a site has no way
# to record the common and perfectly good case -- an ordinary field photograph,
# taken close in because there is nowhere to stand back to -- so every one of
# them fell into the refusing bucket. Measured: 493 of 551 refusals on that rule
# were legible construction photographs cut by the frame and nothing else wrong
# with them. Naming the middle case is what stops a close-in shot of the whole
# job reading as a close-up of one brick.
WORK_FRAMINGS = ["site_view", "part_of_the_work", "one_detail_only"]

# Three values and two of them pass, which is the whole point of asking it as an
# enum rather than as a boolean. "Is this a selfie" answered true/false has no
# way to record the common and perfectly acceptable case -- a site photograph
# with workers in it -- and a model forced to choose leans on the presence of a
# face. Naming the middle case is what stops a bricklayer in the background
# reading as a selfie.
SELFIE_FRAMINGS = ["not_a_selfie", "people_in_frame", "selfie"]


FIELDS: List[Dict[str, Any]] = [
    # --- can anything be read off it ----------------------------------------
    enum("legibility", LEGIBILITIES, null=False,
         note="how much detail can actually be made out. clear and soft are both "
              "readable -- soft is a slightly out-of-focus photograph you can still "
              "work from. blurred means the detail is gone and you would not trust "
              "what you think you see. unreadable means there is nothing to judge at "
              "all: a black frame, a blown-out white frame, a smear"),
    flag("frame_has_content",
         note="whether there is any identifiable subject in the frame at all. false "
              "for a photograph of the ground, a thumb over the lens, a wall filling "
              "the shot with nothing to place it by. This is about emptiness, not "
              "about focus -- a sharp photograph of nothing is still false here"),

    # --- is it construction --------------------------------------------------
    flag("shows_construction",
         note="whether this photograph is of construction: a building under "
              "construction, a structure being built, extended or renovated, or the "
              "site it stands on. A finished building with no work in progress is "
              "false. A dealer shop, a godown, a stack of material on its own, an "
              "office, a road, a document or a screen is false"),

    # --- is it a selfie -------------------------------------------------------
    enum("selfie_framing", SELFIE_FRAMINGS, null=False,
         note="not_a_selfie: nobody is in the photograph, or the people in it are "
              "incidental. people_in_frame: workers, a site engineer or bystanders "
              "are present, working, standing or even looking at the camera -- this "
              "is a normal site photograph and it is ACCEPTABLE. selfie: the "
              "photograph was taken of the person holding the camera -- a face at "
              "arm's length filling a large part of the frame, a front-camera "
              "portrait, the subject posed against the site as a backdrop. Judge it "
              "by whether the PERSON or the SITE is the subject, not by whether a "
              "face is visible"),

    # --- is the building whole ------------------------------------------------
    enum("building_framing", BUILDING_FRAMINGS, null=False,
         note="how much of the building the frame contains. whole_building: the "
              "structure is shown complete from where it meets the ground to its "
              "topmost point, with nothing cut off by the edge of the frame. "
              "top_cut_off, base_cut_off, top_and_base_cut_off: a building is the "
              "subject but the frame cuts it. close_up_detail: a wall, a column, a "
              "beam, a joint, a stack of material -- the photograph is of a part, and "
              "there is no whole building in it to judge. groundworks_no_building_yet: "
              "excavation, footing pits, rebar cages standing in them, a raft, a pile "
              "cap, column stubs at plinth level -- work has started and no structure "
              "is standing yet, so there is no building to frame. no_building: there is "
              "no building or structure in the photograph at all"),

    # --- is the work itself legible -------------------------------------------
    enum("work_framing", WORK_FRAMINGS, null=False,
         note="how much of the WORK is in the frame, judged separately from whether "
              "any building is whole. site_view: the work and enough of its "
              "surroundings are both in frame -- an excavation with its pits and spoil "
              "heaps, a frame with its columns and slabs, a wall being raised with the "
              "building it belongs to around it. part_of_the_work: the work fills the "
              "frame and is cut by it, and you can still say what stage it has reached "
              "-- this is the ordinary field photograph, taken close in because there "
              "is nowhere to stand back to, and it is ACCEPTABLE. one_detail_only: one "
              "wall face, a beam-column joint, a bundle of rods, a heap of sand, a "
              "close-up of brickwork, with nothing around it to say what is being "
              "built or how far it has got"),

    # --- how sure, and one sentence for whoever has to reshoot -----------------
    number("confidence", low=0.0, high=1.0, null=False,
           note="how sure you are of the answers above, 0 to 1. Low when the "
                "photograph is hard to read, or when the building might continue "
                "outside the frame in a way you cannot confirm"),
    text("intake_note", max_len=200,
         note="one plain sentence saying what is wrong with this photograph, "
              "addressed to the person who took it and would have to take it again. "
              "Null when nothing is wrong with it. Never describe the building "
              "itself here -- that is not what this field is for"),
]

RESPONSE_SCHEMA = schema_for(FIELDS)


# --- the rules ----------------------------------------------------------------
#
# One table, read by everything. `terminal` marks a rule whose firing makes the
# other answers meaningless: if nothing can be read off the photograph then
# "not construction" and "the building is cut off" are not findings about the
# photograph, they are restatements of the fact that nobody could see it. When a
# terminal rule fires it is the only reason reported, so the person retaking the
# picture is told the one thing that is actually wrong.


class Rule:
    """One reason a photograph is sent back, and the one place it is defined."""

    def __init__(self, name: str, test: Callable[[Dict[str, Any], Any], bool],
                 message: str, *, terminal: bool = False, setting: Optional[str] = None):
        self.name = name
        self.test = test
        self.message = message
        self.terminal = terminal
        # The setting that switches this rule off, or None for a rule that
        # cannot be. Named rather than captured so `rule_catalogue` can report
        # which rules are live without re-deriving it.
        self.setting = setting

    def enabled(self, settings) -> bool:
        return True if self.setting is None else bool(getattr(settings, self.setting, True))

    def fires(self, answer: Dict[str, Any], settings) -> bool:
        return self.enabled(settings) and bool(self.test(answer, settings))


REUPLOAD_RULES: List[Rule] = [
    Rule(
        "unreadable",
        lambda a, s: a.get("legibility") == "unreadable" or not a.get("frame_has_content", True),
        "There is nothing in this photograph to read. Take it again.",
        terminal=True,
    ),
    Rule(
        "blurred",
        lambda a, s: a.get("legibility") == "blurred",
        "This photograph is too blurred to work from. Hold the camera steady and take it again.",
        terminal=True,
    ),
    Rule(
        "not_construction",
        lambda a, s: not a.get("shows_construction", True),
        "This is not a photograph of construction work. Photograph the building being built.",
        setting="intake_require_construction",
    ),
    Rule(
        "selfie",
        lambda a, s: a.get("selfie_framing") == "selfie" and not selfies_let_through(),
        "This is a selfie. Photograph the building, not yourself -- workers in the "
        "picture are fine.",
        setting="intake_reject_selfies",
    ),
    # Ahead of `building_incomplete` on purpose. `primary_reason` is the first
    # rule that fires, and when both fire this is the one worth saying: stepping
    # back fixes the framing too.
    Rule(
        "close_up_only",
        lambda a, s: a.get("work_framing") == "one_detail_only",
        "This is a close-up of one part. Step back so the work and enough of the "
        "site around it are both in the frame.",
        setting="intake_require_work_in_frame",
    ),
    # Names the three values it refuses rather than testing `!= "whole_building"`.
    # That is the whole repair: the old test refused five of six answers, so a
    # value added to the enum was refused by default and a site with no building
    # standing on it had no answer that let it through. Enumerated positively, a
    # member added later passes unless someone decides otherwise.
    Rule(
        "building_incomplete",
        lambda a, s: a.get("building_framing") in (
            "top_cut_off", "base_cut_off", "top_and_base_cut_off"),
        "The whole building is not in the frame. Step back and take it again so the "
        "building is complete from the ground to the top.",
        setting="intake_require_whole_building",
    ),
]


def _today():
    from datetime import date

    return date.today()


def selfies_let_through(today=None) -> bool:
    """Whether the door lets a selfie through today. Never raises.

    Until the verdict rule set's `selfie_pass_until` (inclusive) a selfie is not
    sent back; the verdict rule `selfie_let_through` flags it instead. Blank, a
    date that has passed, or rules that cannot be read: selfies are sent back.
    """
    from datetime import date

    try:
        from app.core.verdict_rule_store import active_rule_set

        until = str((active_rule_set()[0].get("settings") or {}).get("selfie_pass_until") or "")
        last = date.fromisoformat(until.strip()[:10]) if until.strip() else None
    except Exception:  # noqa: BLE001 -- the door's own rule stands
        return False
    return last is not None and (today or _today()) <= last


def reasons_for(answer: Dict[str, Any], settings=None) -> List[Dict[str, str]]:
    """Every rule this answer trips, in table order, terminal rules alone.

    Returns dicts rather than Rules so the result is directly serialisable and
    the API layer holds no copy of the wording.
    """
    settings = settings or _settings()
    fired = [rule for rule in REUPLOAD_RULES if rule.fires(answer, settings)]
    terminal = [rule for rule in fired if rule.terminal]
    if terminal:
        fired = terminal[:1]
    return [{"rule": rule.name, "message": rule.message} for rule in fired]


def verdict_for(answer: Dict[str, Any], settings=None) -> str:
    return REUPLOAD if reasons_for(answer, settings) else ACCEPT


def rule_catalogue(settings=None) -> List[Dict[str, Any]]:
    """The rule table as data, including which rules are currently switched on.

    Exposed on the API so a caller can render the refusal messages, and check
    what this deployment actually enforces, without hardcoding either.
    """
    settings = settings or _settings()
    return [
        {
            "rule": rule.name,
            "message": rule.message,
            "terminal": rule.terminal,
            "setting": rule.setting,
            "enabled": rule.enabled(settings),
        }
        for rule in REUPLOAD_RULES
    ]


# --- the prompt ---------------------------------------------------------------

PROMPT_HEADER = """You are the intake check on a photograph before it enters a construction-monitoring system. You are not describing the photograph and you are not assessing the building. You are deciding one thing: is this photograph fit to be used as evidence of construction work, or does the person who took it need to take it again.

These photographs are taken by field staff of a steel and construction-materials business, visiting sites where their customers are building. What is wanted is a clear view of the work being done -- the building under construction, or the ground being prepared for one before any of it is standing. What arrives instead is often a selfie taken at the visit, a close-up of one wall, a photograph of the dealer's shop rather than the site, or a picture too dark or too shaken to read.

Be strict, and be strict in one direction only. Sending back a usable photograph costs a field visit; letting through an unusable one puts a wrong reading into a permanent record. Where you genuinely cannot tell, say so through `confidence` rather than by guessing the answer that lets the photograph through.

How to answer:

- Answer every field. A field is never left out.
- Judge only what is in this photograph. Do not allow for what the person might have meant to photograph.
- A true/false field is never null. false means you looked and it is not so.
- Workers, engineers and bystanders in a site photograph are normal and acceptable. A photograph is only a selfie when the person holding the camera is the subject of it.
- At the earliest stages there is no building yet. An excavation, a row of footing pits, rebar cages standing in them, a raft, a pile cap, column stubs at plinth level: that is a construction site with no structure standing on it, and "is the whole building in the frame" has no answer there. Record it as `groundworks_no_building_yet`. It is not a close-up and it is not an empty frame. Answer it about the work being done, not about any finished building that happens to stand nearby -- an existing house beside a new foundation is background, not the subject.
- "The whole building" means the structure is complete within the frame: you can see where it meets the ground and you can see its highest point, and neither is cut off by the edge of the picture. A building that continues past the edge of the frame is not whole, however much of it is showing. Record what the frame actually holds -- whether a cut-off view is acceptable evidence is decided after you answer, and is not yours to weigh.
- `work_framing` is a different question from `building_framing` and is answered separately. Ask only whether someone could say from this photograph what stage the work has reached. A building cut off at the top can still be a plain `site_view` of the work; a whole building photographed from far away can still be `one_detail_only` if nothing of the work is visible on it.
- Do not identify anyone, and do not transcribe any phone number or GST number.

The fields:

"""

PROMPT_FOOTER = """

Return JSON with exactly these keys, in this order, and nothing else."""


def build_prompt() -> str:
    return PROMPT_HEADER + render_fields(FIELDS) + PROMPT_FOOTER


def build_schema() -> Dict[str, Any]:
    return schema_for(FIELDS)


PROMPT = build_prompt()


def validate(answer: Dict[str, Any]) -> List[str]:
    """`validate_against` over this questionnaire."""
    return validate_against(FIELDS, answer)


def coerce(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`coerce_with` over this questionnaire, then the one dependency worth forcing.

    `building_framing` is enforced rather than trusted for the reason
    `image_fields.coerce` enforces the scope fields: it decides, silently,
    whether a photograph is sent back to a field officer. An answer that says
    there is no building in the frame and then reports the building as whole is
    not a judgement call to preserve -- it is a contradiction, and the safe
    reading of a contradiction here is the one that does not let the photograph
    through.
    """
    values = coerce_with(FIELDS, answer)
    if not values.get("frame_has_content"):
        values["building_framing"] = "no_building"
    return values


def _settings():
    from app.config import get_settings

    return get_settings()
