"""Construction stages as rows: added, renamed and deleted without a deploy.

The seed has to be byte-for-byte what the constants were, or every photograph
changes the moment this ships. After that, each test here is one of the ways an
editable ladder can go wrong silently -- a false `regressed`, a fallback that moved,
a renamed stage whose history vanished, a name reused for a different stage.

No database. The ladder in force is pinned, and publishing goes to a fake store that
records what it was handed.
"""
import json

import pytest

from app.core import stage_ladder
from app.core.stage_ladder import (
    KIND_LADDER,
    Ladder,
    LadderEditError,
    Stage,
    StageNameTaken,
    comparable,
    every_name,
    live_name,
    propose_name,
    stage_filter,
)


def with_rung(ladder, name, at, stage_id=100, version=2, **extra):
    """`ladder` with a new rung inserted at position `at`, as a published version."""
    rungs = list(ladder.rungs)
    rungs.insert(at, Stage(stage_id=stage_id, name=name, **extra))
    return Ladder(version, rungs, ladder.off, ladder.registry, custom=True)


def renamed(ladder, old, new, version=2):
    target = ladder.live(old)
    swap = target.named(new)
    rungs = [swap if s.stage_id == target.stage_id else s for s in ladder.rungs]
    off = [swap if s.stage_id == target.stage_id else s for s in ladder.off]
    registry = dict(ladder.registry)
    registry[swap.stage_id] = swap
    return Ladder(version, rungs, off, registry, custom=True)


# --- the seed is exactly what the constants were ---------------------------------


def test_the_seed_is_the_ladder_that_shipped():
    from app.core.image_fields import CONSTRUCTION_STAGES
    from app.core.scope_model import SLOT_RUNGS
    from app.core.stage_model import LADDER, LEGACY_STAGES, OFF_LADDER_ANSWERS
    from app.core.tmt import _GROUPS

    seed = stage_ladder.seed()
    assert seed.names() == LADDER
    assert seed.off_names() == OFF_LADDER_ANSWERS
    assert seed.answers() == CONSTRUCTION_STAGES
    assert set(LEGACY_STAGES) <= set(seed.retired_names())
    for system, table in SLOT_RUNGS.items():
        assert {name: seed.phase(system, name) for name in LADDER} == table
    assert {name: seed.tmt_group(name) for name in LADDER} == _GROUPS


def test_the_schema_and_prompt_are_unchanged_under_the_seed():
    from app.core.image_fields import CONSTRUCTION_STAGES, build_prompt, build_schema

    schema = build_schema()["properties"]
    assert schema["construction_stage"]["enum"] == list(CONSTRUCTION_STAGES)
    floor = schema["floor_stages"]["items"]["properties"]["stage"]
    assert floor["enum"] == list(CONSTRUCTION_STAGES)
    assert "one of: " + ", ".join(CONSTRUCTION_STAGES) in build_prompt()


# --- adding a stage, with no restart ----------------------------------------------


def test_an_added_stage_reaches_the_enum_prompt_validator_and_order_at_once():
    from app.core.image_fields import build_prompt, build_schema, coerce
    from app.core.stage_model import stage_count, stage_index
    from app.core.stage_prompt import validate

    seed = stage_ladder.seed()
    ladder = with_rung(seed, "brickwork", 5)  # after slab_cast
    with stage_ladder.pin(ladder):
        schema = build_schema()["properties"]
        assert "brickwork" in schema["construction_stage"]["enum"]
        assert "brickwork" in schema["floor_stages"]["items"]["properties"]["stage"]["enum"]
        assert "brickwork" in build_prompt()
        # The questionnaire accepts it rather than snapping it to the fallback.
        assert coerce({"construction_present": True,
                       "construction_stage": "brickwork"})["construction_stage"] == "brickwork"
        assert stage_index("brickwork") == 5
        assert stage_index("plaster_finishing") == 6
        assert stage_count() == 8
        # And the definitions must now define it.
        from app.core.image_fields import DEFAULT_STAGE_NOTE

        assert any("brickwork" in problem for problem in validate(DEFAULT_STAGE_NOTE))


def test_a_new_stage_inherits_the_phase_and_steel_group_of_the_rung_below():
    from app.core.scope_model import slot_for_rung
    from app.core.tmt import group_of

    ladder = with_rung(stage_ladder.seed(), "brickwork", 5)
    with stage_ladder.pin(ladder):
        assert slot_for_rung("brickwork", "rcc_frame") == slot_for_rung("slab_cast", "rcc_frame")
        assert group_of("brickwork") == group_of("slab_cast")


