"""The per-floor reading, and the one rule that makes it worth having.

`construction_stage` gives one rung for a whole building. On a multi-storey site
that answer is wrong in one of two directions, and which one depends on how you
collapse the floors — so the collapse is the thing worth pinning down:

  * **the headline is the topmost floor with work OUTSTANDING**, and a completed
    lower floor is dropped. Not `later_stage` over the rungs: on the ladder
    `plaster_finishing` outranks `structural_frame`, so a plastered ground floor
    would outvote a frame going up two floors above it;
  * an empty array falls back to the whole-building rung and SAYS so in `basis`,
    because every image ingested before this field existed goes down that path;
  * an observation is never clamped to the estimate, and a missing estimate never
    suppresses a reading.

The floor-count half is `project_floors`, and what is pinned there is that
`total_floor` is a foreign key and `noofFloor` is not the answer — both measured
against the live CRM, both easy to get backwards from the column names alone.
"""
import pytest

from app.core.floor_stage import FloorRow, normalise_floors, resolve
from app.core.floor_stage_source import GATE_SQL, PASSED_FRAUD, candidates
from app.core.project_floors import choose, decode_floors
from app.core.scene_record import normalise, to_row


def floor(index, stage="structural_frame", complete=False, evidence=None):
    return {
        "floor_index": index,
        "stage": stage,
        "work_complete": complete,
        "evidence": evidence,
    }


# --- the rule ---------------------------------------------------------------------


def test_the_headline_is_the_topmost_floor_with_work_outstanding():
    """The request's own example: six estimated, four floors up, walls going.

    `floor_index` 3 is the fourth floor — ground is 0 — so `floors_observed` is 4
    and the headline names the 3rd floor. Both numbers are on the answer because
    "four floors up" and "the 3rd floor" are the same fact counted two ways and a
    reader will want whichever one their form asks for.
    """
    reading = resolve(
        [
            floor(0, "plaster_finishing", complete=True),
            floor(1, "plaster_finishing", complete=True),
            floor(2, "slab_cast", complete=True),
            floor(3, "structural_frame"),
        ],
        whole_building_stage="plaster_finishing",
        floors_estimated=6,
    )

    assert reading.stage == "structural_frame"
    assert reading.floor == 3
    assert reading.floors_observed == 4
    assert reading.floors_estimated == 6
    assert reading.basis == "floor_stages"
    assert reading.label == "3rd floor of 6 estimated -- structural frame"


def test_a_finished_lower_floor_does_not_outvote_the_frame_above_it():
    """**The load-bearing test.** This is why the rule is not `later_stage`.

    A plastered ground floor is further along the ladder than a bare second-floor
    frame. Collapsing by rung reports the site as being at `plaster_finishing` —
    nearly finished — on the strength of the part of it that was done first.
    """
    reading = resolve(
        [floor(0, "plaster_finishing", complete=True), floor(2, "structural_frame")],
        whole_building_stage="plaster_finishing",
        floors_estimated=3,
    )

    assert reading.stage == "structural_frame"
    assert reading.floor == 2
    assert "left out of the headline" in reading.note


def test_completed_floors_are_only_dropped_when_something_higher_is_going():
    """A finished ground floor with nothing above it IS where the site is."""
    reading = resolve([floor(0, "plaster_finishing", complete=True)], floors_estimated=1)

    assert reading.stage == "plaster_finishing"
    assert reading.floor == 0
    assert reading.label == "ground floor of 1 estimated -- plaster finishing"
    assert "Every floor read as finished" in reading.note


def test_every_floor_finished_is_a_reading_and_not_a_gap():
    reading = resolve(
        [floor(0, "complete", complete=True), floor(1, "complete", complete=True)],
        floors_estimated=2,
    )

    assert reading.stage == "complete"
    assert reading.floor == 1
    assert reading.basis == "floor_stages"


def test_work_complete_wins_over_the_rung():
    """The flag was asked specifically about outstanding work; the rung is a
    summary. A floor at `complete` that the model also said has work outstanding
    is treated as outstanding, because that is what the narrower field said."""
    rows = normalise_floors([floor(1, "complete", complete=False)])

    assert rows[0].outstanding is True


