"""The questionnaire the vision probe asks of every ingested image.

This is `docs/image_fields.md` as code. Every field below was **observed in the
corpus** -- 979 free-form descriptions of a random 1,000-image sample -- not
invented, and the spec doc records how often each one showed up.

The old probe asked eight construction-site questions. Fewer than half the
images in this corpus are construction sites: 29% are dealer shopfronts, 19%
are indoor/office, 14% are roads, 14% are documents or screens. A schema built
only for sites has nothing to say about 60% of what field staff actually
photograph, and "Other / Unknown" is not evidence anyone can act on.

Three ways a field says "nothing here", and the difference is the point:

  * A presence boolean (`steel_visible`, `watermark_present`) is **never null**.
    Its whole job is to separate absent from unstated. A nullable boolean
    reintroduces the presence bias this questionnaire exists to remove.
  * A list (`materials_present`, `brands_visible`) comes back **empty**, not
    null. An empty list is an answer: nothing of that kind is in the picture.
  * A detail field that depends on another (`construction_stage` when nothing
    is under construction) comes back **null**. Not applicable is not false.

FIELDS is the single source of truth. The response schema, the prompt's field
list, the CSV header and the scene text are all generated from it, so they
cannot drift apart. `scripts/extract_fields.py` reads the same list, which is
why a row produced by the batch script and a row produced by the live API are
the same row.

**The machinery is generic; only `FIELDS` is about images.** `schema_for`,
`render_fields`, `validate_against` and `coerce_with` all take a field list, and
the four functions named after this questionnaire are one-line wrappers that pass
`FIELDS` to them. That is what `app/core/verdict_model.py` -- the third layer's
own questionnaire -- is built on: a second structured ask against the same model
has exactly the same failure modes (off-enum strings, a null in a boolean, an
array that repeats until the token cap) and they are worth solving once.
"""
import json
import re
from typing import Any, Dict, List, Optional

# Lists flatten for the spreadsheet with a semicolon, not a comma: model values
# contain commas ("excavator, tracked") and splitting a re-read row on "," would
# turn one item into two. Same separator app/core/scene_record.py already uses.
LIST_SEPARATOR = "; "

# Observed live: a model degenerated into a repeat loop and returned 700+ array
# entries of its own reasoning. Unbounded, all of that lands in the vector's
# metadata. Measured across 145 real answers, the most brands ever read off one
# image was 4, so six is the observed maximum plus headroom, not a guess.
MAX_LIST_ITEMS = 6


# --- field constructors ------------------------------------------------------
#
# kind:
#   "enum"    closed string enum
#   "bool"    true/false, never null
#   "int"     integer
#   "number"  a real number, optionally clamped to [low, high]
#   "text"    free string, verbatim transcription only
#   "list"    array of enum (when `values` given) or of free strings
# null: True  -> nullable; the model must emit null when the field does not apply
#       False -> the model must commit to a value


def enum(name, values, *, null=True, note=""):
    return {"name": name, "kind": "enum", "values": values, "null": null, "note": note}


def flag(name, *, note=""):
    return {"name": name, "kind": "bool", "values": None, "null": False, "note": note}


def count(name, *, null=False, low=0, high=None, note=""):
    """A whole number, clamped to [low, high].

    `low` defaults to 0 because every count in this questionnaire is one -- you
    cannot see minus two people -- and clamping is what stops a stray negative
    reading as a real tally. It is a parameter because not every integer is a
    count: a basement is floor -1, and `max(0, ...)` would file it as the
    ground floor.
    """
    return {"name": name, "kind": "int", "values": None, "null": null,
            "low": low, "high": high, "note": note}


def number(name, *, low=None, high=None, null=False, note=""):
    """A real number, clamped rather than rejected when it lands outside.

    The third layer's confidences are these. Clamped and not refused because a
    model answering 1.2 for a 0-to-1 confidence has said "as sure as it gets",
    and discarding the field over the arithmetic loses that.
    """
    return {"name": name, "kind": "number", "values": None, "null": null,
            "low": low, "high": high, "note": note}


def text(name, *, max_len, note=""):
    """A free string, with a ceiling.

    `max_len` is not a formatting preference. Greedy decoding at temperature 0
    with an unbounded STRING field is exactly the condition for a repetition
    loop, and one was observed live: a brand read off a signboard repeated until
    the output cap, six times in the first 94 images. The bound is structural.
    """
    return {"name": name, "kind": "text", "values": None, "null": True,
            "max_len": max_len, "note": note}


def items(name, values=None, *, max_len=None, max_items=None, note="", scrub=True):
    """A list of strings. Free text is scrubbed of phone and GST numbers; `scrub=False`
    is for a list the service writes itself -- photo links, whose timestamps read
    as phone numbers -- and never for anything a model wrote."""
    return {"name": name, "kind": "list", "values": values, "null": False,
            "max_len": max_len, "max_items": max_items, "note": note, "scrub": scrub}


def objects(name, fields, *, max_items=8, note=""):
    """A bounded array of objects, each one its own little field list.

    The one shape a flat questionnaire cannot express, and a room schedule needs
    it: "Bedroom 1, 12 by 10, feet, read off a dimension string" is four values
    that only mean anything together. Flattening them into parallel lists, or
    into one string per room for the caller to split, puts the join back on
    every consumer and loses it the first time a room name contains the
    separator.

    `max_items` is not optional and defaults low for the same reason
    `MAX_LIST_ITEMS` exists: an array of objects is the richest possible ground
    for a repetition loop, because every repeat is schema-legal and the token
    cost per repeat is high enough to hit the cap quickly.

    Never nullable. An empty array is the answer when there is no schedule to
    read, exactly as it is for `items`.
    """
    return {"name": name, "kind": "objects", "values": None, "null": False,
            "fields": fields, "max_items": max_items, "note": note}