def test_the_fallback_stays_last_however_the_off_ladder_list_was_edited():
    from app.core.image_fields import _as_enum

    seed = stage_ladder.seed()
    off = list(seed.off) + [Stage(stage_id=101, name="demolition")]
    ladder = Ladder(2, seed.rungs, off, seed.registry, custom=True)
    assert ladder.answers()[-1] == "indeterminate"
    assert _as_enum("gibberish", list(ladder.answers()), nullable=False) == "indeterminate"


# --- deleting a stage ---------------------------------------------------------------


def test_a_deleted_stage_leaves_the_enum_and_keeps_its_findings():
    from app.core.image_fields import build_schema

    seed = stage_ladder.seed()
    rungs = [s for s in seed.rungs if s.name != "plinth"]
    ladder = Ladder(2, rungs, seed.off, seed.registry, custom=True)
    with stage_ladder.pin(ladder):
        assert "plinth" not in build_schema()["properties"]["construction_stage"]["enum"]
        # An old reading still resolves to its stage, flagged as deleted.
        assert ladder.resolve("plinth") == 3
        assert "plinth" in ladder.retired_names()
        row = next(r for r in ladder.rows() if r["name"] == "plinth")
        assert row["deleted"] is True


def test_the_fallback_stage_cannot_be_deleted():
    with pytest.raises(LadderEditError, match="falls back"):
        stage_ladder.delete_stage(9)


# --- publishing an edit ---------------------------------------------------------------


class FakeCursor:
    def __init__(self):
        self.statements = []

    def execute(self, sql, params=()):
        self.statements.append((" ".join(sql.split()), list(params)))


class FakeStore:
    def __init__(self):
        self.published = []

    def publish(self, body, author="", summary="", *, ladder=None, before_activate=None):
        cursor = FakeCursor()
        if before_activate:
            before_activate(cursor)
        self.published.append({
            "body": body, "author": author, "summary": summary,
            "ladder": json.loads(ladder), "statements": cursor.statements,
        })
        return {"version": 7}


@pytest.fixture
def store(monkeypatch):
    from app.core import stage_prompt
    from app.core.image_fields import DEFAULT_STAGE_NOTE

    fake = FakeStore()
    monkeypatch.setattr(stage_prompt, "get_stage_prompt_store", lambda: fake)
    monkeypatch.setattr(stage_ladder, "_live_body", lambda: DEFAULT_STAGE_NOTE)
    return fake


def test_adding_a_stage_publishes_the_ladder_and_its_definition_together(store):
    result = stage_ladder.add_stage(
        "Brick Work", "infill brick walls between standing columns", position=5, author="a",
    )
    published = store.published[-1]
    names = [entry["name"] for entry in published["ladder"][KIND_LADDER]]
    assert names[5] == "brick_work"
    # Saved as snake_case, with the next id after every stage there has ever been.
    assert result["stage"]["name"] == "brick_work"
    assert result["stage"]["stage_id"] == 14
    # Its definition line sits between its neighbours' lines.
    lines = published["body"].split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("brick_work:"))
    assert lines[at - 1].startswith("slab_cast:")
    assert lines[at + 1].startswith("plaster_finishing:")
    # And the rows are written on the same cursor as the version: the new stage
    # inserted, then put live at its position, with everything else left alone.
    inserted = [s for s in published["statements"] if s[0].startswith("INSERT")]
    assert [14, "brick_work"] in [params[:2] for _, params in inserted]
    live = [s for s in published["statements"] if s[0].startswith("UPDATE") and "deleted = 0" in s[0]]
    assert [
        "brick_work", "[]", "infill brick walls between standing columns", "ladder", 5, 14,
    ] in [params for _, params in live]


def test_renaming_a_stage_rewrites_its_line_and_keeps_the_old_name(store):
    stage_ladder.rename_stage(5, "slab_poured")
    published = store.published[-1]
    assert "\nslab_poured:" in published["body"]
    assert "\nslab_cast:" not in published["body"]
    # The row keeps its id and its old name, under the new one.
    live = [
        params for sql, params in published["statements"]
        if sql.startswith("UPDATE") and "deleted = 0" in sql and params[-1] == 5
    ]
    assert live and live[-1][0] == "slab_poured"
    assert json.loads(live[-1][1]) == ["slab_cast"]
    # Its definition travels with it, untouched.
    assert live[-1][2].startswith("a slab at this level being formed")