# --- the fallback and the absences ------------------------------------------------


def test_no_per_floor_rows_falls_back_to_the_whole_building_and_says_so():
    """Every image ingested before `floor_stages` existed takes this path, so it
    is a first-class outcome and not a degradation. `basis` is what tells the two
    apart on a stored row."""
    reading = resolve([], whole_building_stage="slab_cast", floors_estimated=4)

    assert reading.stage == "slab_cast"
    assert reading.floor is None
    assert reading.basis == "construction_stage"
    assert reading.floors_observed is None
    # `slab cast` and not `roof slab`: this fallback reads the building as a
    # whole and places no floor, so there is no index to measure against the
    # plan and nothing can say whether the slab is the roof. See
    # `floor_stage._roof_call`.
    assert reading.label == "slab cast"
    assert reading.is_roof is None


@pytest.mark.parametrize("fallback", [None, "", "indeterminate", "renovation",
                                      "not_a_construction_site"])
def test_nothing_readable_reports_no_stage_rather_than_a_guess(fallback):
    reading = resolve([], whole_building_stage=fallback, floors_estimated=4)

    assert reading.basis == "none"
    assert reading.stage == ""
    assert "missing evidence and not a finding" in reading.note


def test_a_missing_estimate_never_suppresses_the_reading():
    """154,310 of the 418,327 dealers in `dealerhistory` have no project row. The
    floor and the rung still resolve; only the "of N" is absent."""
    reading = resolve([floor(1, "plinth")], floors_estimated=None)

    assert reading.stage == "plinth"
    assert reading.floor == 1
    assert reading.floors_estimated is None
    assert reading.label == "1st floor -- plinth"


def test_a_zero_estimate_is_absent_and_not_a_zero_floor_building():
    """The CRM stores "not answered" as `total_floor = 0` — 50,862 rows of it."""
    assert resolve([floor(0)], floors_estimated=0).floors_estimated is None


def test_building_beyond_the_estimate_is_reported_and_not_clamped():
    """The estimate was captured at IHB creation and is the older of the two
    facts. A building that grew is a building that grew."""
    reading = resolve([floor(4, "slab_cast")], floors_estimated=2)

    assert reading.floors_observed == 5
    assert reading.floors_estimated == 2
    assert reading.beyond_estimate is True
    assert "not corrected here" in reading.note


# --- reading the array itself -----------------------------------------------------


def test_a_floor_with_no_index_is_dropped_and_not_filed_on_the_ground():
    """Filing an unplaced reading at 0 would put it on the one floor a photograph
    from the road can always see."""
    assert normalise_floors([{"stage": "slab_cast"}, floor(2)]) == [
        FloorRow(floor_index=2, stage="structural_frame")
    ]


def test_duplicate_floors_resolve_towards_the_less_finished_reading():
    """Two entries for one floor mean the model disagreed with itself. Taking the
    more advanced of the two would let a contradiction advance a site."""
    rows = normalise_floors(
        [floor(2, "plaster_finishing", complete=True), floor(2, "structural_frame")]
    )

    assert len(rows) == 1
    assert rows[0].stage == "structural_frame"
    assert rows[0].work_complete is False


def test_the_rows_come_back_ground_floor_first():
    rows = normalise_floors([floor(3), floor(0), floor(1)])

    assert [row.floor_index for row in rows] == [0, 1, 3]


def test_a_basement_is_not_a_storey():
    """A house with a basement and a ground floor is one floor tall with a hole
    under it. Counting the hole would make it two."""
    reading = resolve([floor(-1, "excavation_foundation"), floor(0, "plinth")])

    assert reading.floors_observed == 1
    assert reading.floor == 0


def test_only_a_basement_gives_no_floor_count_but_still_a_reading():
    reading = resolve([floor(-1, "excavation_foundation")])

    assert reading.floors_observed is None
    assert reading.stage == "excavation_foundation"
    assert reading.label.startswith("basement 1")


