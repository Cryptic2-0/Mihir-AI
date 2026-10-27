"""The third layer's questionnaire, and the line between what is asked and what
is already known.

`app/core/image_fields.py` is layer two's questionnaire and it asks only what can
be *seen* -- fifty-five fields, every one an observation, with a standing
instruction never to infer a value to fill a field. This is the other kind of
ask. It is put once per **upload**, after every photograph involved has already
been read and scored, and every field in it is a judgement over evidence that is
already in hand:

    layer 1   the local quality gate -- decode, blur, exposure. Free, at ingest.
    layer 2   the stored vectors -- one cosine per candidate. Paid for at
              ingestion, read back, never re-derived.
    layer 3   this. ONE `generateContent` over the stored questionnaires and the
              match numbers. No photographs are sent.

**Twenty-three fields, and the model answers six of them.** The split is
`ASKED_FIELDS` against `DERIVED_FIELDS` below, and it is the whole economy of
this layer. Seventeen of these answers -- the safety reading, the activity, the
workforce, the quality of each picture, what the structure is -- are properties
of ONE image, and every one of them was already written to `image_scenes` at
ingest. Asking a model to derive them again, per pair, from photographs
re-uploaded per pair, was not a rounding error on the bill: output tokens bill at
8.3x input, so it *was* the bill. `app/core/scene_verdict.py` computes all
seventeen from the stored rows for nothing.

What is left is the only question that genuinely needs evidence from more than
one photograph: is this one reused, and why.

**The construction stage is not answered here any more, and that is the point of
the split.** The rung a site has reached, what the reading rests on, how sure it
is, how many days it has been there and which floor the work is on were all
fields on this row once. They were the weakest answers on it: a rung consolidated
from one upload and one reference, drawn on a screen about fraud where nobody
read it, when `app/core/site_progress.py` already answers the same question from
every photograph of the site with a vote, a confidence and a timeline behind it.
They live on their own screen now -- `GET /progress/dealer` and
`GET /progress/summary`. What stayed is `progress`, and it stayed because it is
not a reading of the building but one of the grounds for review: a site no
further on than the earlier photographs of it is a visit worth checking.

**Why a model decides and not a threshold.** The bands this replaces --
`COMPARISON_SAME_THRESHOLD` at 0.95, place at 0.90, close at 0.75 -- turn one
number into one word, and one number is all they can see. 0.94 between two
photographs taken the same minute at the same metre by the same field user is a
filing duplicate; 0.94 between two photographs three weeks and forty kilometres
apart, filed against two different dealers, is the finding this service exists
for. The threshold answers both with "the same place". Everything that separates
them -- the dates, the distance, the two accounts, the timestamp burned into the
pixels, the rephotograph flag -- was already sitting in the database, unread by
the thing making the decision.

So the number stops being the verdict and becomes evidence. `Comparison.band`
still records what the thresholds would have said, on every row, precisely so
the two can be set against each other: a judge that systematically disagrees
with the arithmetic is a finding about the judge.

**One of the questions in the scope is a refusal.** It asks for automated
quality assessment, safety-compliance detection, general site activity and
workforce recognition -- and structural design or safety calculation of any kind.
The first three are questions about a photograph. The last is not: a load path, a
section capacity or a safety factor needs drawings, specified materials and
dimensions, and no photograph carries any of them. `structural_observations`
therefore asks for what is *visible* -- "columns appear to be reinforced
concrete", "brick infill between frames" -- and `STRUCTURAL_CALCULATION_BASIS`
states in one sentence that no calculation was performed and why. That is the
same refusal `app/core/stage_model.py` makes about completion percentages, for
the same reason: a number that came out of this file would be indistinguishable,
in a report, from one that came from an engineer.

**A few of these answers are grounds for review; the rest explain them.** A
questionnaire this long would put twenty things on a worklist if every field
could raise one, so `FLAG_RULES` below names the ones that can -- the same
photograph filed twice, a site that has not moved on, and a photograph with
nothing in it to read. That table is the only definition: the SQL that narrows
the log to the flagged rows, the counters on the screen and the words in its
verdict column are all generated from it. An answer raising none of them is the
ordinary outcome, and it means nothing here said otherwise -- never that the
visit was sound.

The count is deliberately not written down in prose anywhere: it has already
changed once. **PPE was a fourth and was removed** -- every finding this table
raises says "this record does not describe the visit it is filed against", and a
missing helmet says the opposite, that the visit happened as filed and the site
is unsafe. It is still read and still stored on every row; it simply does not
reach a fraud reviewer's queue, where neither available decision means anything
about a helmet.

**Every name here is prefixed or distinct from the layer-two questionnaire.**
`workers_visible` and not `people_count`, `site_activity` and not
`work_activity`. The two answers travel together -- both
are in the dossier, both are on the record -- and a field that means "what the
picture showed" must never be confused with one that means "what we concluded".
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.core.image_fields import (
    coerce_with,
    count,
    enum,
    items,
    number,
    render_fields,
    schema_for,
    text,
    validate_against,
)
from app.core.scene_verdict import DEALER_READINGS

__all__ = [
    "AREA_READINGS",
    "ASKED",
    "ASKED_FIELDS",
    "ASKED_SCHEMA",
    "DERIVED_FIELDS",
    "FIELDS",
    "FLAG_RULES",
    "FRAUD_VERDICTS",
    "PAIR_VERDICTS",
        "PROGRESS_READINGS",
    "PROMPT_HEADER",
    "RESPONSE_SCHEMA",
    "STRUCTURAL_CALCULATION_BASIS",
    "VERDICT_FIELDS",
    "build_prompt",
    "coerce",
    "flags_for",
    "merge",
    "validate",
    "validate_asked",
]


# The one sentence that stands in for the calculation nobody can make from a
# photograph. Written in code rather than asked of the model, because a refusal
# generated by the thing being refused is not a refusal.
STRUCTURAL_CALCULATION_BASIS = (
    "not performed: a structural design check or safety factor needs the drawings, "
    "the specified materials and the member dimensions, and a photograph carries "
    "none of them. What is reported is what is visible, and nothing is calculated "
    "from it."
)

# The pair vocabulary, and it is deliberately the SAME five words
# `app/core/comparison.VERDICTS` already uses. The Verdict screen's filters, its
# header counts and the `image_comparisons_idx_verdict` index are all written
# against them, and a third layer that invented its own five words would have
# been a migration rather than a decision. `indeterminate` is the one addition
# and it maps onto `not_comparable`.
PAIR_VERDICTS = ("same_photo", "same_place", "close", "different", "indeterminate")

# What the fraud call can be. `no_evidence` and not `clean`: this looks at two
# photographs and their neighbours, and the honest ceiling on that is "nothing
# here says so", never "this visit was genuine".
FRAUD_VERDICTS = ("fraud", "suspected", "no_evidence", "indeterminate")

FRAUD_KINDS = (
    "reused_photograph",
    "photographed_off_a_screen",
    "wrong_place",
    "wrong_time",
    "staged_or_unrelated",
    "several",
    "none",
)

# Whether the building has moved on since the earlier photographs of it. Read off
# the pair and the nearby photographs in the dossier, both of which carry their
# own stage and their own visit date -- so this is a comparison against evidence
# that is already in hand, not an inference about a schedule.
#
# `no_earlier_photograph` is the honest answer for the first picture of a site and
# is emphatically not `no_change`: nothing to compare against is a different state
# from compared and unchanged, and only the second is a finding.
PROGRESS_READINGS = (
    "progressed",
    "no_change",
    "regressed",
    "no_earlier_photograph",
    "not_a_construction_site",
    "indeterminate",
)

# Whether two photographs logged at ONE SPOT are of one place. The inverse of the
# pair verdict, and the same fraud read from the other end: `too_similar` asks
# whether one photograph was filed twice, and this asks whether two photographs
# thirty metres apart on the ground are of the same ground at all. A visit whose
# picture is of somewhere else is as false a record as a picture filed twice.
#
# `not_one_area` is this field's `no_earlier_photograph` and carries the same
# warning: two fixes further apart than a site is wide are not two photographs of
# one spot, so there is nothing here to disagree about, and that is emphatically
# not a finding. `partly_agrees` is the one-signal near miss -- recorded rather
# than discarded, so the floor can be refitted off stored rows instead of a
# second pass over the corpus.
#
# `indeterminate` is last, and the position is load bearing for the reason it is
# in `quality_left`: `_as_enum` falls back to the final member of a non-nullable
# enum, so an answer that omitted this field would otherwise read as a positive
# finding of `disagrees` -- a visit condemned by a missing key.
AREA_READINGS = (
    "agrees",
    "partly_agrees",
    "disagrees",
    "not_one_area",
    "indeterminate",
)


FIELDS: List[Dict[str, Any]] = [
    # **`quality_left`, `quality_right` and `quality_note` were the first three
    # fields here and are gone from this layer entirely** -- not merely unflagged.
    # Whether a photograph is fit to be read is gate 1's question: the front door
    # measures it, refuses what it cannot read, and stores the numbers on
    # `image_intake` (`quality_status`, `quality_reason`, `quality_blur`,
    # `quality_brightness`), with the model's own sharpness answer on
    # `image_scenes.image_quality`. Deriving it a third time onto every comparison
    # gave a pair of columns nothing read and a flag whose work had already been
    # done one layer up.
    #
    # --- 1. are these even the same site --------------------------------------
    #
    # Asked before the stage, because a stage consolidated across two different
    # buildings is not a reading of anything. `site_progress.consolidate` gets
    # this for free by clustering on coordinates; a pair picked by hand on the
    # Side by side screen has no such guarantee.
    enum("same_site", ["same_site", "different_sites", "indeterminate"], null=False,
         note="whether the two photographs show one place. Judge it on what is in them -- "
              "the building, the frontage, the surroundings -- and use the distance and the "
              "dates as support, not as the answer"),

    # --- 2a. the scene, beside the image --------------------------------------
    #
    # The cosine on the row compares two embeddings. This compares the two whole
    # stored questionnaires, field by field -- `scene_match.questionnaire_agreement`
    # -- so a reviewer sees both halves of the comparison, not the vector alone.
    number("scene_agreement", low=0.0, high=1.0, null=True,
           note="the share of questionnaire fields both photographs answered that they answered "
                "alike, 0 to 1. Null when no field was answered on both sides"),
    items("scene_differences", max_len=40, max_items=60,
          note="the questionnaire fields the two photographs answered differently"),

    # --- 2b. against every other photograph on the dealer's account -----------
    #
    # **The dealer's photographs are supposed to look alike**; one that resembles
    # none of them is the finding. Derived, never asked -- see
    # `scene_verdict.derive_dealer_match` for the rule and what it was measured on.
    enum("dealer_match", list(DEALER_READINGS), null=False,
         note="too_different when the closest image match AND the closest scene match among "
              "the dealer's other photographs are both below their bars. no_earlier_photograph "
              "when the dealer has no other photograph on file, which is not a finding"),
    text("dealer_match_note", max_len=300,
         note="the closest image and scene match among the dealer's photographs, and how many "
              "were compared"),
    count("dealer_photos", low=0, high=200, null=True,
          note="how many of the dealer's other photographs were compared"),
    number("dealer_similarity", low=0.0, high=1.0, null=True,
           note="the best cosine against any of the dealer's other photographs"),
    number("dealer_scene_agreement", low=0.0, high=1.0, null=True,
           note="the best questionnaire agreement against any of the dealer's other photographs"),
    # Not scrubbed: the links are this service's own, and an S3 name's timestamp
    # (SELFI_3768-1783433029-...) reads as a phone number to the scrub.
    items("dealer_compared", max_len=400, max_items=5, scrub=False,
          note="the dealer's photos Gemini's building check was shown, newest first, each "
               "'YYYY-MM-DD link'. Empty when it was not asked"),

    # --- 2c. same spot, and yet not the same place ---------------------------
    #
    # A separate answer from `same_site` above, not a restatement of it.
    # `same_site` reads what the two FRAMES show, off the model's own pair call.
    # This reads the CONTRADICTION between the frames and the two FIXES: two
    # photographs logged thirty metres apart that are 41% alike and disagree
    # about what the place is are not two views of one site, and one of them is
    # of somewhere else, filed against a visit that says otherwise.
    #
    # Derived and never asked, for the reason the other twenty-two derived
    # answers are: the metres, the cosine and both questionnaires were all bought
    # before this layer ran, so it costs nothing and the prompt does not grow.
    # `image_fields.py`'s Section G was written for exactly this comparison --
    # "these are what make two photographs of one place on one day agree, which
    # is the signal the fraud check reads when the image vectors are ambiguous"
    # -- and nothing had ever read them that way. See
    # `scene_verdict.derive_area_agreement`, and read it for why the capture
    # conditions are only admissible on a pair filed on ONE date.
    enum("area_agreement", list(AREA_READINGS), null=False,
         note="whether two photographs logged at ONE SPOT are of one place. disagrees means "
              "the two fixes put them within a single site of each other and the pictures do "
              "not support it: they are barely alike AND their questionnaires disagree about "
              "what the place is. It takes two independent signals, never one. not_one_area "
              "when the fixes are further apart than a site is wide, which is not a finding. "
              "indeterminate when there is no fix, no similarity, or no stored reading on one "
              "side"),
    text("area_note", max_len=240,
         note="what the two disagree about, in one sentence a reviewer can check -- the metres "
              "between the fixes, how alike the two stored readings are, and which fields "
              "differ"),

    # --- 3. the pair verdict, which is what the thresholds used to decide ----
    enum("pair", list(PAIR_VERDICTS), null=False,
         note="same_photo means one photograph filed twice -- the same picture, not two "
              "pictures of one thing. same_place is two photographs of one place. close is "
              "alike enough that somebody should look again. different is neither. "
              "indeterminate when there is not enough to say"),
    text("pair_reason", max_len=300,
         note="why that word and not the one either side of it, in a reviewer's terms. "
              "Name the evidence: the two dates, the distance, the accounts, what is in "
              "the pictures. Never null"),

    # --- 4. has it moved on since the earlier pictures of it -----------------
    #
    # **The one stage-shaped answer this row still carries.** The rung itself --
    # which of `stage_model.LADDER` the site has reached, what the reading rests
    # on, how sure it is, how long it has been there and which floor the work is
    # on -- was taken off this questionnaire and is answered on its own screen
    # instead, from every photograph of a site rather than from two: see
    # `GET /progress/dealer` and `app/core/site_progress.py`. A rung consolidated
    # from one upload and one reference was always the weaker of the two answers,
    # and it was drawn on a screen about fraud, where nobody was reading it.
    #
    # This stayed because it is not a reading of the building, it is one of the
    # four grounds for review: a site that is no further on than the earlier
    # photographs of it is a visit worth checking. It reads the two stored
    # questionnaires directly -- `image_fields.construction_stage` on each side --
    # and never a `stage` column of its own, which is why removing that column
    # left this working untouched.
    #
    # Asked immediately after the stage, off the same evidence: the two
    # photographs carry a stage each and a visit date each, and every nearby
    # photograph in the dossier carries its own stage and its own date. So this
    # is a comparison between readings already in hand.
    #
    # It is NOT a delay finding and the prompt says so. There is no expected
    # duration for any stage anywhere in this service -- `stage_model.py` refuses
    # to invent one -- so "no change" means the building looks the same, and what
    # that means about the project is the reader's call.
    enum("progress", list(PROGRESS_READINGS), null=False,
         note="whether the site has moved on since the EARLIER photographs of it -- the "
              "older of the two, and any of the nearby list that show the same place. "
              "no_earlier_photograph when there is nothing earlier to compare against, "
              "which is not the same as no_change. Do NOT judge whether it is late: you "
              "have no schedule and no expected duration for any stage"),
    text("progress_note", max_len=240,
         note="what changed, or what is the same, in one sentence a reviewer can check -- "
              "'the first floor slab is poured where the March photograph showed column "
              "starters', 'the same bare frame as three weeks ago'. Never null"),

    # --- 5. what is visible of the structure. NOT a calculation --------------
    #
    # Kept here, unlike the stage. This says what the building IS -- concrete
    # frame, load-bearing brick, two bays wide -- and not how far through
    # building it anybody has got, so it is not a rung and does not move with
    # them. It is also what `STRUCTURAL_CALCULATION_BASIS` above is a refusal
    # about, and a refusal with nothing left to refuse would be decoration.
    items("structural_observations", max_len=80, max_items=6,
          note="what the structure visibly IS -- 'reinforced concrete frame', 'load-bearing "
               "brick', 'steel portal frame', 'two bays wide'. Observations only. Do NOT "
               "assess adequacy, capacity or safety, and do not calculate anything: you "
               "have no drawings, no material specification and no dimensions"),

    # --- 6. safety compliance -------------------------------------------------
    enum("safety_compliance",
         ["no_gaps_visible", "gaps_visible", "nobody_at_work", "not_visible", "indeterminate"],
         null=False,
         note="whether visible practice departs from ordinary site safety. gaps_visible for "
              "something actually in the picture -- someone at height with no edge "
              "protection, nobody in a helmet where work is going on. nobody_at_work when "
              "there is no work to judge; not_visible when the picture does not show enough"),
    # **PPE is not a field of this layer.** It was `ppe` and `ppe_note` here, and
    # both are gone: this is a FRAUD verdict, and a helmet is not evidence about
    # whether a visit record describes the visit it is filed against. It stopped
    # being a flag first -- see `FLAG_RULES` -- and a column nothing may act on
    # is a column that only invites somebody to act on it.
    #
    # The observation itself is untouched one layer down: `image_fields`
    # `ppe_observed` still reads what is worn, on every photograph, and
    # `safety_compliance` below is derived from THAT rather than from a verdict
    # column. So nothing about site safety was lost -- it simply stopped being
    # part of the fraud judgement.
    items("safety_observations", max_len=80, max_items=6,
          note="each gap or each positive, as a short phrase. Describe practice and never "
               "a person: 'no helmets on the slab', not who was wearing what. Empty when "
               "there is nothing to report"),

    # --- 7. site activity and workforce --------------------------------------
    #
    # Recognition of activity and of a workforce, and emphatically not of
    # people: the layer-two prompt's standing rule -- describe by clothing,
    # posture and activity, identify nobody -- holds here too.
    enum("site_activity",
         ["active_work", "idle", "no_workers", "not_a_site", "indeterminate"], null=False,
         note="what is happening. active_work needs work visibly under way, not merely "
              "people present"),
    count("workers_visible", low=0, high=200, null=True,
          note="how many people appear to be working, across both photographs, counting "
               "one person once. NULL when you cannot tell them apart from bystanders"),
    text("activity_note", max_len=200,
         note="the work under way, and the trades if they are obvious. Identify nobody: "
              "no names, no descriptions of a person beyond what they are doing. "
              "Null when there is no activity to describe"),

    # --- 8. fraud, decided last because it reads everything above ------------
    enum("fraud", list(FRAUD_VERDICTS), null=False,
         note="whether these photographs show a fraudulent visit record. no_evidence means "
              "nothing here says so -- it is NOT a finding that the visit was genuine. "
              "fraud only for something you can point at"),
    number("fraud_confidence", low=0.0, high=1.0, null=False,
           note="how sure you are of that word, 0 to 1"),
    enum("fraud_kind", list(FRAUD_KINDS),
         note="what kind, when there is one. reused_photograph is one picture filed against "
              "more than one visit; wrong_place and wrong_time are a picture that does not "
              "match where or when the visit says it was taken. NULL when fraud is "
              "no_evidence or indeterminate"),
    items("fraud_reasons", max_len=120, max_items=8,
          note="the evidence, each as one short sentence a reviewer could check -- 'the "
               "same picture is filed against dealer 40219 and dealer 33107', 'the "
               "timestamp burned into the first reads 12 March and the visit is dated 4 "
               "August'. Empty when fraud is no_evidence"),

    # --- 9. the whole thing, for a person -----------------------------------
    text("summary", max_len=600,
         note="2 to 4 sentences for a reviewer who will read nothing else: what these two "
              "photographs are, what the site is at, and whether anything is wrong. "
              "Never null"),
]

VERDICT_FIELDS = [spec["name"] for spec in FIELDS]

# The four that decide something, as opposed to describing it. Held apart because
# the record's own indexes are on these and a screen filters by them. `stage` was
# the fifth and is no longer a column here at all -- see the note at the top.
DECISION_FIELDS = ("pair", "fraud", "same_site", "safety_compliance")

RESPONSE_SCHEMA = schema_for(FIELDS)


# --- what the model is actually asked -------------------------------------------
#
# **Six fields, and the sixth is a sentence.** Everything else on a verdict row is
# derived from the stored questionnaires by `app/core/scene_verdict.py`, which is
# free, deterministic, and cannot claim to have seen something that is not on the
# row.
#
# `candidate` is what makes one call answer a whole upload. The model is given the
# upload's readings and a numbered list of candidates, and it names the one that
# drove its verdict -- so fifteen pairs are decided by one answer instead of
# fifteen, and the fourteen it did not name keep the cosine's own band, which is
# the pre-layer-three behaviour and costs nothing.
#
# `reason` replaces four free-text fields and two lists. It is the one thing a
# reviewer reads, it is bounded at 300 characters, and it must point at something
# checkable: a date, a distance, an account number.

ASKED_FIELDS: List[Dict[str, Any]] = [
    count("candidate", low=1, high=200, null=True,
          note="which numbered candidate drove this verdict. NULL when none of them did -- "
               "which is the ordinary outcome and is not a finding that the visit was sound"),
    enum("pair", list(PAIR_VERDICTS), null=False,
         note="how the named candidate stands against the upload. same_photo means one "
              "photograph filed twice -- the same picture, not two pictures of one thing. "
              "A candidate whose people_count, faces_visible_count or primary_person_gender "
              "does not match the upload shows a different person, and a different person is "
              "never the same photograph however alike the two read otherwise -- answer "
              "same_place or close instead, never same_photo, and never reused_photograph. "
              "same_place is two photographs of one place. close is alike enough that "
              "somebody should look again. different is neither. indeterminate when there "
              "is not enough to say. Answer `different` when you named no candidate"),
    enum("fraud", list(FRAUD_VERDICTS), null=False,
         note="whether this upload is a fraudulent visit record. no_evidence means nothing "
              "here says so -- it is NOT a finding that the visit was genuine. fraud only "
              "for something you can point at"),
    number("fraud_confidence", low=0.0, high=1.0, null=False,
           note="how sure you are of that word, 0 to 1"),
    enum("fraud_kind", list(FRAUD_KINDS),
         note="what kind, when there is one. reused_photograph is one picture filed against "
              "more than one visit; wrong_place and wrong_time are a picture that does not "
              "match where or when the visit says it was taken. NULL when fraud is "
              "no_evidence or indeterminate"),
    text("reason", max_len=300,
         note="one sentence a reviewer can go and check. Name the evidence: the candidate "
              "number, a date, a distance in metres, an account number, a thing one of the "
              "questionnaires recorded. Never 'the images appear similar'. Never null"),
]

ASKED = tuple(spec["name"] for spec in ASKED_FIELDS)

ASKED_SCHEMA = schema_for(ASKED_FIELDS)

# The other seventeen, filled from `image_scenes` by `scene_verdict.derive`. Named
# by importing rather than by listing, so a field can only ever be in one half:
# add one to `FIELDS` and forget it in both and the assertion below fails at
# import, which is the cheapest possible time to find out.
from app.core.scene_verdict import DERIVED_FIELDS  # noqa: E402  (cycle-free: stage_model and scene_match only)

# `pair_reason`, `fraud_reasons` and `summary` are written from the model's one
# `reason` and from the derived readings; they are stored columns and stay on the
# row, but nothing asks for them separately.
_WRITTEN_FROM_REASON = ("pair_reason", "fraud_reasons")

_accounted = set(ASKED) | set(DERIVED_FIELDS) | set(_WRITTEN_FROM_REASON)
_unaccounted = [name for name in VERDICT_FIELDS if name not in _accounted]
assert not _unaccounted, (
    f"verdict fields with nowhere to come from: {_unaccounted}. Every field in FIELDS must "
    f"be asked of the model (ASKED_FIELDS), derived from the stored questionnaire "
    f"(scene_verdict.DERIVED_FIELDS), or written from the model's one reason."
)


# --- what puts a row in front of a reviewer -----------------------------------
#
# **Two reasons, and there are no others.** The questionnaire above answers
# twenty-odd things about a pair; exactly two of them are grounds for putting the
# row on somebody's worklist, and this table is the whole list. Everything else on
# the row explains a flag rather than raising one.
#
# It lives here, next to the fields it reads, so there is ONE definition. The SQL
# that filters the table to the flagged rows, the tally behind the screen's
# counters, and the words in the verdict column are all generated from it -- and a
# fifth reason, or a changed threshold for one of these four, is one edit.
#
# Ordered worst-first: a row carrying several flags leads with the one furthest up
# this list, which is the order a reviewer would have put them in.
#
#   `values`  triggers the flag. Anything else in the column does not.
#   `detail`  the field that says why, in the model's own words.
FLAG_RULES = (
    {
        "key": "too_similar",
        "label": "Same photograph",
        "columns": ("pair",),
        # **No longer raised between two photographs of ONE dealer**, unless they
        # are one photograph -- byte-for-byte one file, or one exposure edited,
        # which `near_copy` tells from the pixels. A dealer's visits photograph
        # the same house, and resembling an earlier one is expected;
        # `judgement._spare_same_dealer` takes `same_photo` off such a pair
        # before it reaches this column. What still arrives here is a photograph
        # filed against two accounts, one whose accounts could not be read, and
        # the identical photograph however it was edited.
        "values": ("same_photo",),
        "detail": "pair_reason",
        "reason": "this is one photograph filed twice, not two pictures of one thing",
    },
    {
        "key": "too_different",
        "label": "Unlike the dealer's photos",
        "columns": ("dealer_match",),
        "values": ("too_different",),
        "detail": "dealer_match_note",
        "reason": "the photograph looks like none of the dealer's other photographs, by image "
                  "or by scene",
    },
    # **`not_progressing` was a rule here and is gone (2026-10-14).** A site that
    # has not moved on is not a fraud: it is a site to visit less often. The
    # reading stays -- `progress` and `progress_note` are still on every row --
    # and the count is kept on the Stage detection screen, where a site with no
    # progress over a long stretch is labelled "not on the priority list"; see
    # `app/core/site_priority.py`, whose two numbers are the verdict rule set's
    # settings.
    # **PPE was a rule here and is gone from this layer entirely.** Not merely
    # unflagged: `ppe` and `ppe_note` were fields of the questionnaire and
    # columns of `image_comparisons`, and both were removed with it.
    #
    # Every finding this table raises says "this record does not describe the
    # visit it is filed against". A helmetless crew says the opposite -- the
    # visit happened exactly as filed and the site is unsafe -- so a fraud
    # reviewer's queue, where the only decisions are to approve or uphold a
    # flag, has nothing to do with a helmet. Leaving the column behind after
    # dropping the rule only invited somebody to act on it anyway.
    #
    # The observation is untouched one layer down: `image_fields.ppe_observed`
    # still records what is worn on every photograph, and `safety_compliance`
    # below is derived from THAT. Anything that wants to act on site safety has
    # the reading and can be built on it without going through this table.
    # **`blurry` was a rule here and is gone.** An unreadable upload is refused at
    # the front door -- `app/core/intake_model.py` sends it back before it is ever
    # embedded, compared or judged -- so raising it again on the verdict screen put
    # work on somebody's queue for a defect the first layer had already acted on,
    # and about a photograph nobody could review anyway.
    #
    # `quality_left`, `quality_right` and `quality_note` went with it: the reading
    # lives on `image_intake` and `image_scenes.image_quality`, one layer up.
)

FLAG_KEYS = tuple(rule["key"] for rule in FLAG_RULES)

# Every column any rule reads. Used by the record store to build its filter.
FLAG_COLUMNS = tuple(
    dict.fromkeys(column for rule in FLAG_RULES for column in rule["columns"])
)


def flags_for(answer: Dict[str, Any]) -> List[Dict[str, str]]:
    """Which reasons one judgement raises, worst first.

    Empty is the ordinary outcome and it means nothing on this row said
    otherwise -- which is NOT a finding that the visit was sound. It is the same
    ceiling `no_evidence` carries on the fraud field, for the same reason, and
    the screen has to word it that way.

    Takes a plain mapping rather than a model, so the stored row and a fresh
    answer are read by one function. A field the mapping does not carry -- a row
    saved before these questions were asked -- raises nothing, which is correct:
    absence of an answer is not a finding.
    """
    found: List[Dict[str, str]] = []
    for rule in FLAG_RULES:
        hit = next(
            (
                column
                for column in rule["columns"]
                if str(answer.get(column) or "").strip().lower() in rule["values"]
            ),
            None,
        )
        if hit is None:
            continue
        found.append(
            {
                "key": rule["key"],
                "label": rule["label"],
                "reason": rule["reason"],
                # The model's own sentence about it, when there is one. Never
                # assembled here out of a value and a threshold: a restatement of
                # the field is not a reason for it.
                "detail": str(answer.get(rule["detail"]) or "").strip(),
                # Which photograph. Only ever `first` now -- the upload is the
                # only side any rule reads -- and kept because a row saved
                # before that carries `second`.
                "which": "first" if hit.endswith("_left") else "second" if hit.endswith("_right") else "",
                "value": str(answer.get(hit) or "").strip(),
            }
        )
    return found


PROMPT_HEADER = """You are the third and final layer of a visit-verification pipeline for a steel and construction-materials business in India. Field staff photograph a customer visit; the photograph is checked for quality, embedded, and read against a fixed 55-field questionnaire. All of that has already happened. You are being asked to decide one thing: whether this upload is a reused or fraudulent visit record.