# The construction-stage vocabulary, named once because TWO fields ask it:
# `construction_stage` for the building as a whole and `floor_stages[].stage` per
# floor. They have to be the same closed set -- a per-floor rung the whole-building
# field cannot express would be unorderable and uncountable.
#
# Deliberately a literal here and NOT imported from `app/core/stage_model.py`,
# even though it is that module's `LADDER + OFF_LADDER`. The two lists are
# independent on purpose: `tests/test_stage_model.py` asserts they agree, and that
# assertion stops checking anything the moment one is derived from the other. A
# rung added there and forgotten here is exactly what it exists to catch.
CONSTRUCTION_STAGES = (
    "not_started", "excavation_foundation", "plinth", "structural_frame",
    # `slab_cast`, NOT `roof_slab`, and the rename is the whole point rather than
    # tidying. A slab cast over the second floor of a planned G+3 and a slab that
    # IS the roof are the same photograph -- the distinction is positional, not
    # visual, and no amount of prompt would let a model see it. Asking it to
    # anyway produced a rung that was wrong on every building still going up.
    #
    # So this field now records only what is in the frame: a slab being formed,
    # reinforced or cast. Whether that slab is the ROOF is arithmetic done later,
    # against the CRM's planned floor count -- see `app/core/floor_stage.py`.
    "slab_cast", "plaster_finishing", "complete", "renovation", "indeterminate",
)

SUBJECTS = [
    "construction_site", "dealer_shop_exterior", "dealer_shop_interior",
    "material_stock", "office_indoor", "office_outdoor", "person_only",
    "document_or_screen", "road_or_street", "vehicle", "farmland",
    "other", "unusable",
]

# --- the stage definitions, which are editable at runtime ------------------
#
# Lifted out of the field below into a name of its own, because it is the one
# piece of this questionnaire a person can now rewrite without a deploy -- see
# `app/core/stage_prompt.py`. Two thousand characters decide whether a pile of
# earth reads as `excavation_foundation` or `plinth`, which makes this the
# highest-leverage prose in the service.
#
# **This is the default and the fallback, and it stays the authority.** An empty
# `stage_prompt_versions` table means the service runs on exactly this wording,
# and a record database that cannot be reached falls back to it silently. What a
# publish can change is the prose; the rung NAMES come from
# `CONSTRUCTION_STAGES` above and no override can touch them.
DEFAULT_STAGE_NOTE = 'how far the building work has got. Judge it by what is in the frame, and where two rungs could both apply, the LATER one is the one whose work has actually started.\nnot_started: a cleared, levelled or marked-out plot with no work in it. Pegs, string lines or a boundary wall alone are still not_started.\nexcavation_foundation: everything BELOW ground level -- pits or trenches dug, a plain-concrete levelling bed poured, footing reinforcement tied, column starter bars standing up out of footings. The defining sight is that you are looking down into the work.\nplinth: the base course at or just above ground level -- the concrete band tying the columns together at the bottom, the backfilled and levelled platform, the damp-proof layer on top of it. The defining sight is a flat platform at your feet with nothing yet rising off it.\nstructural_frame: the load path going up -- columns cast or being cast, beams spanning between them, or load-bearing walls being raised to carry a floor above. Vertical work in progress, with no slab over it yet at this level.\nslab_cast: a slab at this level being formed, reinforced or poured -- shuttering and props underneath it, a deck of reinforcement laid out, a fresh pour, or roof sheeting going on. A slab still standing on its props is STILL this rung: forms stay up for one to two weeks after the pour. Record it whether or not you think the building continues above -- whether this slab is the roof is not something a photograph can show, and is not being asked here.\nplaster_finishing: the building is closed in and the work is no longer structural -- brick or block infill between the columns, plaster or render going on, flooring, painting, doors, windows, fittings.\ncomplete: finished and in use, with no work outstanding.\nrenovation: work on a building that already stands, which is not a point on this sequence.\nindeterminate: work is visible and you genuinely cannot tell which of these it is. null when construction_present is false'


def stage_note() -> str:
    """The stage definitions in force: the published override, or the default.

    Read per call rather than at import, which is what lets a publish take
    effect on the next photograph instead of the next deploy. Both `build_prompt`
    and `build_schema` go through here, so the prose in the prompt and the
    `description` on the response schema cannot disagree about what a rung means.

    Never raises. The import is local because `stage_prompt` reads the record
    database and this module is imported by things that must load without one.
    """
    try:
        # The stage rows, rendered: each definition lives on the stage it describes,
        # so this cannot disagree with the list of stages the enum is built from.
        from app.core.stage_ladder import live_body

        rendered = live_body()
        if rendered:
            return rendered
        from app.core.stage_prompt import get_stage_prompt_store

        return get_stage_prompt_store().active_body() or DEFAULT_STAGE_NOTE
    except Exception:  # noqa: BLE001 -- an override must never fail a read
        return DEFAULT_STAGE_NOTE


