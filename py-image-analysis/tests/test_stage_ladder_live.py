"""Stage edits end to end: the real routes, a real PostgreSQL, no fakes.

`tests/test_stage_ladder.py` pins a ladder and checks the decisions. This one
proves the whole path works: an HTTP request adds a stage, the row and the version
land in one transaction, and the questionnaire the NEXT photograph would be read
under carries it -- schema enum, prompt and validator -- with nothing restarted.

Everything runs against the throwaway `_test` database `conftest` resolves, never
the configured one, and each test empties the three stage tables first.
"""
import json

import pytest

from app.core import stage_ladder

pytestmark = pytest.mark.live_ladder

TABLES = ("construction_stages", "stage_prompt_versions", "stage_prompt_drafts",
          "stage_draft_definitions")


@pytest.fixture
def stages_db(record_tables, monkeypatch):
    """Point every stage store at the test database, and start from empty tables."""
    from app.core import record_db as record_db_module
    from app.core import stage_draft, stage_prompt

    handle = record_tables
    monkeypatch.setattr(record_db_module, "get_record_db", lambda: handle)
    monkeypatch.setattr(stage_prompt, "get_record_db", lambda: handle)
    monkeypatch.setattr(stage_draft, "get_record_db", lambda: handle)
    stage_prompt.reset_stage_prompt_store()
    stage_draft.reset_stage_draft_store()

    for table in TABLES:
        handle.ensure_table(table, _ddl(table))
        handle.execute(f"DELETE FROM {table}")
    stage_ladder.invalidate()
    stage_ladder._versions.clear()

    yield handle

    for table in TABLES:
        handle.execute(f"DELETE FROM {table}")
    stage_prompt.reset_stage_prompt_store()
    stage_draft.reset_stage_draft_store()
    stage_ladder.invalidate()
    stage_ladder._versions.clear()


def _ddl(table):
    from app.core import stage_draft, stage_prompt

    return {
        "construction_stages": stage_ladder.CREATE_TABLE_SQL,
        "stage_prompt_versions": stage_prompt.CREATE_TABLE_SQL,
        "stage_prompt_drafts": stage_draft.CREATE_TABLE_SQL,
        "stage_draft_definitions": stage_draft.CREATE_DEFINITIONS_SQL,
    }[table]


def add(client, **body):
    return client.post("/api/v1/rules/stages/ladder", json=body)


def live_enum():
    """The stage values the next photograph would actually be offered."""
    from app.core.image_fields import build_schema

    return build_schema()["properties"]["construction_stage"]["enum"]


# --- adding ------------------------------------------------------------------------