YOU ARE NOT SHOWN ANY PHOTOGRAPHS. You are shown what was read off them. For the upload, and for every numbered candidate, you get the whole 55-field questionnaire -- what the picture is of, the construction stage, the materials, the signage and shop name, the people, the capture conditions, the burned-in timestamp, whether it looked like a photograph of a screen -- and, per candidate, the match numbers: how alike the two vectors are, how far apart the two visit fixes were, how many days apart the two visits were, whether one account and one field user filed both, and whether the two are byte-for-byte the same file. Those readings are the whole of the evidence. Do not write as though you had seen a picture.

The candidates were picked four ways, and each candidate says which ways found it: the account's own recent visits, the account's visits closest in time to this one, the photographs closest to this one on the ground, and the closest matches anywhere in the corpus. A photograph that several of those picked independently is stronger evidence than one only a single way found.

How to answer:

- Judge the whole list and report ONE verdict. Name the candidate number that drove it. If none of them says anything, name no candidate, answer `different` and `no_evidence`.
- The similarity is one number and it is not the answer. Two photographs at 0.94 taken the same minute at the same metre by the same field user are one picture filed twice; the same 0.94 three weeks and forty kilometres apart, on two different accounts, is a reused photograph. Read the number with the dates, the distance and the accounts, never on its own.
- Point at evidence. Your one sentence must be something a reviewer can go and check: a candidate number, a date, a distance in metres, an account number, a value one of the questionnaires recorded. Never "the images appear similar".
- Absence of evidence is not evidence. `no_evidence` means nothing here says fraud. It does not mean the visit was genuine, and you must not write it as though it did.
- A gap is not a finding. Where the evidence says a reading is missing, that is missing evidence and weakens whatever you conclude; it is never itself a reason to suspect anything.
- Do not guess to fill a field. Where a field allows null, null is the answer when the evidence does not reach it.
- Identify nobody. Do not describe anyone's appearance and do not repeat a phone number or a GST number anywhere in your answer.