def test_floors_observed_counts_from_the_highest_and_not_from_the_rows():
    """A photograph that showed the ground floor and the third saw a building of
    at least four floors, not of two."""
    assert resolve([floor(0), floor(3)]).floors_observed == 4


def test_a_completed_floor_above_the_working_one_is_reported_as_out_of_order():
    """You do not finish the third floor and go back to the second. Reported
    rather than corrected: which row is wrong is not ours to say."""
    reading = resolve([floor(1, "structural_frame"), floor(3, "complete", complete=True)])

    assert reading.floor == 1
    assert "out of order" in reading.note


def test_the_array_reads_back_from_json_as_it_went_in():
    """`image_scenes` stores it as JSON in a TEXT cell — a delimited cell cannot
    carry an array of objects, and `"; ".join` over dicts writes Python reprs."""
    rows = [floor(0, "plinth", complete=True, evidence="base course cast"), floor(1)]
    stored = to_row({"image_id": "img-1", "floor_stages": rows})["floor_stages"]

    assert isinstance(stored, str) and stored.startswith("[{")
    assert normalise({"floor_stages": stored})["floor_stages"] == rows
    # And resolving works straight off the stored string, which is how a
    # re-resolution over saved rows reads it.
    assert resolve(stored).floor == 1


@pytest.mark.parametrize("broken", ["", "not json", "{]", None, 7, "null"])
def test_an_unparseable_array_is_empty_rather_than_an_error(broken):
    """One malformed field of eighty must not cost the other seventy-nine."""
    assert normalise_floors(broken) == []


# --- the floor count, from the CRM ------------------------------------------------


def candidate(**over):
    row = {
        "dealer_id": "233167674",
        "account_type_id": 10,
        "project_id": 422943,
        "project_date": "2026-07-30",
        "total_floor_raw": 7,
        "noof_floor": 5,
        "pro_current_status": 7,
        "latitude": 22.5,
        "longitude": 88.3,
        "floors_estimated": 4,
        "floors_label": "4 Floors[G+3]",
    }
    row.update(over)
    return row


def test_total_floor_is_decoded_and_never_read_as_a_count():
    """**Measured on the live CRM.** `total_floor`'s value set is exactly
    {0,4,5,6,7,9,10} — the id set of the floor rows in `stages_construction_tbl` —
    so id 7 is `4 Floors[G+3]`, four floors. Reading the 7 as a count would report
    a four-floor plan as a seven-floor one."""
    assert decode_floors(candidate()) == 4
    assert decode_floors(candidate(total_floor_raw=10, floors_estimated=6)) == 6


def test_an_unresolvable_total_floor_is_absent_rather_than_passed_through():
    """`total_floor = 0` is "not answered" on 50,862 rows, and an id the stage
    table does not carry resolves to nothing. Neither is a floor count."""
    assert decode_floors(candidate(total_floor_raw=0, floors_estimated=None)) is None
    assert decode_floors(candidate(floors_estimated=0)) is None


def test_noof_floor_is_available_but_not_the_default():
    """It disagrees with `total_floor` constantly — 93,120 rows carry
    `total_floor = 4` (one floor) beside `noofFloor = 4` — and its mean drifted
    from 1.87 in 2019 to 4.15 in 2026, which is a changed form default. Carried so
    the choice can be audited; never the default."""
    assert decode_floors(candidate(), column="noof_floor") == 5
    assert decode_floors(candidate(), column="total_floor") == 4
    assert decode_floors(candidate()) == 4


def test_one_project_needs_no_choosing():
    answer = choose([candidate()])

    assert answer.basis == "only"
    assert answer.floors_estimated == 4
    assert answer.project_count == 1


def test_several_projects_are_matched_on_the_ground_when_a_fix_allows_it():
    """An account is not a site: dealer 2119875 is attached to 129 projects. Only
    the fix can say which one this photograph is of."""
    near = candidate(project_id=1, latitude=22.5001, longitude=88.3001, floors_estimated=2)
    far = candidate(project_id=2, latitude=25.0, longitude=90.0, floors_estimated=6)
    answer = choose([far, near], 22.5, 88.3)

    assert answer.basis == "fix"
    assert answer.project_id == 1
    assert answer.floors_estimated == 2
    assert answer.distance_m is not None and answer.distance_m < 150