FIELDS: List[Dict[str, Any]] = [
    # --- B. what the picture is ---------------------------------------------
    enum("primary_subject", SUBJECTS, null=False,
         note="the single best description of what this photograph is of. "
              "office_indoor is inside an office; office_outdoor is an office "
              "building or its frontage seen from outside"),
    enum("secondary_subject", SUBJECTS,
         note="a second subject genuinely present; null if there is only one"),
    # `indeterminate` is not decoration. Measured across 145 answers: on all 5
    # images the model itself called `unusable` -- black, very_blurry,
    # image_usable false -- it answered `indoor`, every time, because the field
    # forced a commitment and there was nothing to see. A field with no way to
    # say "cannot tell" does not get honest silence, it gets an invented value.
    enum("setting", ["outdoor", "indoor", "covered_outdoor", "indeterminate"], null=False),
    enum("locale", ["urban", "semi_urban", "rural", "indeterminate"], null=False),
    enum("subject_confidence", ["high", "medium", "low"], null=False,
         note="how sure you are of primary_subject"),

    # --- C. construction state ----------------------------------------------
    flag("construction_present", note="any building work, finished or not, visible"),
    # The seven rungs are `app/core/stage_model.LADDER`, in that order, and the
    # rest are its `OFF_LADDER`. The note spells each rung out because the words
    # alone do not separate them: `plinth` and `excavation_foundation` are both
    # "below the floor" to a model reading a pile of earth, and `slab_cast` and
    # `plaster_finishing` both show a building with walls up.
    #
    # **The definitions below are not invented, and the discriminators are the
    # point.** Each rung is worded around what is VISIBLE in one photograph
    # rather than around what is structurally true, because the model has one
    # frame and no site diary. Sources, all read 2026-09-03:
    #
    #   sequence, and the RCC order columns -> beams -> slab
    #     https://arsgroup.in/blog/house-construction-process-in-india.html
    #     https://housewise.in/blog/house-construction-process-india/
    #     https://www.moit.gov.bt/wp-content/uploads/2019/02/
    #       Guideline-for-Construction-of-RCC-building.pdf
    #   plinth beam as the RCC band tying the columns at ground level, and the
    #   DPC laid on top of it -- the pair that separates `plinth` from the
    #   foundation below it (IS 456:2000; IS 3067:1988 for damp-proofing)
    #     https://www.bricknbolt.com/blogs-and-articles/construction-guide/
    #       plinth-beam-designs
    #     https://www.bangurcement.com/blog/
    #       damp-proof-course-building-foundation-retaining-wall
    #   shuttering and de-shuttering, IS 456:2000 clause 11.3.1 -- soffit forms
    #   at 7 days, props to 14 days on spans over 4.5 m
    #     https://www.ultratechcement.com/for-homebuilders/
    #       home-building-explained-single/descriptive-articles/
    #       understanding-deshuttering
    #     https://civilplanets.com/deshuttering-time/
    #   roof slab versus intermediate floor slab -- a POSITIONAL distinction and
    #   not a visual one, which is why this field no longer asks for it
    #     https://ibmct.bmtpc.org/roofing.html
    #
    # The de-shuttering periods are the reason `slab_cast` explicitly covers a
    # slab still standing on props. Forms and props stay up for 7 to 14 days
    # after the pour, so a propped soffit is the COMMONEST photograph of this
    # rung -- and read as "walls up, ceiling on" it looks like finishing, which
    # is two rungs further on. `formwork_present` is asked separately and
    # corroborates it.
    enum("construction_stage",
         list(CONSTRUCTION_STAGES),
         # The seed note only: `_live_fields` swaps in the live one on every read,
         # so importing this module never has to reach the database for it.
         note=DEFAULT_STAGE_NOTE),
    count("storeys_visible", null=True,
          note="storeys you can actually count; null if not countable"),

    # --- C1. the same question, floor by floor -------------------------------
    #
    # `construction_stage` above is ONE rung for the whole building, and on a
    # multi-storey site that is a lossy summary of the thing people actually want
    # to know. A four-storey frame with the ground floor plastered, the first two
    # framed and the fourth being cast is at four different rungs at once, and any
    # single answer to it is either the earliest (which reads as a stalled site)
    # or the latest (which reads as a nearly finished one).
    #
    # So this asks per floor, and `app/core/floor_stage.py` resolves the array
    # into the headline a reader wants: the topmost floor with work outstanding,
    # against the floor count the CRM recorded when the IHB was created. The rule
    # that makes it work is that a COMPLETED lower floor is dropped when a higher
    # floor is still going -- a finished ground floor under an active third floor
    # says nothing about where the site is.
    #
    # **Additive, and `construction_stage` is untouched.** Every image already
    # ingested carries that field and nothing carries this one, so a null-safe
    # fallback to the whole-building rung is the ordinary path and not a
    # degradation. An empty array is the honest answer for a close-up, a
    # shopfront, or any frame where the floors cannot be told apart.
    #
    # `floor_index` is a count from the ground and NOT a storey tally:
    # `storeys_visible` above says how tall the building is, this says which floor
    # a piece of work is on, and the two disagree the moment a photograph is taken
    # from the road. Negative is allowed for a basement, which is why the low
    # bound is -3 rather than `count`'s default 0 -- filing a basement as the
    # ground floor would put below-ground work on top of the building.
    objects("floor_stages", [
        count("floor_index", null=False, low=-3, high=20,
              note="which floor this row is about. 0 is the ground floor, 1 the floor above "
                   "it, -1 a basement. Count from the ground, never from the top"),
        enum("stage", list(CONSTRUCTION_STAGES), null=False,
             note="the rung THIS floor is at, from the same list as construction_stage"),
        flag("work_complete",
             note="true only when this floor looks finished and has no work outstanding on "
                  "it -- plastered, floored, fitted out. A cast slab with bare walls above "
                  "it is not complete"),
        text("evidence", max_len=80,
             note="what is visible that puts this floor at that rung, in a few words -- "
                  "'shuttering under the slab', 'plaster on the north face'. Null if you "
                  "cannot point at anything"),
    ], max_items=8,
       note="one entry per floor you can ACTUALLY SEE separately, ground floor first. Do not "
            "invent a floor you cannot see, do not repeat one floor, and do not pad the list "
            "up to the building's height -- an empty list is correct when the floors cannot "
            "be told apart in this photograph, which is the common case for a close-up. "
            "Empty when construction_present is false"),

    # --- C2. how big the project is ------------------------------------------
    # The scope, and it is a SIZE. `construction_stage` above says how far the
    # work has got; these say how much building there is to get through. Both
    # are needed before anyone can be asked how long it will take -- a site at
    # the structural stage is three weeks from the next one if it is a single
    # room and five months if it is four floors over a large footprint.
    #
    # Two fields, and they multiply. `app/core/scope_model.py` turns the band
    # and the storey count into a gross area and buckets it, which is why they
    # are asked as a band and a count rather than as a size: an arithmetic
    # answer can be checked, and a model saying "large" cannot.
    enum("footprint_band",
         ["under_500_sqft", "500_1500_sqft", "1500_4000_sqft", "over_4000_sqft",
          "indeterminate"],
         note="the ground-floor area the building covers, as a band, judged against "
              "things of known size in the frame -- a doorway, a person, a standard "
              "brick. A band, never a number. indeterminate when you cannot see enough "
              "of the building to judge it, which is the common case for a close-up. "
              "null when construction_present is false"),
    # Distinct from `storeys_visible` above, which is what you can count today.
    # This is what the finished building is evidently going to be: column
    # starter bars left standing above the top slab, a stair rising past the
    # last floor. Those are visible facts about the intended height, and they
    # are the difference between a house that is nearly done and one that is a
    # quarter done.
    count("storeys_planned", null=True, low=0, high=60,
          note="how many storeys the finished building will evidently have, which can be "
               "MORE than storeys_visible: column starter bars projecting above the top "
               "slab or a staircase rising past the last floor are evidence of another "
               "floor to come. Null when there is no such evidence -- do not simply "
               "repeat storeys_visible"),
    # Not scope -- it says nothing about how big the building is. Asked here
    # because reading the STAGE needs it: in a load-bearing house the slab lands
    # on finished walls and closing the building in is what casting it does, and
    # in an RCC frame the same slab is cast WITH the skeleton and is the
    # structural work itself. That one swap is the only thing this field decides.
    # See app/core/scope_model.py.
    enum("structural_system",
         ["load_bearing_masonry", "rcc_frame", "steel_frame", "indeterminate"],
         note="what carries the load. rcc_frame means concrete columns and beams with "
              "the walls filling in between them; load_bearing_masonry means the walls "
              "themselves carry the roof and there are no frames. Answer indeterminate "
              "unless you can actually see which -- this decides how the stage is read. "
              "null when construction_present is false"),

    flag("scaffolding_present"),
    flag("formwork_present", note="shuttering or centring for concrete"),
    items("equipment_present",
          ["mixer", "crane", "excavator_jcb", "ladder", "generator", "hand_tools", "other"],
          note="machinery physically present; empty list when none is visible"),
    enum("work_activity", ["active_work", "idle", "no_workers", "indeterminate"],
         note="null when construction_present is false"),

    # --- D. materials --------------------------------------------------------
    # Measured defect this wording fixes: on a picture of a man at a desk under
    # JK Cement wall posters, two of three models answered cement_bags_visible
    # true and put cement_bags in materials_present. There were no bags. An
    # advertisement for a material is not the material, and for a dealer-visit
    # corpus -- where nearly every wall carries a brand poster -- the confusion
    # is systematic, not occasional.
    items("materials_present",
          ["tmt_bars_rods", "steel_sections", "steel_coils", "wire_mesh", "roofing_sheets",
           "cement_bags", "bricks", "blocks", "sand", "aggregate_gravel", "tiles",
           "pipes", "timber", "paint", "hardware"],
          note="physical material actually present as stock or in use. A poster, banner, "
               "hoarding or painted advertisement for a material is NOT the material. "
               "Empty list when none"),
    flag("steel_visible", note="physical steel, not a steel brand's advertising"),
    enum("steel_form",
         ["tmt_bars", "coils", "sections_angles", "wire_mesh", "sheets", "mixed", "indeterminate"],
         note="null when steel_visible is false"),
    enum("steel_quantity_band",
         ["few_pieces", "one_bundle", "several_bundles", "large_stock", "indeterminate"],
         note="null when steel_visible is false; a band, never a count"),
    flag("cement_bags_visible", note="actual bags. A cement advertisement is not a bag"),
    enum("cement_bag_band", ["1_10", "11_50", "51_200", "over_200", "indeterminate"],
         note="null when cement_bags_visible is false"),
    flag("bricks_visible"),
    flag("sand_or_aggregate_visible"),

    # --- E. signage, text, brands -------------------------------------------
    flag("text_present", note="any writing at all, legible or not"),
    flag("signboard_present",
         note="a board, hoarding, banner or painted shop sign, indoors or out"),
    # The one field that can carry a real business's identifiers off this
    # pipeline and into a flat file. The spec's stated default is flag-only for
    # phone and GST, so the transcription has to honour it too -- otherwise the
    # rule is enforced on two dedicated booleans and defeated by the free-text
    # field sitting next to them. Belt and braces: scrub() below strips them
    # again after the answer comes back.
    text("signboard_text", max_len=200,
         note="transcribe the wording exactly, but leave OUT any phone number or GST "
              "number -- write [phone] or [gst] in their place. Null if none or unreadable"),
    text("shop_name_text", max_len=60, note="the business name as written; null if not written"),
    enum("text_language",
         ["english", "hindi", "bengali", "telugu", "odia", "tamil", "marathi",
          "gujarati", "other", "mixed"],
         note="null when text_present is false"),
    enum("text_legibility", ["legible", "partial", "illegible"],
         note="null when text_present is false"),
    items("brands_visible", max_len=40,
          note="company or brand names you can actually read, verbatim. Never write a brand "
               "you cannot literally read in the image. Empty list when none"),
    flag("own_brand_visible", note="Shyam Steel specifically, anywhere in the image"),
    flag("competitor_brand_visible",
         note="any other steel or cement brand: Tata, JSW, Jindal, SAIL, Kamdhenu, "
              "UltraTech, ACC, Ambuja, Dalmia, Ramco, Birla, Bangur, Nuvoco, Prism, "
              "Panther, Shyam Century, JK"),
    flag("gst_number_visible", note="presence only -- do NOT transcribe it"),
    flag("phone_number_visible",
         note="presence only -- do NOT transcribe it. A toll-free number counts"),

    # --- F. people -----------------------------------------------------------
    count("people_count", note="0 if nobody is in the picture"),
    flag("is_selfie", note="held at arm's length, front camera, subject facing the lens"),
    count("faces_visible_count", note="faces you can see, not people you infer"),
    enum("people_activity",
         ["working", "posing_for_camera", "standing_idle", "sitting", "walking", "indeterminate"],
         note="null when people_count is 0"),
    items("ppe_observed", ["helmet", "hi_vis_vest", "gloves", "boots", "mask"],
          note="empty list when nobody is wearing any"),
    enum("primary_person_gender", ["male", "female", "indeterminate"],
         note="apparent presentation of the most prominent person; null when people_count is 0"),

    # --- G. capture conditions ----------------------------------------------
    # These are what make two photographs of one place on one day agree, which
    # is the signal the fraud check reads when the image vectors are ambiguous.
    enum("lighting_condition",
         ["daylight_bright", "daylight_overcast", "indoor_natural", "indoor_artificial",
          "dusk_dawn", "night_artificial", "dark"], null=False),
    enum("time_of_day_estimate",
         ["morning", "midday", "afternoon", "evening", "night", "indeterminate"], null=False,
         note="from light and shadow direction only"),
    enum("sky_condition", ["clear", "partly_cloudy", "overcast", "hazy", "not_visible"], null=False),
    enum("weather_signs", ["dry", "wet_or_rain", "fog", "dusty", "indeterminate"], null=False),
    enum("ground_surface",
         ["concrete", "tiled", "soil_earth", "mud", "gravel", "asphalt", "grass",
          "sand", "indoor_floor", "not_visible"], null=False),
    flag("vegetation_present"),
    flag("shadows_visible"),

    # --- H. technical and tamper signals ------------------------------------
    # The fraud payload. `timestamp_overlay_text` is the highest-value single
    # field here: it can be compared against the visit record's own timestamp,
    # and a disagreement is evidence no image vector can produce.
    enum("image_orientation",
         ["portrait", "landscape", "rotated_90cw", "rotated_90ccw", "upside_down", "tilted"],
         null=False),
    enum("image_quality", ["sharp", "slightly_soft", "blurry", "very_blurry"], null=False),
    enum("exposure", ["normal", "overexposed", "underexposed", "backlit"], null=False),
    flag("image_usable", note="false only when there is genuinely nothing to judge"),
    flag("watermark_present"),
    text("watermark_text", max_len=60, note="null when watermark_present is false"),
    flag("timestamp_overlay_present", note="a date or time burned into the pixels"),
    text("timestamp_overlay_text", max_len=40,
         note="transcribe the overlay exactly as printed; null when there is none"),
    flag("rephotograph_suspected",
         note="this is a photograph of a screen, a monitor or another printed photograph"),
    flag("mirrored_text_present", note="text reversed left-to-right, the front-camera artefact"),

    # --- I. prose -------------------------------------------------------------
    text("description", max_len=450, note="2 to 4 sentences of plain prose; never null"),
]

