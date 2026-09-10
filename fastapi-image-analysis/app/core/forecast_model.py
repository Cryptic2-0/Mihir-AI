"""The fourth questionnaire: how long this project will take to finish.

The question everything else in this feature exists to set up. Two things are
determined before it is asked, from photographs already read:

    SCOPE   how big the project is -- a gross built area and a size class
    STAGE   which of four stages it has reached

Neither answers the duration on its own, and that is the whole reason both are
determined. A site at the structural stage is three weeks from the next stage if
it is a single room and five months if it is four floors over a large footprint;
a large project at `finishing` is closer to done than a small one at
`substructure`. The model is handed both, told what remains, and asked how long.

The three before it read *evidence*. `image_fields.py` asks what is in a
photograph, `verdict_model.py` asks whether two photographs are the same place,
`takeoff_model.py` asks what a drawing says. This one asks for a **forecast**,
which is a different kind of answer and carries a different kind of risk, so the
rules around it are tighter rather than looser.

**Why a model and not a table.** A table of days-per-stage keyed on (stage,
size) is the obvious implementation and it was the alternative considered. It
loses on the thing that actually decides a construction programme: a table
cannot see that the last four photographs show no workers, that the monsoon is
in them, that the formwork is still up three weeks after the pour, or that this
site's own completed stages already ran at twice the usual pace. All of that is
already in the dossier, unread by a lookup. The cost of asking is one text-only
`generateContent` per site -- no photographs are sent, every input was paid for
at ingest -- and that is cheap enough that the table's only remaining advantage,
price, does not survive either.

**What it costs to be wrong.** A duration is the one output of this service that
somebody might act on commercially, and a number from a language model cannot be
re-derived, audited or argued with the way `12.0 * 10.0` can. Four things are
therefore built in rather than hoped for:

  * `evidence_used` makes the model name the inputs it actually leaned on. An
    estimate that cites nothing is visible as one.
  * `forecast_confidence` and `not_assessable` are real, reachable answers, and
    the prompt spends more words on when to refuse than on how to estimate.
  * The estimate is a **range**, not a point. `days_to_next_stage_low` and
    `_high` are both required, and a model that wants to say "about a month"
    has to say how wide a month is. A single number reads as precision nobody
    has.
  * `app/core/site_forecast.py` computes the site's own observed pace from its
    timeline, independently, and puts the two side by side. That is the same
    instrument `verdict_model` describes for the cosine bands: the arithmetic
    is not the verdict, but a model that systematically disagrees with it is a
    finding about the model.

**It decides neither the size nor the stage.** Both arrive already determined,
from `app/core/scope_model.py`, over answers recorded at ingest. This ask is
given them and asked only what follows. Letting it re-read either would put an
unauditable judgement upstream of the auditable ones, and the point of settling
size and stage first is that the duration is then the only thing being guessed.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.core.image_fields import (
    coerce_with,
    count,
    enum,
    items,
    render_fields,
    schema_for,
    text,
    validate_against,
)

__all__ = [
    "EVIDENCE_KINDS",
    "FIELDS",
    "FORECAST_BASIS",
    "LIMITING_FACTORS",
    "PROGRESS_STATUSES",
    "PROMPT",
    "RESPONSE_SCHEMA",
    "build_prompt",
    "coerce",
    "validate",
]


# Stated in code, not asked of the model, for the reason
# `takeoff_model.NOT_A_BOQ` and `verdict_model.STRUCTURAL_CALCULATION_BASIS` are:
# a disclaimer written by the thing being disclaimed is not a disclaimer.
FORECAST_BASIS = (
    "This is an estimate read off site photographs, not a construction "
    "programme. It has no access to the contract, the labour on site, the "
    "material supply, the finance, the weather ahead or the drawings, and none "
    "of those has been assumed. It says what photographs of this stage of this "
    "kind of building usually imply about the next one."
)

# The four ways a site can be doing against its own stage, and `not_assessable`
# is the one the prompt works hardest to make reachable. Three states of a real
# reading plus an honest refusal, rather than a scale -- a five-point severity
# would invite the model to split hairs it has no evidence to split.
PROGRESS_STATUSES = (
    "on_track",
    "slow",
    "stalled",
    "not_assessable",
)

# What is actually driving the estimate. Asked because the reason field is prose
# and prose cannot be counted: "how many of our stalled sites are stalled for
# want of activity rather than want of evidence" is a question about a column.
LIMITING_FACTORS = (
    "stage_normal_duration",   # nothing unusual; this is what the work takes
    "project_size",            # the scale of the build is the constraint
    "size_unknown",            # the footprint could not be read, so neither can this
    "no_activity_observed",    # workers and work absent across the photographs
    "evidence_too_thin",       # too few or too poor photographs to say
    "long_gap_since_visit",    # nobody has been recently enough to know
    "seasonal_or_weather",     # visible wet or seasonal interruption
    "indeterminate",
)

# The inputs the model may cite. A closed list so the citations are countable,
# and so "I used the evidence" cannot be one of them.
EVIDENCE_KINDS = (
    "current_stage",
    "stages_remaining",
    "project_size",
    "gross_area",
    "storeys",
    "this_site_measured_pace",
    "days_at_current_stage",
    "visit_timeline",
    "work_activity",
    "workers_present",
    "equipment_present",
    "materials_present",
    "formwork_or_scaffolding",
    "weather_signs",
    "photograph_count",
    "photograph_quality",
)


FIELDS: List[Dict[str, Any]] = [
    # --- the reading ----------------------------------------------------------
    enum("progress_status", list(PROGRESS_STATUSES), null=False,
         note="how this site is doing against what its CURRENT stage would normally "
              "take. on_track means nothing suggests it is behind. slow means it has "
              "been at this stage longer than the work warrants but is still moving. "
              "stalled means the evidence shows the work has stopped. not_assessable "
              "means you cannot tell -- choose it freely, it is a correct answer"),
    enum("forecast_confidence", ["high", "medium", "low"], null=False,
         note="how much weight the numbers below deserve. low is the right answer "
              "whenever the photographs are few, old, poor, or disagree"),
    enum("limiting_factor", list(LIMITING_FACTORS), null=False,
         note="the single thing most responsible for the estimate you gave"),

    # --- the estimate ---------------------------------------------------------
    # A range and never a point. Both bounds are required together, and
    # `coerce` below enforces low <= high rather than trusting it: a reversed
    # range would read as a valid narrow one.
    #
    # Completion comes first because it is the question being asked. The
    # next-stage figures follow because they are the part that can be checked
    # soonest -- a site is at its next stage or it is not, months before anybody
    # can say whether the completion date held.
    count("days_to_completion_low", null=True, low=0, high=7300,
          note="calendar days from the LAST VISIT until the whole project is finished -- "
               "all remaining stages, not just the next one -- at the optimistic end. "
               "This is the headline answer. Null when you cannot estimate it, which "
               "must be the answer whenever progress_status is not_assessable"),
    count("days_to_completion_high", null=True, low=0, high=7300,
          note="the same figure at the pessimistic end. Must be greater than or equal to "
               "the low figure. Null exactly when the low figure is null. Do not make the "
               "two equal to look precise -- if you are confident, a narrow range says so "
               "honestly"),
    count("days_to_next_stage_low", null=True, low=0, high=3650,
          note="calendar days from the LAST VISIT until this site reaches the NEXT stage "
               "only, at the optimistic end. Null when there is no next stage, or when "
               "you cannot estimate it"),
    count("days_to_next_stage_high", null=True, low=0, high=3650,
          note="the same at the pessimistic end. Null exactly when the low figure is"),
    count("expected_days_this_stage", null=True, low=0, high=3650,
          note="how long the CURRENT stage typically takes, start to finish, for a project "
               "of this size -- ignoring what this particular site has done. This is the "
               "yardstick progress_status was judged against, so it is asked for "
               "separately and can be checked. Null when you have no basis for one"),
    count("expected_days_remaining_work", null=True, low=0, high=7300,
          note="how long ALL the remaining stages typically take for a project of this "
               "size, again ignoring this site's own history. The yardstick behind the "
               "completion figure. Null when you have no basis for one"),

    # --- the working ----------------------------------------------------------
    items("evidence_used", list(EVIDENCE_KINDS), max_items=8,
          note="which of the listed inputs you actually leaned on. Name only what "
               "genuinely moved your answer. An empty list is the honest answer when "
               "you are guessing, and it is expected alongside not_assessable"),
    text("next_stage_works", max_len=180,
         note="what physically happens next on this site, in one or two plain "
              "sentences a site visitor could check against what they see. Null when "
              "there is no next stage or you cannot say"),
    text("completion_note", max_len=250,
         note="what the completion estimate assumes, and the single thing most likely to "
              "break it -- a monsoon, an unfunded finishing stage, a mason working "
              "several sites. One or two sentences. Null when you gave no completion "
              "estimate"),
    text("reason", max_len=400,
         note="2 to 4 sentences saying why, referring to what the photographs showed. "
              "Never null. If you are refusing, this is where you say what would have "
              "let you answer"),
]


PROMPT_HEADER = """You are estimating HOW LONG A CONSTRUCTION PROJECT WILL TAKE TO FINISH, from a written summary of photographs that have already been read. You will not see the photographs. Everything you are given below was recorded from them earlier.