def test_with_no_usable_fix_the_most_recent_wins_and_says_it_is_weak():
    """`visit_db` orders them newest first. A floor estimate picked out of 129 is
    barely evidence and the message has to say so."""
    answer = choose([candidate(project_id=1), candidate(project_id=2)])

    assert answer.basis == "recent"
    assert answer.project_id == 1
    assert answer.project_count == 2
    assert "weak evidence" in answer.message


def test_a_project_outside_the_site_radius_is_not_this_site():
    answer = choose([candidate(latitude=25.0, longitude=90.0)], 22.5, 88.3)

    assert answer.basis in ("only", "recent")
    assert answer.distance_m is None


def test_no_project_row_is_an_answer_and_not_an_error():
    answer = choose([])

    assert answer.basis == "none"
    assert answer.floors_estimated is None
    assert "no project row" in answer.message


def test_the_crm_declaration_is_carried_and_never_used_to_read_a_stage():
    """`proCurrentStatus` is what a field officer typed. Recorded beside the
    reading so a disagreement is visible; never an input to it."""
    answer = choose([candidate(pro_current_status=7)])

    assert answer.pro_current_status == 7
    reading = resolve([floor(1, "plinth")], floors_estimated=answer.floors_estimated)
    # The declaration says the 3rd floor; the photograph says the 1st. The reading
    # follows the photograph, and the two are kept side by side on the row.
    assert reading.floor == 1


# --- the gate: what is allowed in at all -------------------------------------------
#
# Four cases, and each one is a decision somebody could reasonably get backwards.
# A fake database rather than the real one: the gate is SQL plus a veto, and what
# is worth pinning is the veto and the dedup, not that Postgres can run a JOIN.


class FakeRecordDb:
    """The four reads `candidates` makes, answered from one list of comparisons.

    Every one is DERIVED from `comparisons` rather than hand-fed, which is what
    makes the fake worth having: adding a `suspected` row to a test gets that
    photograph's fraud veto for free, exactly as the live table would, instead of
    the test having to remember to declare the veto separately and being wrong in
    a way that looks like a pass.

    `disapproved` stays an explicit argument. A cross can sit on a comparison the
    gate's own SELECT never returns, and being able to say so is the point of the
    test that covers it.
    """

    def __init__(self, comparisons, disapproved=()):
        self.comparisons = comparisons
        self.disapproved = list(disapproved)
        self.queries = []
        self._submission_scope_tables = {"image_reviews"}

    def ensure_table(self, table, ddl):
        """This fake models rows only; real migrations run in PostgreSQL regressions."""
        return None

    def _ids_where(self, ok):
        return [
            {"left_image_id": row.get("left_image_id")}
            for row in self.comparisons
            if ok(row) and str(row.get("left_image_id") or "").strip()
        ]

    def select(self, sql, params=None):
        self.queries.append(sql)
        if "FROM submission_verdicts" in sql or "SELECT image_id, reviewer FROM image_reviews" in sql:
            return []
        if "a.approved = 0" in sql:
            return [{"left_image_id": one} for one in self.disapproved]
        if "a.approved = 1 AND" in sql:
            return [
                {"left_image_id": row.get("left_image_id"), "reviewer": row.get("reviewer")}
                for row in self.comparisons
                if row.get("approved") == 1
            ]
        if "LOWER(fraud)" in sql:
            return self._ids_where(
                lambda row: str(row.get("fraud", "")).lower() in ("fraud", "suspected")
            )
        # The gate itself. The fake applies the WHERE in Python so the rows a
        # real database would return are the rows returned here.
        #
        # **`judged` is not consulted, and that is the gate's current rule.** It
        # was, and requiring it excluded exactly the cleanly judged uploads: layer
        # three writes its answer onto the one comparison it names and its
        # ordinary outcome is to name none. The fraud test is no longer here
        # either -- it moved to `_fraudulent_images`, per photograph, which is why
        # this fake now answers four reads instead of two.
        return [
            row
            for row in self.comparisons
            if str(row.get("left_image_id") or "").strip()
            and row.get("approved") in (1, None)
        ]