MODEL_FIELDS = [f["name"] for f in FIELDS]
FIELD_BY_NAME = {f["name"]: f for f in FIELDS}
LIST_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "list"]
INT_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "int"]
BOOL_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "bool"]
TEXT_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "text"]
ENUM_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "enum"]
# The bounded arrays of objects. Named because they are the one kind a delimited
# cell cannot carry -- `"; ".join` over a list of dicts writes Python reprs -- so
# every store that persists this questionnaire has to special-case them as JSON.
# See `app/core/scene_record.OBJECT_COLUMNS`.
OBJECT_FIELDS = [f["name"] for f in FIELDS if f["kind"] == "objects"]


# --- schema and prompt, both generated from FIELDS ---------------------------


def schema_for(fields: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The responseSchema for one field list. Every field is required.

    `required` is what forces the key onto every answer -- that is the whole
    mechanism for killing presence bias. `nullable` is what lets a field that
    does not apply say so explicitly instead of going missing.
    """
    names = [spec["name"] for spec in fields]
    properties: Dict[str, Any] = {}
    for spec in fields:
        kind = spec["kind"]
        if kind == "enum":
            node: Dict[str, Any] = {"type": "STRING", "enum": list(spec["values"])}
        elif kind == "bool":
            node = {"type": "BOOLEAN"}
        elif kind == "int":
            node = {"type": "INTEGER"}
        elif kind == "number":
            node = {"type": "NUMBER"}
        elif kind == "list":
            item: Dict[str, Any] = {"type": "STRING"}
            if spec["values"]:
                item["enum"] = list(spec["values"])
            elif spec.get("max_len"):
                item["maxLength"] = spec["max_len"]
            # `maxItems` matters as much as the per-item bound, and its absence
            # was the actual hole. A repetition loop inside an array emits
            # schema-legal output at every step -- "SISCON TMT" as item after
            # item, or "bricks" repeated, since duplicates are valid JSON and
            # every item is in the allowed set -- so nothing but the token cap
            # ever stopped it. Bounding the strings closed six doors and left
            # this one open, which is why maxLength alone recovered 3 of 5.
            node = {"type": "ARRAY", "items": item,
                    "maxItems": spec.get("max_items") or MAX_LIST_ITEMS}
        elif kind == "objects":
            # The nested object is this same function over the sub-list, so a
            # room's own fields get the same `required` and `propertyOrdering`
            # treatment the top level gets -- which is what stops a schedule
            # entry from silently omitting the dimension it was asked for.
            node = {"type": "ARRAY", "items": schema_for(spec["fields"]),
                    "maxItems": spec.get("max_items") or MAX_LIST_ITEMS}
        else:
            node = {"type": "STRING"}
            if spec.get("max_len"):
                node["maxLength"] = spec["max_len"]
        if spec["null"]:
            node["nullable"] = True
        if spec["note"]:
            node["description"] = spec["note"]
        properties[spec["name"]] = node

    return {
        "type": "OBJECT",
        "properties": properties,
        "required": names,
        # Without this the model is free to reorder, and the questionnaire reads
        # in the order the answers were asked for.
        "propertyOrdering": names,
    }


def stage_answers() -> List[str]:
    """The stage values in force, fallback last. Never raises.

    `CONSTRUCTION_STAGES` above is the seed; the stages themselves are rows now
    and can be added, renamed and deleted while the process runs -- see
    `app/core/stage_ladder.py`. The fallback-last order is what `_as_enum` relies
    on for a non-nullable stage it could not place.
    """
    try:
        from app.core.stage_ladder import current

        return list(current().answers())
    except Exception:  # noqa: BLE001 -- the vocabulary must never fail a read
        return list(CONSTRUCTION_STAGES)


def _with_stages(fields: List[Dict[str, Any]], answers: List[str],
                 note: Optional[str] = None) -> List[Dict[str, Any]]:
    """`fields` with both stage enums set to `answers` and, if given, the stage note.

    Two fields ask the stage -- `construction_stage` for the building and
    `floor_stages[].stage` per floor -- and they must be the same closed set, so
    they are swapped together or not at all. Shallow copies of the fields that
    move; the other fifty-odd are shared and nothing here mutates them.
    """
    out: List[Dict[str, Any]] = []
    for spec in fields:
        name = spec.get("name")
        if name == "construction_stage":
            spec = {**spec, "values": list(answers)}
            if note is not None:
                spec["note"] = note
        elif name == "floor_stages":
            spec = {
                **spec,
                "fields": [
                    {**inner, "values": list(answers)} if inner.get("name") == "stage" else inner
                    for inner in spec["fields"]
                ],
            }
        out.append(spec)
    return out


def _live_fields() -> List[Dict[str, Any]]:
    """`FIELDS` with the stage vocabulary and definitions as they stand right now.

    **`FIELDS` is built at import, so the stage values and note on it are
    whatever was in force when the module loaded.** That is the right thing for
    every other field -- they are fixed by the code -- and the wrong thing for the
    stage, whose names and definitions a publish can change while the process is
    running. Both renderers go through here so the prompt, the schema enum and
    the schema `description` always agree.
    """
    return _with_stages(FIELDS, stage_answers(), note=stage_note())


def build_schema() -> Dict[str, Any]:
    """`schema_for` over this module's own questionnaire, stage note and all."""
    return schema_for(_live_fields())


def render_fields(fields: List[Dict[str, Any]]) -> str:
    """One field list as a prompt sees it, so the two cannot disagree."""
    lines = []
    for spec in fields:
        kind = spec["kind"]
        if kind == "enum":
            shape = "one of: " + ", ".join(spec["values"])
        elif kind == "bool":
            shape = "true or false"
        elif kind == "int":
            shape = "a whole number"
        elif kind == "number":
            low, high = spec.get("low"), spec.get("high")
            shape = (
                f"a number between {low:g} and {high:g}"
                if low is not None and high is not None else "a number"
            )
        elif kind == "list":
            shape = ("a list, each item one of: " + ", ".join(spec["values"])) \
                if spec["values"] else "a list of short strings"
        elif kind == "objects":
            shape = f"a list of at most {spec.get('max_items') or MAX_LIST_ITEMS} entries, each with these fields"
        else:
            shape = f"a string, at most {spec['max_len']} characters"
        nullable = "  [null allowed]" if spec["null"] else ""
        note = f" -- {spec['note']}" if spec["note"] else ""
        lines.append(f"- {spec['name']}: {shape}{nullable}{note}")
        if kind == "objects":
            # Indented under their parent so the prompt reads as the nesting it
            # describes; the model is being shown one table, not two lists.
            for line in render_fields(spec["fields"]).split("\n"):
                lines.append(f"    {line}")
    return "\n".join(lines)


def render_field_list() -> str:
    """`render_fields` over this module's own questionnaire, stage note and all."""
    return render_fields(_live_fields())


PROMPT_HEADER = """You are reading one photograph and filling in a fixed set of database fields about it. This is data entry, not description: tens of thousands of photographs are being read the same way, and the answers will be counted and compared, so the same picture must always produce the same answer.

These are geo-tagged photographs submitted by field staff visiting customers of a steel and construction-materials business. Expect construction sites, building-material dealer shops and godowns inside and out, stock of steel bars, cement bags, bricks and sand, shopfronts with signage, selfies taken at the visit, roads and village surroundings -- and occasionally something unrelated, indoors, dark or unreadable.

How to answer:

- Report only what is genuinely visible. Never infer a value to fill a field.
- Answer every field. A field is never left out.
- Where a field allows null, use null when the field does not apply to this image, or when you genuinely cannot tell. Do not guess, and do not substitute a plausible-looking value for a null.
- A true/false field is never null. false means you looked and it is not there.
- A list field is never null. An empty list means nothing of that kind is in the image.
- Advertising is not inventory. A poster, banner, hoarding, painted wall, calendar or printed carton showing a brand of cement or steel is signage, not stock. Record it under the brand and signage fields; do not record the advertised material as present unless the physical material itself is in the picture.
- Text fields are transcriptions. Copy exactly what is written, including a spelling you think is wrong. If you cannot read it, the answer is null, not a guess. Never reconstruct a name, a brand or a number you cannot actually read.
- Describe people by clothing, posture and activity. Do not identify anyone.
- Do not transcribe phone numbers or GST numbers anywhere, including inside a signboard transcription. Say only whether one is visible.

The fields:

"""

PROMPT_FOOTER = """

Return JSON with exactly these keys, in this order, and nothing else."""


def build_prompt() -> str:
    return PROMPT_HEADER + render_field_list() + PROMPT_FOOTER


# Both go through the stage ladder, which reads the database, so they are built
# on first use. Importing this module must not open a connection.
def __getattr__(name: str):
    if name == "PROMPT":
        return build_prompt()
    if name == "RESPONSE_SCHEMA":
        return build_schema()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --- redaction ---------------------------------------------------------------
#
# The prompt asks the model to leave identifiers out of the transcription. That
# is an instruction, and instructions are followed most of the time -- which is
# not the standard a privacy default should be held to when the output is
# written to a flat file, a CSV and a vector database. So the same rule is
# applied again in code, where it is not optional.

# 15 characters, fixed shape: 2 state digits, 5 PAN letters, 4 digits, 1 letter,
# 1 entity digit, "Z", 1 checksum character. Specific enough not to fire on an
# ordinary word.
GSTIN = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]\d[A-Z0-9]{2}\b", re.IGNORECASE)
# Indian mobile numbers are 10 digits opening 6-9, often written with a +91, a
# leading 0, or spaces and dashes inside. Toll-free numbers open 1800.
PHONE = re.compile(r"(?:\+?91[\s-]*)?(?:0[\s-]*)?(?:1800|[6-9]\d{2})[\s-]*\d{3}[\s-]*\d{3,5}\b")