def test_a_rename_keeps_old_findings_pointing_at_the_stage():
    ladder = renamed(stage_ladder.seed(), "slab_cast", "slab_poured")
    with stage_ladder.pin(ladder):
        assert live_name("slab_cast") == "slab_poured"
        assert set(every_name("slab_poured")) == {"slab_poured", "slab_cast"}
        clause, params = stage_filter("headline_stage", "slab_poured")
        assert clause == "LOWER(headline_stage) IN (%s, %s)"
        assert set(params) == {"slab_poured", "slab_cast"}


def test_the_roof_question_follows_the_stage_through_a_rename():
    from app.core.floor_stage import _roof_call

    ladder = renamed(stage_ladder.seed(), "slab_cast", "slab_poured")
    with stage_ladder.pin(ladder):
        assert _roof_call("slab_poured", 2, 3) is True


# --- names are never reused ---------------------------------------------------------


def test_a_taken_name_is_refused_with_the_next_free_suffix(store):
    with pytest.raises(StageNameTaken) as caught:
        stage_ladder.add_stage("slab_cast", "anything")
    assert caught.value.proposed == "slab_cast_v1"


def test_a_retired_name_is_taken_too(store):
    with pytest.raises(StageNameTaken) as caught:
        stage_ladder.add_stage("walls_masonry", "anything")
    assert caught.value.proposed == "walls_masonry_v1"


def test_the_suffix_counts_up_from_the_base_name():
    taken = {"slab_cast", "slab_cast_v1"}
    assert propose_name("slab_cast", taken) == "slab_cast_v2"
    assert propose_name("slab_cast_v1", taken) == "slab_cast_v2"


def test_a_suffixed_twin_beside_its_original_is_warned_about(store):
    result = stage_ladder.add_stage("slab_cast_v1", "a slab poured in two lifts", position=5)
    assert result["warnings"] and "slab_cast" in result["warnings"][0]


def test_an_invented_suffixed_rung_in_the_prose_is_caught():
    from app.core.image_fields import DEFAULT_STAGE_NOTE
    from app.core.stage_prompt import validate

    body = DEFAULT_STAGE_NOTE + "\nslab_cast_v2: a second slab"
    assert any("slab_cast_v2" in problem for problem in validate(body))


# --- comparing readings across a ladder change ---------------------------------------


def test_a_stage_added_between_two_readings_blocks_the_subtraction():
    seed = stage_ladder.seed()
    added = with_rung(seed, "brickwork", 5, version=2)
    with stage_ladder.pin(added, versions={2: added}):
        # Read before the addition as slab_cast, after it as brickwork: the older
        # photograph was never offered brickwork, so no step is taken.
        assert comparable("slab_cast", 0, "brickwork", 2) is None
        # Below the change, nothing moved: the step stands.
        assert comparable("plinth", 0, "structural_frame", 2) == 1


def test_a_rename_never_blocks_a_comparison():
    seed = stage_ladder.seed()
    ladder = renamed(seed, "slab_cast", "slab_poured", version=2)
    with stage_ladder.pin(ladder, versions={2: ladder}):
        assert comparable("structural_frame", 0, "slab_poured", 2) == 1


def test_progress_across_a_ladder_change_is_indeterminate_not_regressed():
    from app.core.scene_verdict import derive_progress

    seed = stage_ladder.seed()
    added = with_rung(seed, "brickwork", 5, version=2)
    older = {"construction_present": True, "construction_stage": "slab_cast",
             "stage_prompt_version": None}
    newer = {"construction_present": True, "construction_stage": "brickwork",
             "stage_prompt_version": 2}
    with stage_ladder.pin(added, versions={2: added}):
        progress, note = derive_progress(older, newer, "2026-01-01", "2026-03-01")
    assert progress == "indeterminate"
    assert "changed" in note


def test_rolling_back_restores_the_older_ladder():
    seed = stage_ladder.seed()
    added = with_rung(seed, "brickwork", 5, version=2)
    with stage_ladder.pin(seed, versions={2: added}):
        assert "brickwork" not in stage_ladder.current().names()
        assert "brickwork" in stage_ladder.for_version(2).names()