Two things have already been determined for you, and you must not revisit either:

- THE SIZE. How big the project is: a gross built area and a size class, worked out from the footprint the building covers and the number of storeys it will finish with.
- THE CURRENT STAGE. Which of four stages the site has reached: substructure, structure, envelope, finishing. You are also told which stages remain after it.

Both were determined from the photographs by a separate process. Your job starts after them. Do not argue with the stage, do not re-estimate the size, and do not substitute values you think more likely.

What you are asked is what follows from the two: with this much building left to do, at this pace, how many days until it is finished.

How to answer:

- The completion estimate is the headline. It covers EVERY remaining stage, not just the next one. A site at `structure` on a four-storey block still has the envelope and the finishing to go, and both belong in the number.
- Scale with the size. This is the whole reason you are told it. A large project takes longer per stage than a small one, and a taller one repeats work floor by floor: the structural stage on a four-storey building is four floors of the same work, not one. A `large` project's remaining stages should not come back with the same day counts as a `small` one's.
- If the size is `indeterminate`, say so through your confidence and your limiting factor. Do not quietly assume a small project. An unsized project with a wide range is a better answer than a confident number.
- Estimate a RANGE, never a point. Every duration is asked for twice, a low and a high. If you are confident, give a narrow range and it will read as confidence. Making the two numbers equal does not communicate certainty, it communicates that the range was not thought about.
- Count from the LAST VISIT, not from today. You are not told today's date and you must not assume one. Every number you give is days measured forward from the most recent visit in the timeline.
- This site's own completed stages are your best evidence. If it took 85 days over its structural stage, that tells you more about what its envelope will take than any general expectation does. Weigh it above a typical figure, and say so in `evidence_used`.
- Refuse when the evidence is thin. Two blurry photographs three months apart do not support a forecast. `not_assessable`, null durations and a `reason` saying what is missing is a better answer than a number, and it is a common correct answer for this corpus. A wrong duration is worse than no duration, because somebody may plan against it.
- Judge `progress_status` against the CURRENT stage, not against the whole build. A site four weeks into a foundation is not behind because the house is not finished. The question is whether this stage has taken longer than this stage should, at this size.
- A gap in visits is not a delay. Nobody having been to the site for two months tells you about the visit schedule, not about the building. If that is what limits you, say so with `long_gap_since_visit` and lower your confidence -- do not read it as a stall.
- No workers in one photograph is weak evidence; no workers across every recent photograph is strong evidence. Weigh them differently. A single picture taken at lunchtime is not a stalled site.
- Do not calculate anything structural, do not judge whether the work is sound or safe, and do not estimate cost, materials or labour. You are asked about time only.