def scrub(value: str) -> str:
    """Strip GST and phone numbers out of one transcribed string.

    Placeholders rather than deletion: "GSTIN No.-[gst]" still records that the
    board carried a registration number, which is the fact worth keeping, while
    the number itself never lands anywhere it could be joined against.
    """
    if not value:
        return value
    return PHONE.sub("[phone]", GSTIN.sub("[gst]", value))


def scrub_fields(answer: Dict[str, Any], names) -> Dict[str, Any]:
    """Apply `scrub` to the named free-text fields of one answer, in place."""
    for name in names:
        current = answer.get(name)
        if isinstance(current, str):
            answer[name] = scrub(current)
        elif isinstance(current, list):
            # A list of free strings is a transcription channel too. The third
            # layer's `indicators` and `fraud_reasons` are exactly that, and a
            # signboard's phone number quoted back as an indicator would have
            # walked straight past a scrub that only looked at strings.
            answer[name] = [scrub(item) if isinstance(item, str) else item for item in current]
    return answer


def scrub_answer(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`scrub_fields` over this questionnaire's own free-text fields."""
    return scrub_fields(answer, TEXT_FIELDS)


# --- salvage -------------------------------------------------------------------


def salvage_json(text: str) -> Optional[Dict[str, Any]]:
    """Recover the complete fields from an object that was cut off mid-write.

    The last resort, after every temperature has been tried. A truncated answer
    is not an empty one: the fields are written in `propertyOrdering`, so an
    answer that died inside `signboard_text` still has every subject, material,
    people and lighting field before it correctly filled in. Throwing all
    fifty-odd away because the fifty-first ran long loses far more than it
    protects, and the caller is told the row is partial either way.

    Returns None only when not even one complete pair survived, which is a real
    failure rather than a partial one.
    """
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass

    # Walk to the last comma that separates two top-level pairs. Everything
    # before it is complete by construction; everything after it is the pair
    # that was still being written when the cap hit.
    depth, in_string, escaped, cut = 0, False, False, None
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if in_string:
            if char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        elif char == "," and depth == 1:
            cut = index

    if cut is None:
        return None
    try:
        parsed = json.loads(text[:cut] + "}")
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


# --- validation ---------------------------------------------------------------


def validate_against(fields: List[Dict[str, Any]], answer: Dict[str, Any]) -> List[str]:
    """Complaints about one answer. An empty list means it is well formed.

    Recorded rather than raised: one field of the fifty-odd coming back off-enum
    is worth knowing about and is not worth throwing the other fifty away for.
    """
    problems: List[str] = []
    for spec in fields:
        name = spec["name"]
        if name not in answer:
            problems.append(f"{name}: missing")
            continue
        value = answer[name]
        if value is None:
            if not spec["null"]:
                problems.append(f"{name}: null but not nullable")
            continue
        kind = spec["kind"]
        if kind == "enum" and value not in spec["values"]:
            problems.append(f"{name}: off-enum {value!r}")
        elif kind == "bool" and not isinstance(value, bool):
            problems.append(f"{name}: not a boolean {value!r}")
        elif kind == "int" and not isinstance(value, int):
            problems.append(f"{name}: not an integer {value!r}")
        elif kind == "list":
            if not isinstance(value, list):
                problems.append(f"{name}: not a list {value!r}")
            elif spec["values"]:
                for entry in value:
                    if entry not in spec["values"]:
                        problems.append(f"{name}: off-enum item {entry!r}")
        elif kind == "objects":
            if not isinstance(value, list):
                problems.append(f"{name}: not a list {value!r}")
            else:
                for position, entry in enumerate(value):
                    if not isinstance(entry, dict):
                        problems.append(f"{name}[{position}]: not an object {entry!r}")
                        continue
                    # Prefixed with the index so a complaint about a schedule of
                    # eight rooms says which room.
                    problems.extend(
                        f"{name}[{position}].{complaint}"
                        for complaint in validate_against(spec["fields"], entry)
                    )
        elif kind == "number" and not isinstance(value, (int, float)):
            problems.append(f"{name}: not a number {value!r}")
    return problems


def validate(answer: Dict[str, Any]) -> List[str]:
    """`validate_against` over this module's own questionnaire, stages as in force."""
    return validate_against(_with_stages(FIELDS, stage_answers()), answer)


# --- coercion ------------------------------------------------------------------


def coerce_with(fields: List[Dict[str, Any]], answer: Dict[str, Any]) -> Dict[str, Any]:
    """Force one raw answer into the declared shape, field by field.

    Structured output should make most of this unnecessary. It is here because
    "should" is not a guarantee the rest of the pipeline can be written against:
    an off-enum string that reaches the vector metadata is a filter that silently
    never matches, and a `null` in a boolean is a presence bias reintroduced.
    """
    out: Dict[str, Any] = {}
    for spec in fields:
        name, kind = spec["name"], spec["kind"]
        value = answer.get(name)

        if kind == "bool":
            out[name] = _as_bool(value)
        elif kind == "int":
            out[name] = _as_int(value, nullable=spec["null"],
                                low=spec.get("low", 0), high=spec.get("high"))
        elif kind == "number":
            out[name] = _as_number(value, spec.get("low"), spec.get("high"), spec["null"])
        elif kind == "list":
            out[name] = _as_list(value, spec.get("values"), spec.get("max_len"),
                                 max_items=spec.get("max_items"))
        elif kind == "objects":
            # Recursion, so every guarantee the top level has -- coerced types,
            # clamped numbers, snapped enums, scrubbed text -- holds inside a
            # schedule entry too. Non-objects are dropped rather than repaired:
            # a room that came back as a bare string has no dimensions in it.
            cap = int(spec.get("max_items") or MAX_LIST_ITEMS)
            entries = value if isinstance(value, list) else []
            out[name] = [
                coerce_with(spec["fields"], entry)
                for entry in entries[:cap] if isinstance(entry, dict)
            ]
        elif kind == "enum":
            out[name] = _as_enum(value, spec["values"], spec["null"])
        else:
            out[name] = _as_text(value, spec.get("max_len"))
    text_names = [spec["name"] for spec in fields
                  if spec["kind"] == "text"
                  or (spec["kind"] == "list" and not spec["values"] and spec.get("scrub", True))]
    return scrub_fields(out, text_names)


def coerce(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`coerce_with` over this module's own questionnaire, then the scope rule.

    Most of the questionnaire's "null when X is false" notes are left to the
    prompt, and that is deliberate: a stray `sky_condition` on an indoor
    photograph costs a reader a moment's confusion and nothing else.

    The scope fields are enforced instead of trusted, for the reason
    `takeoff_model.coerce` enforces its own -- they decide whether something
    downstream is computed at all, and they decide it silently.
    `app/core/scope_model.py` reads `structural_system` to choose which
    rung-to-slot table applies, so an `rcc_frame` hallucinated onto a photograph
    of a shopfront does not produce a visibly wrong scope: it produces a
    correct-looking stage on the wrong ladder, in a site reading that never
    mentions the photograph it came from.
    """
    # The stages as in force, not as imported: a stage added since the module
    # loaded is a legal answer, and snapping it to the fallback would lose it.
    out = coerce_with(_with_stages(FIELDS, stage_answers()), answer)
    if not out.get("construction_present"):
        for name in ("footprint_band", "storeys_planned", "structural_system"):
            out[name] = None
    return out


_FALSE_WORDS = {"false", "no", "0", "none", "null", ""}
_NULL_WORDS = {"null", "none", "n/a", "na", ""}


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() not in _FALSE_WORDS


def _as_int(value: Any, nullable: bool, low=0, high=None):
    if isinstance(value, bool):
        # A JSON true would otherwise coerce to 1 and read as a real count.
        return None if nullable else 0
    try:
        found = int(round(float(value)))
    except (TypeError, ValueError):
        return None if nullable else (low if low is not None else 0)
    if low is not None:
        found = max(low, found)
    if high is not None:
        found = min(high, found)
    return found


def _as_number(value: Any, low, high, nullable: bool):
    """A real number, clamped to [low, high]. See the `number` constructor."""
    if isinstance(value, bool):
        return None if nullable else 0.0
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None if nullable else 0.0
    if found != found or found in (float("inf"), float("-inf")):
        # NaN and the infinities are JSON-illegal and arrive as strings when
        # they arrive at all; either way they are not a confidence.
        return None if nullable else 0.0
    if low is not None:
        found = max(low, found)
    if high is not None:
        found = min(high, found)
    return found


def _as_list(value: Any, allowed, max_len, max_items=None) -> List[str]:
    if not isinstance(value, list):
        return []
    cap = int(max_items or MAX_LIST_ITEMS)
    seen: List[str] = []
    for entry in value:
        item = " ".join(str(entry).split())
        if max_len:
            item = item[:max_len]
        if allowed:
            # Snap onto the closed set; anything that does not belong is
            # dropped, because an unmatchable value is worse than an absent one.
            item = {v.lower(): v for v in allowed}.get(item.lower(), "")
        if item and item not in seen:
            seen.append(item)
        if len(seen) >= cap:
            break
    return seen


def _as_enum(value: Any, allowed, nullable: bool):
    if value is None:
        return None if nullable else allowed[-1]
    match = {v.lower(): v for v in allowed}.get(str(value).strip().lower())
    if match is not None:
        return match
    # The last member of every enum here is the "indeterminate"/"other" end of
    # the scale, which is the honest answer for a value we could not place.
    return None if nullable else allowed[-1]


def _as_text(value: Any, max_len):
    if value is None:
        return None
    body = " ".join(str(value).split())
    if body.lower() in _NULL_WORDS:
        return None
    return body[:max_len] if max_len else body