The fields:

"""

PROMPT_FOOTER = """

Return JSON with exactly these keys, in this order, and nothing else."""


def build_prompt() -> str:
    """The layer-three ask, over `ASKED_FIELDS` only.

    Rendering `FIELDS` here would put the eighteen derived answers back in front
    of the model -- which is what this layer stopped doing, and what the prompt
    is now a third of the size for.
    """
    return PROMPT_HEADER + render_fields(ASKED_FIELDS) + PROMPT_FOOTER


PROMPT = build_prompt()


def validate(answer: Dict[str, Any]) -> List[str]:
    """Complaints about one whole verdict row. Empty means it is well formed."""
    return validate_against(FIELDS, answer)


def validate_asked(answer: Dict[str, Any]) -> List[str]:
    """Complaints about what the MODEL returned, over the six it was asked.

    Held apart from `validate` because the two are asked of different things: a
    derived field being off-enum is a bug in `scene_verdict`, and an asked field
    being off-enum is the model ignoring its schema. Reporting both as one number
    would hide the first inside the second.
    """
    return validate_against(ASKED_FIELDS, answer)


def clip_reason(text: Any, limit: int) -> str:
    """`text` within `limit` characters, cut where a reader can see it was cut.

    A plain slice cut job 75's reason at "2026-10-". This cuts after the last
    sentence end (". ") that fits, else at the last space, and ends with an
    ellipsis whenever it cut anything. A sentence end that would keep less than
    half the room is not taken ("Candidate no. 3 shows" is not a sentence); the
    cut is then at a word.
    """
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    head = text[: max(0, limit - 1)]
    stop = head.rfind(". ")
    if stop > 0 and stop + 1 >= limit // 2:
        return head[: stop + 1] + " …"
    space = head.rfind(" ")
    if space > 0:
        return head[:space].rstrip() + "…"
    return head + "…"


# How long one `fraud_reasons` entry may be, off its declaration above. The reason
# it is written from may be longer, so `merge` clips it rather than leaving
# `coerce` to slice it mid-word ("Candidate 1 is 20.2 metr", stage, 2026-10-26).
_REASON_ITEM_MAX = next(spec["max_len"] for spec in FIELDS if spec["name"] == "fraud_reasons")


def merge(asked: Dict[str, Any], derived: Dict[str, Any]) -> Dict[str, Any]:
    """The model's six and the stored seventeen, as one verdict row.

    Three of them are written here rather than by either half:

      * `pair_reason` and `fraud_reasons` are the model's one sentence. They are
        separate columns because the record and the screen were built that way,
        and a second sentence bought to fill the second column would be paying
        twice to say one thing.
      * `summary` comes from `scene_verdict.derive`, which was handed the same
        sentence and assembled the paragraph around it.

    `fraud_reasons` is a list because the column is, and it is empty rather than
    `[""]` when there is no reason -- an empty list means nothing was said, and a
    list holding an empty string would render as a bullet with nothing in it.
    """
    reason = str(asked.get("reason") or "").strip()
    row: Dict[str, Any] = dict(derived)
    row.update({name: asked.get(name) for name in ASKED if name != "reason"})
    row["pair_reason"] = reason
    row["fraud_reasons"] = [clip_reason(reason, _REASON_ITEM_MAX)] if reason and row.get(
        "fraud") not in ("no_evidence", "indeterminate") else []
    return coerce(row)


def coerce(answer: Dict[str, Any]) -> Dict[str, Any]:
    """One raw judgement forced into the declared shape.

    The same guard `image_fields.coerce` is, and needed for the same reason: an
    off-enum `fraud` value reaching the record is a row the Verdict screen's
    filter silently never matches, and a null in `pair` is a row with no verdict
    at all sitting in a column the index is on.
    """
    out = coerce_with(FIELDS, answer)
    # Two consistency rules, applied after coercion rather than asked for in the
    # prompt, because an instruction is followed most of the time and this is
    # read by a filter.
    #
    # A kind of fraud on a row that found none is the commonest way the two
    # fields disagree, and it is the one that would put a row in front of a
    # reviewer for nothing.
    if out.get("fraud") in ("no_evidence", "indeterminate"):
        out["fraud_kind"] = None
    elif out.get("fraud_kind") == "none":
        out["fraud_kind"] = None
    # There used to be a rule here forcing `progress` to `not_a_construction_site`
    # whenever `stage` was, and it is gone with that column. It was always
    # redundant: `scene_verdict.derive_progress` reaches the same reading off the
    # same two questionnaires, before this function ever sees the row.
    #
    # A PPE note on a reading that saw nobody at work, or could not see, is a
    # sentence about nothing -- and it is one of the four flags, so a stray note
    # under it reads as evidence for a finding that was never made.
    return out