def comparison(image_id, **over):
    row = {
        "comparison_id": "c" + image_id,
        "compared_at": "2026-08-01 09:00:00",
        "left_image_id": image_id,
        "left_url": f"https://x.invalid/{image_id}.jpg",
        "left_dealer_id": "233167674",
        "left_visit_date": "2026-07-30",
        "fraud": "no_evidence",
        "verdict": "close",
        "judged": 1,
        "approved": None,
        "reviewer": None,
        "decided_at": None,
    }
    row.update(over)
    return row


def test_a_judged_upload_with_no_fraud_finding_is_admitted():
    got = candidates(db=FakeRecordDb([comparison("img-a")]))

    assert [one.image_id for one in got] == ["img-a"]
    assert got[0].passed_gate == "model_pass"


@pytest.mark.parametrize("fraud", ["fraud", "suspected"])
def test_a_fraud_finding_keeps_the_photograph_out(fraud):
    """Reading a stage off a photograph we believe was reused would put a
    fabricated timeline on a real site: somebody else's floor, this visit's date."""
    assert candidates(db=FakeRecordDb([comparison("img-a", fraud=fraud)])) == []


@pytest.mark.parametrize("judged", [None, 0, 1])
def test_the_gate_does_not_look_at_judged_at_all(judged):
    """**This test asserted the opposite, and the opposite was a bug.**

    It required `judged = 1`, reading NULL as "layer three never ran" and 0 as
    "it ran and could not answer". The second reading is wrong. Layer three makes
    ONE call per upload and writes its answer onto the ONE comparison it named,
    and its documented ordinary outcome is to name no candidate -- so an upload the
    judge examined and CLEARED carries 0 on every row it has. The rule excluded
    exactly the clean uploads it was meant to admit: 35 rows on the live table
    carry `judged = 1` against 461 that do not.

    What replaced it is "compared, and nothing said fraud", so all three values
    are admitted alike and the column is not consulted.
    """
    got = candidates(db=FakeRecordDb([comparison("img-a", judged=judged)]))

    assert [one.image_id for one in got] == ["img-a"]
    assert "judged" not in GATE_SQL


def test_a_tick_lifts_the_fraud_veto_and_a_cross_still_outranks_it():
    """A person outranks the model in BOTH directions, and the two vetoes are not
    symmetrical about that.

    The fraud veto is per photograph, so once it moved out of the WHERE clause it
    started firing before the approval was read and quietly cancelled the tick --
    every `suspected` photograph a reviewer had cleared was dropped, which is the
    one case the `a.approved = 1` branch exists for. The tick lifts it.

    A cross does not get the same treatment: it is applied after, and is not
    lifted by anything. Two reviewers disagreeing resolves the safe way round.
    """
    ticked = FakeRecordDb([
        comparison("img-a", comparison_id="c1", fraud="suspected"),
        comparison("img-a", comparison_id="c2", fraud="suspected", approved=1,
                   reviewer="ho"),
    ])
    got = candidates(db=ticked)
    assert [one.image_id for one in got] == ["img-a"]
    assert got[0].passed_gate == "ho_approved"

    # Same photograph, same tick, plus a cross on some other comparison of it.
    crossed = FakeRecordDb(
        [
            comparison("img-a", comparison_id="c1", fraud="suspected", approved=1,
                       reviewer="ho"),
            comparison("img-a", comparison_id="c2", approved=0, reviewer="ho2"),
        ],
        disapproved=["img-a"],
    )
    assert candidates(db=crossed) == []


def test_indeterminate_is_admitted_because_it_is_missing_evidence():
    """It means the judge could not say, which is not a finding against the
    photograph. Excluding it would throw away every upload with a thin dossier."""
    got = candidates(db=FakeRecordDb([comparison("img-a", fraud="indeterminate")]))

    assert [one.image_id for one in got] == ["img-a"]