The fields:

"""

PROMPT_FOOTER = """

Return JSON with exactly these keys, in this order, and nothing else."""


def build_prompt() -> str:
    return PROMPT_HEADER + render_fields(FIELDS) + PROMPT_FOOTER


PROMPT = build_prompt()

RESPONSE_SCHEMA = schema_for(FIELDS)


def validate(answer: Dict[str, Any]) -> List[str]:
    """Complaints about one forecast. Empty means it is well formed."""
    return validate_against(FIELDS, answer)


def coerce(answer: Dict[str, Any]) -> Dict[str, Any]:
    """One raw forecast forced into shape, then made self-consistent.

    Four rules, and each one closes a way for an ill-formed answer to read as a
    well-formed one. They are applied here rather than asked for in the prompt
    for the reason `takeoff_model.coerce` gives: an instruction is followed most
    of the time, and these decide whether a number gets quoted.
    """
    out = coerce_with(FIELDS, answer)

    # 1. A refusal must not carry numbers. `not_assessable` beside "14 to 21
    #    days" is the worst shape available: a reader takes the number and the
    #    refusal is a word next to it.
    if out.get("progress_status") == "not_assessable":
        for name in ("days_to_completion_low", "days_to_completion_high",
                     "days_to_next_stage_low", "days_to_next_stage_high"):
            out[name] = None

    # 2. Half a range is not a range. A low with no high is an unbounded
    #    estimate, and it would render as "14 days" -- the point estimate the
    #    range exists to prevent.
    for low, high in (("days_to_completion_low", "days_to_completion_high"),
                      ("days_to_next_stage_low", "days_to_next_stage_high")):
        if out.get(low) is None or out.get(high) is None:
            out[low] = out[high] = None
            continue
        # 3. A reversed range is a transposition, and it is recoverable --
        #    unlike the take-off's contradictory dimensions, which are reported
        #    rather than corrected, the two numbers here are interchangeable and
        #    the intent is unambiguous.
        if out[high] < out[low]:
            out[low], out[high] = out[high], out[low]

    # 4. Completion cannot come before the next stage. A project finishing
    #    sooner than it reaches its own next stage is arithmetic nobody can act
    #    on. Pushed out rather than discarded: the next-stage figure is the
    #    better-evidenced of the two -- it is the nearer event and the one the
    #    photographs bear on most directly -- so it is the one kept.
    next_high = out.get("days_to_next_stage_high")
    done_low = out.get("days_to_completion_low")
    if next_high is not None and done_low is not None and done_low < next_high:
        out["days_to_completion_low"] = next_high
        if (out.get("days_to_completion_high") or 0) < next_high:
            out["days_to_completion_high"] = next_high

    # 5. The same ordering between the two yardsticks. Remaining work includes
    #    the current stage's tail, so it cannot be shorter than the current
    #    stage's own typical duration.
    stage_days = out.get("expected_days_this_stage")
    remaining_days = out.get("expected_days_remaining_work")
    if (
        stage_days is not None
        and remaining_days is not None
        and remaining_days < stage_days
    ):
        out["expected_days_remaining_work"] = stage_days

    # 6. A completion note with no completion estimate is a note about nothing.
    if out.get("days_to_completion_low") is None:
        out["completion_note"] = None

    if not out.get("reason"):
        out["reason"] = ""
    return out