def test_adding_a_stage_reaches_the_questionnaire_without_a_restart(client, stages_db):
    before = client.get("/api/v1/rules/stages").json()
    assert "brickwork" not in before["stages"]
    assert live_enum() == before["stages"]

    answer = add(
        client,
        name="Brickwork",
        definition="brick or block walls rising between standing columns, unplastered",
        position=5,
        author="soumya",
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()

    # The list, the definitions and the questionnaire all moved together.
    assert body["ladder"][5] == "brickwork"
    assert "brickwork:" in body["live_body"]
    assert live_enum() == body["stages"]
    assert "brickwork" in live_enum()

    from app.core.image_fields import build_prompt

    assert "brickwork" in build_prompt()

    # One row in the registry, one version carrying the ladder, both written.
    row = stages_db.select_one(
        "SELECT * FROM construction_stages WHERE name = %s", ("brickwork",)
    )
    assert row["stage_id"] == 14 and row["created_by"] == "soumya"
    version = stages_db.select_one(
        "SELECT * FROM stage_prompt_versions WHERE active = 1"
    )
    ladder = json.loads(version["ladder"])
    assert [entry["name"] for entry in ladder["ladder"]][5] == "brickwork"
    assert version["summary"] == "Added stage brickwork"

    # And the ordering answers the new rung's position.
    from app.core.stage_model import stage_count, stage_index

    assert stage_index("brickwork") == 5 and stage_count() == 8


def test_a_taken_name_is_refused_with_a_free_one_that_then_works(client, stages_db):
    assert add(client, name="brickwork", definition="first").status_code == 200
    clash = add(client, name="brickwork", definition="second")
    assert clash.status_code == 409
    assert clash.json()["proposed"] == "brickwork_v1"

    # The offered name is accepted, and the two live side by side with a warning.
    accepted = add(client, name="brickwork_v1", definition="second")
    assert accepted.status_code == 200
    body = accepted.json()
    assert {"brickwork", "brickwork_v1"} <= set(body["stages"])
    assert body["warnings"] and "brickwork" in body["warnings"][0]


def test_a_name_is_still_taken_after_the_stage_is_deleted(client, stages_db):
    added = add(client, name="brickwork", definition="first").json()
    stage_id = next(r["stage_id"] for r in added["stage_rows"] if r["name"] == "brickwork")
    assert client.delete(f"/api/v1/rules/stages/ladder/{stage_id}").status_code == 200
    clash = add(client, name="brickwork", definition="again")
    assert clash.status_code == 409
    assert clash.json()["proposed"] == "brickwork_v1"


# --- renaming ------------------------------------------------------------------------


def test_renaming_keeps_old_findings_and_moves_the_definition(client, stages_db):
    added = add(client, name="brickwork", definition="unplastered brick walls").json()
    stage_id = next(r["stage_id"] for r in added["stage_rows"] if r["name"] == "brickwork")

    answer = client.patch(
        f"/api/v1/rules/stages/ladder/{stage_id}", json={"name": "brick_infill"}
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert "brick_infill" in body["ladder"] and "brickwork" not in body["ladder"]
    assert "brick_infill: unplastered brick walls" in body["live_body"]
    assert "brickwork:" not in body["live_body"]

    # A finding stored under the old word is the same stage, and says so.
    assert stage_ladder.live_name("brickwork") == "brick_infill"
    assert set(stage_ladder.every_name("brick_infill")) == {"brick_infill", "brickwork"}
    ladder = client.get("/api/v1/progress/stages").json()
    assert ladder["renamed"] == {"brickwork": "brick_infill"}
    assert ladder["stage_count"] == 8


# --- deleting and rolling back ---------------------------------------------------------


def test_deleting_takes_the_stage_out_of_the_enum_and_keeps_its_row(client, stages_db):
    added = add(client, name="brickwork", definition="unplastered brick walls").json()
    stage_id = next(r["stage_id"] for r in added["stage_rows"] if r["name"] == "brickwork")
    version_with_it = added["active"]["version"]

    gone = client.delete(f"/api/v1/rules/stages/ladder/{stage_id}?author=soumya")
    assert gone.status_code == 200, gone.text
    body = gone.json()
    assert "brickwork" not in body["stages"]
    assert "brickwork" not in live_enum()
    assert "brickwork:" not in body["live_body"]
    # The row stays, flagged, so a finding that cites it still resolves.
    row = next(r for r in body["stage_rows"] if r["name"] == "brickwork")
    assert row["deleted"] is True and row["stage_id"] == stage_id
    assert stages_db.select_one(
        "SELECT * FROM construction_stages WHERE stage_id = %s", (stage_id,)
    ) is not None

    # And the version that had it is one press away.
    back = client.post(f"/api/v1/rules/stages/{version_with_it}/activate")
    assert back.status_code == 200
    assert "brickwork" in back.json()["stages"]
    assert "brickwork" in live_enum()


def test_the_fallback_stage_cannot_be_deleted_through_the_api(client, stages_db):
    rows = client.get("/api/v1/rules/stages").json()["stage_rows"]
    fallback = next(row for row in rows if row["role"] == "fallback")
    refused = client.delete(f"/api/v1/rules/stages/ladder/{fallback['stage_id']}")
    assert refused.status_code == 400
    assert "falls back" in refused.json()["detail"]
    assert fallback["name"] in live_enum()


# --- moving --------------------------------------------------------------------------


def test_moving_a_rung_reorders_the_ladder_and_its_definitions(client, stages_db):
    added = add(client, name="brickwork", definition="unplastered brick walls").json()
    stage_id = next(r["stage_id"] for r in added["stage_rows"] if r["name"] == "brickwork")

    answer = client.post(
        f"/api/v1/rules/stages/ladder/{stage_id}/move", json={"position": 2}
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["ladder"][2] == "brickwork"

    from app.core.stage_model import stage_index

    assert stage_index("brickwork") == 2
    # The definitions follow the ladder: position 2 is the third rung, so its line
    # sits after the second one's and before the rung it displaced.
    lines = body["live_body"].split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("brickwork:"))
    assert lines[at - 1].startswith("excavation_foundation:")
    assert lines[at + 1].startswith("plinth:")
    assert body["ladder"][3] == "plinth"


def test_publishing_a_wording_after_a_stage_edit_keeps_the_stage(client, stages_db):
    """The carry-forward: a body publish must not silently undo an added stage."""
    added = add(client, name="brickwork", definition="unplastered brick walls").json()
    body = added["live_body"].replace(
        "brickwork: unplastered brick walls",
        "brickwork: unplastered brick or block walls between the columns",
    )

    published = client.post("/api/v1/rules/stages", json={"body": body, "author": "soumya"})
    assert published.status_code == 200, published.text
    answer = published.json()
    assert "brickwork" in answer["ladder"]
    assert "brick or block walls between the columns" in answer["live_body"]
    assert "brickwork" in live_enum()
    # The version carries the ladder even though the publish sent no stage list.
    version = stages_db.select_one("SELECT * FROM stage_prompt_versions WHERE active = 1")
    carried = [entry["name"] for entry in json.loads(version["ladder"])["ladder"]]
    assert carried[-1] == "brickwork"


def test_the_definitions_live_on_the_rows(client, stages_db):
    """What each stage means is a column, not a blob parsed out of a version."""
    client.get("/api/v1/rules/stages")  # a plain read seeds the table

    rows = {
        row["name"]: row["definition"]
        for row in stages_db.select("SELECT name, definition FROM construction_stages")
    }
    assert rows["plinth"].startswith("the base course at or just above ground level")
    assert rows["indeterminate"].startswith("work is visible and you genuinely cannot tell")
    # And the note the model is given is rendered from exactly those rows.
    from app.core.image_fields import stage_note

    note = stage_note()
    for name, definition in rows.items():
        if definition:
            assert f"{name}: {definition}" in note


def test_seeding_an_install_keeps_the_wording_it_already_published(client, stages_db):
    """The rows take their definitions from what is LIVE, not from what ships.

    An install that has published a wording is reading its photographs under it.
    Filling the table from the code instead would swap that wording out from under
    them, silently, on the first read after a deploy.
    """
    from app.core.image_fields import DEFAULT_STAGE_NOTE

    published = DEFAULT_STAGE_NOTE.replace(
        "plinth: the base course",
        "plinth: OUR OWN WORDING for the base course",
    )
    # A version in the table, and no stage rows yet: a deployment upgrading into this.
    assert client.post(
        "/api/v1/rules/stages", json={"body": published, "author": "before"}
    ).status_code == 200
    stages_db.execute("DELETE FROM construction_stages")
    stage_ladder.invalidate()

    rows = client.get("/api/v1/rules/stages").json()["stage_rows"]
    plinth = next(row for row in rows if row["name"] == "plinth")
    assert plinth["definition"].startswith("OUR OWN WORDING")

    from app.core.image_fields import stage_note

    assert "OUR OWN WORDING" in stage_note()


def test_rewriting_one_definition_changes_only_its_row(client, stages_db):
    rows = client.get("/api/v1/rules/stages").json()["stage_rows"]
    plinth = next(row for row in rows if row["name"] == "plinth")

    answer = client.put(
        f"/api/v1/rules/stages/ladder/{plinth['stage_id']}/definition",
        json={"definition": "the levelled base course, with nothing rising off it yet"},
    )
    assert answer.status_code == 200, answer.text

    stored = stages_db.select_one(
        "SELECT definition FROM construction_stages WHERE stage_id = %s", (plinth["stage_id"],)
    )
    assert stored["definition"] == "the levelled base course, with nothing rising off it yet"
    # Its neighbours are untouched, and the model is told the new sentence.
    other = stages_db.select_one(
        "SELECT definition FROM construction_stages WHERE name = 'slab_cast'"
    )
    assert other["definition"].startswith("a slab at this level being formed")

    from app.core.image_fields import build_prompt

    assert "the levelled base course, with nothing rising off it yet" in build_prompt()


def test_a_renamed_stage_keeps_its_definition(client, stages_db):
    rows = client.get("/api/v1/rules/stages").json()["stage_rows"]
    slab = next(row for row in rows if row["name"] == "slab_cast")
    before = stages_db.select_one(
        "SELECT definition FROM construction_stages WHERE stage_id = %s", (slab["stage_id"],)
    )["definition"]

    assert client.patch(
        f"/api/v1/rules/stages/ladder/{slab['stage_id']}", json={"name": "slab_poured"}
    ).status_code == 200

    after = stages_db.select_one(
        "SELECT name, definition FROM construction_stages WHERE stage_id = %s",
        (slab["stage_id"],),
    )
    assert after["name"] == "slab_poured"
    assert after["definition"] == before


# --- a saved draft is shared, and it is related to the stages ---------------------------


def test_a_saved_draft_is_in_the_database_and_related_to_the_stages(client, stages_db):
    """A draft is a row everyone hitting this API can see, not browser state --
    and it is related to `construction_stages` by id rather than by loose prose."""
    from app.core.image_fields import DEFAULT_STAGE_NOTE

    body = DEFAULT_STAGE_NOTE.replace(
        "plinth: the base course", "plinth: A DRAFT SENTENCE about the base course"
    )
    saved = client.post(
        "/api/v1/rules/stages/drafts",
        json={"body": body, "author": "soumya", "summary": "trying a plinth wording"},
    )
    assert saved.status_code == 200, saved.text
    draft_id = saved.json()["draft_id"]

    # The draft row itself, readable by anybody: this is a different process from
    # the one that saved it, reading the same table.
    row = stages_db.select_one(
        "SELECT * FROM stage_prompt_drafts WHERE draft_id = %s", (draft_id,)
    )
    assert row["author"] == "soumya" and "A DRAFT SENTENCE" in row["body"]

    # And the relation: one row per stage the draft describes, keyed by stage_id.
    related = {
        int(r["stage_id"]): r["definition"]
        for r in stages_db.select(
            "SELECT stage_id, definition FROM stage_draft_definitions WHERE draft_id = %s",
            (draft_id,),
        )
    }
    assert related[3].startswith("A DRAFT SENTENCE")  # 3 is plinth
    assert len(related) == 9  # every live stage the body defines

    # Served with the draft, under each stage's current name.
    listed = client.get("/api/v1/rules/stages").json()["drafts"]
    mine = next(one for one in listed if one["draft_id"] == draft_id)
    plinth = next(d for d in mine["definitions"] if d["stage_id"] == 3)
    assert plinth["name"] == "plinth"
    assert plinth["definition"].startswith("A DRAFT SENTENCE")
    assert plinth["deleted"] is False

    # Read the other way: which drafts say something about one stage.
    from app.core.stage_draft import get_stage_draft_store

    assert get_stage_draft_store().drafts_for_stage(3) == [draft_id]


def test_a_draft_survives_a_rename_of_the_stage_it_describes(client, stages_db):
    from app.core.image_fields import DEFAULT_STAGE_NOTE
    from app.core.stage_draft import get_stage_draft_store

    saved = client.post(
        "/api/v1/rules/stages/drafts", json={"body": DEFAULT_STAGE_NOTE, "author": "soumya"},
    )
    draft_id = saved.json()["draft_id"]

    rows = client.get("/api/v1/rules/stages").json()["stage_rows"]
    slab = next(row for row in rows if row["name"] == "slab_cast")
    assert client.patch(
        f"/api/v1/rules/stages/ladder/{slab['stage_id']}", json={"name": "slab_poured"}
    ).status_code == 200

    # The relation is by id, so the draft still describes that stage -- under the
    # name it now has.
    entry = next(
        d for d in get_stage_draft_store().get(draft_id)["definitions"]
        if d["stage_id"] == slab["stage_id"]
    )
    assert entry["name"] == "slab_poured"
    assert entry["deleted"] is False
    assert get_stage_draft_store().drafts_for_stage(slab["stage_id"]) == [draft_id]


def test_a_draft_that_describes_a_deleted_stage_says_so(client, stages_db):
    from app.core.stage_draft import get_stage_draft_store

    added = client.post(
        "/api/v1/rules/stages/ladder",
        json={"name": "brickwork", "definition": "unplastered brick walls"},
    ).json()
    stage_id = next(r["stage_id"] for r in added["stage_rows"] if r["name"] == "brickwork")
    saved = client.post(
        "/api/v1/rules/stages/drafts", json={"body": added["live_body"], "author": "soumya"},
    )
    draft_id = saved.json()["draft_id"]

    assert client.delete(f"/api/v1/rules/stages/ladder/{stage_id}").status_code == 200

    entry = next(
        d for d in get_stage_draft_store().get(draft_id)["definitions"]
        if d["stage_id"] == stage_id
    )
    assert entry["deleted"] is True


def test_deleting_a_draft_takes_its_stage_rows_with_it(client, stages_db):
    from app.core.image_fields import DEFAULT_STAGE_NOTE

    draft_id = client.post(
        "/api/v1/rules/stages/drafts", json={"body": DEFAULT_STAGE_NOTE, "author": "soumya"},
    ).json()["draft_id"]
    assert stages_db.scalar(
        "SELECT COUNT(*) FROM stage_draft_definitions WHERE draft_id = %s", (draft_id,), 0
    ) == 9

    assert client.delete(f"/api/v1/rules/stages/drafts/{draft_id}").status_code == 200
    assert stages_db.scalar(
        "SELECT COUNT(*) FROM stage_draft_definitions WHERE draft_id = %s", (draft_id,), 0
    ) == 0


# --- what the whole thing is for ---------------------------------------------------------


def test_a_stage_added_between_two_readings_does_not_flag_a_site_as_regressed(
    client, stages_db
):
    """The error this design exists to prevent, driven through the real routes."""
    from app.core.scene_verdict import derive_progress

    before = client.get("/api/v1/rules/stages").json()
    assert before["active"] is None  # read under the built-in ladder: version 0

    added = add(client, name="brickwork", definition="unplastered brick walls", position=5)
    version = added.json()["active"]["version"]

    older = {"construction_present": True, "construction_stage": "slab_cast",
             "stage_prompt_version": None}
    newer = {"construction_present": True, "construction_stage": "brickwork",
             "stage_prompt_version": version}
    progress, note = derive_progress(older, newer, "2026-01-01", "2026-03-01")
    assert progress == "indeterminate"
    assert "changed" in note

    # Below the change nothing moved, so an ordinary comparison still works.
    older = {"construction_present": True, "construction_stage": "plinth",
             "stage_prompt_version": None}
    newer = {"construction_present": True, "construction_stage": "structural_frame",
             "stage_prompt_version": version}
    assert derive_progress(older, newer, "2026-01-01", "2026-03-01")[0] == "progressed"