def test_a_reviewers_tick_overrules_the_model():
    """A `suspected` row a person cleared comes through. That is the whole point
    of the tick."""
    got = candidates(
        db=FakeRecordDb([comparison("img-a", fraud="suspected", approved=1,
                                    reviewer="ho")])
    )

    assert [one.image_id for one in got] == ["img-a"]
    assert got[0].passed_gate == "ho_approved"
    assert got[0].approved is True
    assert got[0].approved_by == "ho"


def test_a_reviewers_cross_vetoes_the_photograph_and_not_just_that_pair():
    """**The hole this closes.** One upload is compared against every candidate in
    its dossier, so it can carry a cross on one comparison and a clean model
    verdict on another. Admitting it on the second lets the pipeline route around
    the person who looked at it."""
    db = FakeRecordDb(
        [comparison("img-a", comparison_id="c1", approved=0),
         comparison("img-a", comparison_id="c2")],
        disapproved=["img-a"],
    )

    assert candidates(db=db) == []


def test_one_photograph_is_one_candidate_however_many_verdicts_it_carries():
    """Fifteen passed comparisons of one upload are still one photograph with one
    stage. The newest wins, and its id is recorded as the row that let it in."""
    got = candidates(
        db=FakeRecordDb([
            comparison("img-a", comparison_id="new", compared_at="2026-08-09 09:00:00"),
            comparison("img-a", comparison_id="old", compared_at="2026-01-01 09:00:00"),
        ])
    )

    assert len(got) == 1
    assert got[0].comparison_id == "new"


def test_an_unreadable_approvals_table_fails_closed_and_reports_failure():
    """An unreadable veto cannot authorize a stage; the worker must retry."""

    class Broken(FakeRecordDb):
        def select(self, sql, params=None):
            if "a.approved = 0" in sql:
                from app.core.record_db import RecordDatabaseError

                raise RecordDatabaseError("approvals unavailable")
            return super().select(sql, params)

    failures = []
    got = candidates(db=Broken([comparison("img-a")]), failures=failures)

    assert got == []
    assert failures == ["approvals unavailable"]


# --- the schema is written down twice, and has to agree ----------------------------
#
# `scripts/stage_init.sql` is what an admin runs; `floor_stage_record`'s generated
# DDL is what the application creates on a fresh install. They are the same two
# tables written twice, and they drifted once already: the questionnaire grew a
# field, the module's CREATE TABLE grew a column, and the migration did not. This
# is `test_record_db.py`'s parity check, for the stage database.


def _ddl_columns(text, table):
    """The (name, definition) pairs one CREATE TABLE declares. Comments dropped."""
    import re

    match = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \((.*?)\n\);", text, re.S)
    assert match, f"{table} is not created in this SQL"
    found = set()
    for line in match.group(1).splitlines():
        line = line.strip().rstrip(",")
        if not line or line.startswith("--") or line.startswith("PRIMARY KEY"):
            continue
        name, _, rest = line.partition(" ")
        found.add((name, re.sub(r"\s+", " ", rest).strip()))
    return found


@pytest.mark.parametrize("table", ["floor_readings", "project_floors"])
def test_the_stage_migration_and_the_module_define_the_same_table(table):
    from pathlib import Path

    from app.core import floor_stage_record as store

    migration = Path(__file__).resolve().parents[1] / "scripts" / "stage_init.sql"
    assert migration.exists(), f"{migration} is missing"
    module_ddl = {
        "floor_readings": store.CREATE_FLOOR_READINGS_SQL,
        "project_floors": store.CREATE_PROJECT_FLOORS_SQL,
    }[table]

    assert _ddl_columns(migration.read_text(encoding="utf-8"), table) == _ddl_columns(
        module_ddl, table
    ), (
        f"{table} differs between stage_init.sql and floor_stage_record. Change both, "
        "or the application's ensure_table and the admin's migration will disagree "
        "about the columns."
    )


def test_every_field_the_runner_writes_has_a_column_to_land_in():
    """The other half of the same drift, and the one that fails SILENTLY.

    `to_floor_reading_row` walks `FLOOR_READINGS_COLUMNS`, so a key the runner puts
    on a reading that is not a column is dropped on write with no error at all.
    That is how `passed_gate`, `approved` and `approved_by` were being thrown away.
    """
    from app.core.floor_stage_record import FLOOR_READINGS_COLUMNS

    # Every key `floor_stage_source.run` assembles onto a reading.
    written = {
        "image_id", "source_url", "comparison_id", "dealer_id", "visit_date",
        "project_id", "floors_estimated", "floor_estimate_raw", "floor_estimate_alt",
        "project_count", "crm_current_stage", "floors_observed", "headline_floor",
        "headline_stage", "headline_basis", "beyond_estimate", "floor_stages",
        "whole_building_stage", "note", "passed_gate", "approved", "approved_by",
    }
    missing = sorted(written - set(FLOOR_READINGS_COLUMNS))

    assert not missing, f"the runner writes {missing}, which floor_readings cannot store"


# --- is this slab the roof? ------------------------------------------------------
#
# The rung `slab_cast` deliberately says only that a slab is being cast. Whether
# that slab is the ROOF is positional, not visual -- a slab over the second floor
# of a planned G+3 and a slab that is the roof are the same photograph -- so it is
# resolved here, from the CRM's own floor count, and only where that count exists.
#
# `is_roof` is three-state and the None is the honest majority: 50,862 of 382,189
# project rows carry no plan at all (13.3%), and on those the question cannot be
# answered by anything. None must never render as "not the roof".


def _slab(floor_index):
    """One floor with a slab going on at it, and work still outstanding."""
    return [{"floor_index": floor_index, "stage": "slab_cast", "work_complete": False}]


def test_the_top_planned_floor_makes_the_slab_a_roof():
    """G+3 is four floors, so floor_index 3 is the top one and its slab is the roof.

    The indexing is the whole rule and it is easy to get wrong by one:
    `floor_index` counts from the ground at 0, `floors_estimated` is a count that
    includes the ground floor, so the top floor is `floors_estimated - 1`.
    """
    reading = resolve(_slab(3), floors_estimated=4)

    assert reading.is_roof is True
    assert reading.rung_label == "roof slab"
    assert "roof slab" in reading.label


def test_a_slab_below_the_top_is_a_floor_slab_and_says_so():
    """The case the old `roof_slab` rung got wrong on every building still going up."""
    reading = resolve(_slab(1), floors_estimated=4)

    assert reading.is_roof is False
    assert reading.rung_label == "floor slab"


def test_with_no_plan_the_slab_is_neither_and_the_wording_stays_neutral():
    """13.3% of projects. The reading must not guess, and must not read as a no."""
    reading = resolve(_slab(1), floors_estimated=None)

    assert reading.is_roof is None
    assert reading.rung_label == "slab cast"
    assert "roof" not in reading.label


def test_a_build_past_its_plan_cannot_be_told_where_its_top_is():
    """A plan already proved wrong about the height cannot say where the top is.

    Three floors standing against an estimate of two is a finding about the
    ESTIMATE -- `beyond_estimate` carries it -- and answering `True` here would
    put a roof on a building that may have three more storeys coming.
    """
    reading = resolve(_slab(3), floors_estimated=2)

    assert reading.is_roof is None
    assert reading.beyond_estimate is True
    assert reading.rung_label == "slab cast"


def test_a_rung_that_is_not_a_slab_is_never_a_roof():
    """False would be a claim about a slab that is not in the photograph at all."""
    rows = [{"floor_index": 2, "stage": "structural_frame", "work_complete": False}]
    reading = resolve(rows, floors_estimated=4)

    assert reading.is_roof is None
    assert reading.rung_label == "structural frame"


def test_the_roof_call_is_carried_on_the_answer():
    """Both the flag and the wording, so a screen need not re-derive either."""
    answer = resolve(_slab(3), floors_estimated=4).to_dict()

    assert answer["is_roof"] is True
    assert answer["rung_label"] == "roof slab"
    assert answer["stage"] == "slab_cast", "the stored rung stays neutral"
