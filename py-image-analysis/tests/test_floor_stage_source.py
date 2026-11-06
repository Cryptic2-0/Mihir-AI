"""Unit tests for the stage detection verdict gate and source runner."""
from unittest.mock import MagicMock, patch

import pytest

from app.core.floor_stage_source import (
    GATE_SQL,
    PASSED_FRAUD,
    Candidate,
    RunReport,
    candidates,
    run,
)
from app.core.project_floors import ProjectFloors


def gate_db(comparisons, disapproved=(), fraudulent=()):
    """A fake record database that answers the gate's THREE reads separately.

    `candidates` makes four: the gate itself, one indexed lookup of every
    photograph some comparison of which carries a fraud finding
    (`_fraudulent_images`), one of every photograph a reviewer has ticked
    (`_approved_images`, which lifts that veto), and one of every photograph a
    reviewer has crossed (`_disapproved_images`). A `MagicMock` whose `select.return_value` is a single
    list answers all three with the same rows, so both veto reads see comparison
    rows and veto every photograph in them — which is a property of the mock and
    not of the gate. Routing on the SQL leaves each veto empty unless a test asks
    for it.

    This helper knew about two reads when the gate applied its fraud test in the
    WHERE clause. Moving that test out to a per-photograph veto added the third,
    and an unrouted third read is not a wrong answer but an empty one: every
    candidate vetoed, every assertion `== []`.
    """
    db = MagicMock()

    def route(sql, params=None):
        if "FROM submission_verdicts" in sql or "SELECT image_id, reviewer FROM image_reviews" in sql:
            return []
        if "a.approved = 0" in sql:
            return [{"left_image_id": one} for one in disapproved]
        if "a.approved = 1 AND" in sql:
            return [
                {"left_image_id": row.get("left_image_id"), "reviewer": row.get("reviewer")}
                for row in comparisons
                if row.get("approved") in (True, 1)
            ]
        if "LOWER(fraud)" in sql:
            return [{"left_image_id": one} for one in fraudulent]
        # The gate read, honouring `image_ids` when the caller passed it. A fake
        # that ignored the IN clause would answer a narrowed gate with every row
        # and make a broken filter look like a working one.
        if "c.left_image_id IN (" in sql:
            asked = set(params or [])
            return [row for row in comparisons if row.get("left_image_id") in asked]
        return comparisons

    db.select.side_effect = route
    return db


def test_candidates_filtering_and_deduping():
    # 3 comparison rows: 2 for same upload img-1, 1 for img-2
    comparisons = [
        {
            "comparison_id": "comp-1",
            "compared_at": "2026-08-20T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "left_visit_date": "2026-08-20",
            "fraud": "no_evidence",
            "verdict": "similar",
        },
        {
            "comparison_id": "comp-2",
            "compared_at": "2026-08-19T10:00:00",
            "left_image_id": "img-1",  # duplicate candidate
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "left_visit_date": "2026-08-19",
            "fraud": "indeterminate",
            "verdict": "unlikely",
        },
        {
            "comparison_id": "comp-3",
            "compared_at": "2026-08-18T10:00:00",
            "left_image_id": "img-2",
            "left_url": "https://example.com/2.jpg",
            "left_dealer_id": "D2",
            "left_visit_date": "2026-08-18",
            "fraud": "no_evidence",
            "verdict": "unlikely",
        },
    ]
    mock_db = gate_db(comparisons)

    found = candidates(db=mock_db)
    assert len(found) == 2
    assert found[0].image_id == "img-1"
    assert found[0].comparison_id == "comp-1"  # newest comparison won
    assert found[1].image_id == "img-2"


def test_run_empty_candidates():
    mock_db = MagicMock()
    mock_db.select.return_value = []

    report = run(record_db=mock_db, store=False)
    assert report.candidates == 0
    assert report.read == 0
    assert report.written == 0
    assert "No upload has both reached a verdict" in report.message


def test_run_orchestration_flow():
    comparisons = [
        {
            "comparison_id": "comp-1",
            "compared_at": "2026-08-20T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "left_visit_date": "2026-08-20",
            "fraud": "no_evidence",
            "verdict": "unlikely",
        },
        {
            "comparison_id": "comp-2",
            "compared_at": "2026-08-20T10:00:00",
            "left_image_id": "img-2",
            "left_url": "https://example.com/2.jpg",
            "left_dealer_id": "D2",
            "left_visit_date": "2026-08-20",
            "fraud": "no_evidence",
            "verdict": "unlikely",
        },
    ]
    mock_db = gate_db(comparisons)

    mock_scene_store = MagicMock()
    mock_scene_store.get_many.return_value = {
        "img-1": {
            "image_id": "img-1",
            "construction_present": True,
            "floor_stages": [
                {"floor_index": 0, "stage": "complete", "work_complete": True},
                {"floor_index": 1, "stage": "structural_frame", "work_complete": False},
            ],
            "construction_stage": "structural_frame",
        },
        "img-2": {
            "image_id": "img-2",
            "construction_present": False,  # Not construction -> should drop
        },
    }

    mock_visit_db = MagicMock()
    mock_visit_db.floor_estimate_candidates.return_value = {
        "D1": [
            {
                "dealer_id": "D1",
                "project_id": 101,
                "project_date": "2026-01-01",
                "total_floor_raw": 7,
                "floors_estimated": 4,
                "noof_floor": 4,
                "pro_current_status": 7,
            }
        ]
    }

    mock_reading_store = MagicMock()

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True):
        report = run(
            limit=10,
            store=True,
            record_db=mock_db,
            scene_store=mock_scene_store,
            visit_db=mock_visit_db,
            reading_store=mock_reading_store,
        )

    assert report.candidates == 2
    assert report.read == 2
    assert report.written == 1
    assert report.dropped.get("not_construction") == 1
    assert len(report.readings) == 1

    reading = report.readings[0]
    assert reading["image_id"] == "img-1"
    assert reading["headline_floor"] == 1
    assert reading["headline_stage"] == "structural_frame"
    assert reading["floors_estimated"] == 4
    assert reading["floors_observed"] == 2
    assert reading["passed_gate"] == "model_pass"
    assert mock_reading_store.put.called
    # When it was read, so "newest first" means something on the screen.
    assert reading["read_at"]
    # `floor_readings` has no verdict or fraud column: the keys were dropped on
    # write and only ever reached a dry run. `comparison_id` is the join.
    assert "verdict" not in reading and "fraud" not in reading


def test_candidates_ho_approved_and_disapproved():
    # 3 rows:
    # 1. Model said suspected fraud, but HO approved -> admitted as ho_approved
    # 2. Model said no_evidence fraud, but HO disapproved -> NOT admitted
    # 3. Model said no_evidence fraud, HO not reviewed -> admitted as model_pass
    #
    # Row 2 is the one worth being careful about. The real `GATE_SQL` never
    # returns it -- `a.approved = 0` satisfies neither branch of its WHERE -- but
    # this fake does not apply a WHERE, so the row reaches `candidates` and the
    # rejection has to hold on the VALUE as well as in the SQL. It does, and that
    # is what this asserts: a reviewer's cross outranks the model's pass.
    comparisons = [
        {
            "comparison_id": "comp-ho-ok",
            "compared_at": "2026-08-22T10:00:00",
            "left_image_id": "img-ho-1",
            "left_url": "https://example.com/ho1.jpg",
            "left_dealer_id": "D1",
            "fraud": "suspected",
            "verdict": "similar",
            "approved": True,
            "reviewer": "HO_Officer",
        },
        {
            "comparison_id": "comp-ho-no",
            "compared_at": "2026-08-21T10:00:00",
            "left_image_id": "img-ho-2",
            "left_url": "https://example.com/ho2.jpg",
            "left_dealer_id": "D2",
            "fraud": "no_evidence",
            "verdict": "unlikely",
            "approved": False,
            "reviewer": "HO_Officer",
        },
        {
            "comparison_id": "comp-model",
            "compared_at": "2026-08-20T10:00:00",
            "left_image_id": "img-model-3",
            "left_url": "https://example.com/m3.jpg",
            "left_dealer_id": "D3",
            "fraud": "no_evidence",
            "verdict": "unlikely",
            "approved": None,
            "reviewer": None,
        },
    ]
    mock_db = gate_db(comparisons)

    found = candidates(db=mock_db)
    # Two, not three: the disapproved upload is not admitted.
    assert [one.image_id for one in found] == ["img-ho-1", "img-model-3"]
    assert "img-ho-2" not in [one.image_id for one in found]

    assert found[0].passed_gate == "ho_approved"
    assert found[0].approved is True
    assert found[0].approved_by == "HO_Officer"

    assert found[1].passed_gate == "model_pass"
    assert found[1].approved is None


def test_a_cross_on_one_pair_vetoes_the_photograph_on_every_other():
    """One upload is compared against every candidate in its dossier, so it can
    carry a cross on one comparison and a clean model verdict on another.
    Admitting it on the second would let the pipeline route around the person who
    looked at it, so the veto is per PHOTOGRAPH and not per pair."""
    comparisons = [
        {
            "comparison_id": "comp-clean",
            "compared_at": "2026-08-22T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "fraud": "no_evidence",
            "verdict": "unlikely",
            "approved": None,
            "reviewer": None,
        },
    ]
    # The cross lives on a different comparison of the same photograph, which the
    # gate's own SELECT never returns.
    found = candidates(db=gate_db(comparisons, disapproved=["img-1"]))

    assert found == []


def test_a_fraud_finding_on_one_pair_vetoes_the_photograph_on_every_other():
    """The fraud test is per PHOTOGRAPH, for the reason the disapproval veto is.

    One upload is compared against every candidate in its dossier, so it can carry
    `no_evidence` on fourteen pairs and `suspected` on the fifteenth. Admitting it
    on any of the fourteen would put a fabricated timeline on a real site: the
    floor would be somebody else's floor and the date would be this visit's.
    """
    comparisons = [
        {
            "comparison_id": "comp-clean",
            "compared_at": "2026-08-22T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "fraud": "no_evidence",
            "verdict": "unlikely",
            "approved": None,
            "reviewer": None,
        },
    ]
    # The finding lives on a different comparison of the same photograph, which
    # this row -- and, on the live table, the gate's own SELECT -- does not carry.
    found = candidates(db=gate_db(comparisons, fraudulent=["img-1"]))

    assert found == []


def test_indeterminate_is_admitted():
    """`indeterminate` is missing evidence about fraud, not a finding against the
    photograph. Excluding it would throw away every upload with a thin dossier."""
    comparisons = [
        {
            "comparison_id": "comp-1",
            "compared_at": "2026-08-22T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "fraud": "indeterminate",
            "verdict": "unlikely",
            "approved": None,
            "reviewer": None,
        },
    ]
    found = candidates(db=gate_db(comparisons))

    assert [one.image_id for one in found] == ["img-1"]
    assert found[0].passed_gate == "model_pass"


def test_the_gate_does_not_require_a_judged_row():
    """A cleanly judged upload has NO row with `judged = 1`, and the gate must
    still admit it.

    Layer three makes one call per upload and writes its answer onto the one
    comparison it named. Its documented ordinary outcome is to name no candidate,
    so an upload the judge examined and cleared carries `judged = 0` on every row
    it has. The old gate tested `judged = 1` and therefore excluded exactly the
    clean uploads it existed to admit -- measured on the live table, 35 rows carry
    it against 461 that do not, and a photograph filed through the Workflow screen
    produced 13 clean comparisons and no reading at all.

    Asserted on `GATE_SQL` as well as through `candidates`: the fake applies no
    WHERE, so a re-added `judged = 1` would not fail the behavioural half.
    """
    comparisons = [
        {
            "comparison_id": "comp-1",
            "compared_at": "2026-08-22T10:00:00",
            "left_image_id": "img-1",
            "left_url": "https://example.com/1.jpg",
            "left_dealer_id": "D1",
            "fraud": "no_evidence",
            "verdict": "different",
            "judged": 0,
            "approved": None,
            "reviewer": None,
        },
    ]
    found = candidates(db=gate_db(comparisons))

    assert [one.image_id for one in found] == ["img-1"]
    assert "judged" not in GATE_SQL


def test_the_gate_sql_excludes_a_reviewers_cross():
    """The veto lives in two places on purpose -- the WHERE clause and the value
    check in `candidates` -- because a veto that lives in exactly one place is one
    edit away from being lost. This asserts the SQL half; the value half is
    asserted by `test_candidates_ho_approved_and_disapproved`, whose fake applies
    no WHERE at all."""
    assert "a.approved = 1 OR a.approved IS NULL" in GATE_SQL
    assert PASSED_FRAUD == ("no_evidence", "indeterminate")


# --- narrowing the gate to named photographs -------------------------------
#
# `image_ids` is what a reviewer's press needs: the gate's answer about THAT
# upload, while they are still looking at it. Without it the only way to act on
# one press was to re-read the whole corpus.


def _row(image_id, comparison_id, fraud="no_evidence", **extra):
    row = {
        "comparison_id": comparison_id,
        "compared_at": "2026-08-20T10:00:00",
        "left_image_id": image_id,
        "left_url": f"https://example.com/{image_id}.jpg",
        "left_dealer_id": "D1",
        "left_visit_date": "2026-08-20",
        "fraud": fraud,
        "verdict": "similar",
    }
    row.update(extra)
    return row


def test_image_ids_narrows_the_gate_to_the_named_photographs():
    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2")])

    found = candidates(image_ids=["img-2"], db=db)

    assert [one.image_id for one in found] == ["img-2"]


def test_an_empty_image_ids_is_no_photographs_and_not_every_photograph():
    """The distinction matters: the caller meant a no-op, not a whole-corpus read."""
    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2")])

    assert candidates(image_ids=[], db=db) == []
    # And nothing was asked of the database at all.
    assert db.select.call_count == 0


def test_none_image_ids_still_reads_the_whole_gate():
    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2")])

    found = candidates(image_ids=None, db=db)

    assert sorted(one.image_id for one in found) == ["img-1", "img-2"]


# --- a review decision settling the stage database --------------------------


class FakeReadingStore:
    """Just enough of `FloorReadingStore` to see what a refresh did to it."""

    def __init__(self, held=()):
        self.rows = {one: {"image_id": one} for one in held}
        self.deleted = []

    def put(self, record):
        self.rows[record["image_id"]] = record
        return record

    def delete(self, image_id):
        self.deleted.append(image_id)
        return self.rows.pop(image_id, None) is not None


def test_a_crossed_photograph_has_its_reading_removed():
    """The mirror of the tick, and it was missing: a cross left the reading up.

    A stage reading of a photograph the gate now refuses is exactly what the gate
    exists to prevent being on screen.
    """
    from app.core.floor_stage_source import refresh_for_image

    db = gate_db([_row("img-1", "comp-1")], disapproved=["img-1"])
    store = FakeReadingStore(held=["img-1"])

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True):
        out = refresh_for_image("img-1", record_db=db, reading_store=store)

    assert out["passed"] is False
    assert out["removed"] is True
    assert store.deleted == ["img-1"]
    assert "img-1" not in store.rows


def test_a_photograph_that_never_had_a_reading_is_not_reported_as_removed():
    from app.core.floor_stage_source import refresh_for_image

    db = gate_db([_row("img-1", "comp-1")], disapproved=["img-1"])
    store = FakeReadingStore()

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True):
        out = refresh_for_image("img-1", record_db=db, reading_store=store)

    assert (out["passed"], out["removed"]) == (False, False)
    assert "had no stage reading" in out["message"]


def test_a_ticked_photograph_gets_a_reading_written():
    """The bug the user reported: pressing Approve put nothing on the screen."""
    from app.core.floor_stage_source import refresh_for_image

    db = gate_db([_row("img-1", "comp-1", fraud="suspected", approved=1, reviewer="head office")])
    store = FakeReadingStore()
    scenes = MagicMock()
    scenes.get_many.return_value = {
        "img-1": {"construction_present": True, "construction_stage": "structural_frame"}
    }

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True), \
            patch("app.core.project_floors.read_floors", return_value={}), \
            patch("app.core.floor_stage_source.read_floors", return_value={}, create=True):
        out = refresh_for_image(
            "img-1",
            record_db=db,
            scene_store=scenes,
            visit_db=MagicMock(details_for_urls=MagicMock(return_value={})),
            reading_store=store,
        )

    assert out["passed"] is True
    assert out["written"] == 1
    assert store.rows["img-1"]["passed_gate"] == "ho_approved"
    assert store.rows["img-1"]["approved_by"] == "head office"


def test_no_image_id_is_a_no_op_and_never_deletes_anything():
    """A comparison with no corpus id must not be read as "delete everything"."""
    from app.core.floor_stage_source import refresh_for_image

    store = FakeReadingStore(held=["img-1"])

    out = refresh_for_image("", record_db=gate_db([]), reading_store=store)

    assert out["written"] == 0 and out["removed"] is False
    assert store.deleted == []
    assert "img-1" in store.rows


# --- the invariant: everything past the gate has a reading ------------------
#
# "Passed the gate" and "has a reading" were two different sets and only a manual
# run ever closed the difference, so a photograph joined the first the moment it
# was compared or ticked and stayed off the screen until somebody pressed Run.


class FakeStageDb:
    """The stage database, answering only the one read `reconcile` makes of it."""

    def __init__(self, held=()):
        self.held = list(held)

    def select(self, sql, params=None):
        assert "FROM floor_readings" in sql
        return [{"image_id": one} for one in self.held]


def reconcile_store(held=()):
    store = FakeReadingStore(held=held)
    store.db = FakeStageDb(held)
    return store


@pytest.fixture(autouse=True)
def _forget_unreadable():
    """The memo is process-local, so a test must not inherit another's."""
    from app.core import floor_stage_source

    floor_stage_source._UNREADABLE.clear()
    floor_stage_source._QUEUED.clear()
    yield
    floor_stage_source._UNREADABLE.clear()
    floor_stage_source._QUEUED.clear()


def _scene_store(*image_ids):
    scenes = MagicMock()
    scenes.get_many.return_value = {
        one: {"construction_present": True, "construction_stage": "structural_frame"}
        for one in image_ids
    }
    return scenes


def _reconcile(db, store, scenes, **kw):
    from app.core.floor_stage_source import reconcile

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True):
        return reconcile(
            record_db=db,
            scene_store=scenes,
            visit_db=MagicMock(details_for_urls=MagicMock(return_value={})),
            reading_store=store,
            **kw,
        )


def test_reconcile_reads_the_photographs_that_pass_and_have_no_reading():
    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2")])
    store = reconcile_store(held=["img-1"])

    out = _reconcile(db, store, _scene_store("img-1", "img-2"))

    assert (out["passed"], out["already"], out["missing"]) == (2, 1, 1)
    assert out["written"] == 1
    assert "img-2" in store.rows


def test_reconcile_does_nothing_when_every_passed_photograph_has_a_reading():
    db = gate_db([_row("img-1", "comp-1")])
    store = reconcile_store(held=["img-1"])

    out = _reconcile(db, store, _scene_store("img-1"))

    assert out["missing"] == 0 and out["written"] == 0
    assert "already has a reading" in out["message"]


def test_reconcile_never_removes_a_reading():
    """It ADDS only, and that asymmetry is the safety property.

    `candidates` fails OPEN on an unreadable record database -- it logs and
    returns nothing -- so a reconcile that also deleted the readings of
    everything absent from that list would wipe the whole stage table on one
    failed query. Removal belongs to `refresh_for_image`, which is told which
    single photograph changed.
    """
    db = gate_db([])  # nothing passes the gate at all
    store = reconcile_store(held=["img-1", "img-2"])

    out = _reconcile(db, store, _scene_store())

    assert out["passed"] == 0
    assert store.deleted == []
    assert set(store.rows) == {"img-1", "img-2"}


def test_a_photograph_that_cannot_be_read_is_not_re_read_on_every_call():
    """Measured: 5 of 48 will never produce a reading, and re-trying them on
    every page load was a permanent 1.2s tax on a screen with nothing to gain."""
    db = gate_db([_row("img-1", "comp-1")])
    store = reconcile_store()
    # No questionnaire for it, so it passes the gate and yields nothing.
    scenes = MagicMock()
    scenes.get_many.return_value = {}

    first = _reconcile(db, store, scenes)
    assert (first["written"], first["skipped"]) == (0, 0)

    second = _reconcile(db, store, scenes)
    assert second["skipped"] == 1
    assert second["missing"] == 1
    assert "already been tried" in second["message"]

    # And an explicit Run gives it another chance.
    forced = _reconcile(db, store, scenes, retry_unreadable=True)
    assert forced["skipped"] == 0


def test_a_reading_that_arrives_later_clears_the_memo():
    db = gate_db([_row("img-1", "comp-1")])
    store = reconcile_store()
    empty = MagicMock()
    empty.get_many.return_value = {}

    _reconcile(db, store, empty)
    _reconcile(db, store, empty)  # remembered as unreadable

    # Its questionnaire lands, and something writes the reading.
    store.db.held.append("img-1")
    out = _reconcile(db, store, _scene_store("img-1"))

    assert (out["missing"], out["skipped"]) == (0, 0)


def test_reconcile_caps_how_many_it_produces_in_one_call():
    rows = [_row(f"img-{n}", f"comp-{n}") for n in range(5)]
    db = gate_db(rows)
    store = reconcile_store()

    out = _reconcile(db, store, _scene_store(*[f"img-{n}" for n in range(5)]), produce=2)

    assert out["missing"] == 5
    assert out["written"] == 2
    assert out["outstanding"] == 3


# --- the hourly safety net adds stage jobs, it does not write readings -------
#
# It used to call `reconcile`, which writes readings itself: past the stage switch,
# past the retries, and never marking the pipeline `staged`. The spec has it add
# the missing stage jobs and leave the reading to the stage worker.


class FakeJobs:
    """`JobStore.add` as the safety net calls it, one pending job per subject."""

    def __init__(self):
        self.added = []
        self.pending = {}

    def add(self, step, *, subject, **fields):
        job = self.pending.setdefault((step, subject), {"step": step, "subject": subject, **fields})
        self.added.append((step, subject, fields))
        return job

    settled = set()

    def stage_settled(self, keys):
        return {key for key in keys if key in self.settled}


class FakePipeline:
    def __init__(self, rows):
        self.rows = rows

    def for_ids(self, image_ids):
        return {one: self.rows[one] for one in image_ids if one in self.rows}


class FakeVisits:
    """`VisitDatabase.details_for_urls`, counting the calls: each uncached one is a
    ~4 s full scan of the CRM's `dealerhistory`."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def details_for_urls(self, urls):
        self.calls.append(list(urls))
        if self.fail:
            raise RuntimeError("the CRM is down")
        return {}


def _queue_missing(db, store, jobs, pipeline, visits=None):
    from app.core.floor_stage_source import queue_missing

    with patch("app.core.floor_stage_record.stage_db_enabled", return_value=True):
        return queue_missing(record_db=db, reading_store=store, jobs=jobs, pipeline=pipeline,
                             visit_db=visits if visits is not None else FakeVisits())


def test_the_safety_net_reads_every_visit_in_batches_before_queuing():
    """Each stage job reads its photo's visit through `details_for_urls([link])`; for a
    link the visit index does not hold that is one full scan per photo. The safety net
    asks for all of them first, in chunks of DB_DETAIL_MAX_URLS, so the process-wide
    cache answers the jobs."""
    rows = [_row(f"img-{n}", f"comp-{n}") for n in range(130)]
    visits = FakeVisits()

    out = _queue_missing(gate_db(rows), reconcile_store(), FakeJobs(), FakePipeline({}), visits)

    assert out["queued"] == 130
    assert [len(batch) for batch in visits.calls] == [64, 64, 2]
    assert sorted(link for batch in visits.calls for link in batch) == sorted(
        f"https://example.com/img-{n}.jpg" for n in range(130))


def test_a_visit_lookup_that_fails_still_queues_the_jobs():
    visits = FakeVisits(fail=True)

    out = _queue_missing(gate_db([_row("img-1", "comp-1")]), reconcile_store(), FakeJobs(),
                         FakePipeline({}), visits)

    assert out["queued"] == 1 and len(visits.calls) == 1


def test_the_safety_net_adds_a_stage_job_for_each_photo_without_a_reading():
    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2"), _row("img-3", "comp-3")])
    store = reconcile_store(held=["img-1"])
    jobs = FakeJobs()
    pipeline = FakePipeline({
        "img-2": {"dh_id": 42, "source_url": "https://example.com/img-2.jpg",
                  "dealer_id": "D1", "post_user": "field user"},
        # No pipeline row: the visit is named by its link, as the feeder names it.
    })

    out = _queue_missing(db, store, jobs, pipeline)

    assert (out["passed"], out["already"], out["missing"], out["queued"]) == (3, 1, 2, 2)
    by_photo = {fields["image_id"]: (step, subject, fields) for step, subject, fields in jobs.added}
    step, subject, fields = by_photo["img-2"]
    assert (step, subject) == ("stage", "dh:42")
    assert (fields["dh_id"], fields["source_url"], fields["dealer_id"], fields["post_user"]) == (
        42, "https://example.com/img-2.jpg", "D1", "field user")
    # The meta shape the feeder starts and the verdict step hands on.
    assert set(fields["meta"]) == {"visit_date", "latitude", "longitude", "location", "source", "review_subject"}
    assert fields["meta"]["visit_date"] == "2026-08-20"
    assert by_photo["img-3"][1] == "url:https://example.com/img-3.jpg"
    # It writes no reading: that is the stage worker's job.
    assert set(store.rows) == {"img-1"}


def test_the_safety_net_queues_a_photo_once_per_process():
    """A photo that passes the gate and never yields a reading is not re-queued every
    hour; a restart gives it another chance, as `reconcile`'s memo does."""
    db = gate_db([_row("img-1", "comp-1")])
    store = reconcile_store()
    jobs = FakeJobs()

    first = _queue_missing(db, store, jobs, FakePipeline({}))
    second = _queue_missing(db, store, jobs, FakePipeline({}))

    assert first["queued"] == 1
    assert (second["queued"], second["skipped"]) == (0, 1)
    assert len(jobs.added) == 1


def test_a_filing_whose_stage_run_wrote_nothing_is_not_queued_again_after_a_restart():
    """Seen on stage: a cleared photo with no building work had ~30 stage jobs,
    one per restart. Its finished run is the answer; the verdict step and a
    review decision queue their own stage job when the gate's answer changes."""
    from app.core import floor_stage_source

    db = gate_db([_row("img-1", "comp-1"), _row("img-2", "comp-2")])
    jobs = FakeJobs()
    jobs.settled = {("img-1", "url:https://example.com/img-1.jpg")}
    floor_stage_source._QUEUED.clear()  # a fresh process

    out = _queue_missing(db, reconcile_store(), jobs, FakePipeline({}))

    assert [fields["image_id"] for _, _, fields in jobs.added] == ["img-2"]
    assert (out["queued"], out["skipped"]) == (1, 1)


def test_the_hourly_loop_runs_the_safety_net_not_the_reconcile(monkeypatch):
    from app.core import background, floor_stage_source

    calls = []
    monkeypatch.setattr(background, "_last_stage_catchup", None)
    monkeypatch.setattr(floor_stage_source, "queue_missing",
                        lambda: calls.append("queue") or {"queued": 0})
    monkeypatch.setattr(floor_stage_source, "reconcile",
                        lambda *a, **k: calls.append("reconcile") or {})

    assert background._stage_catchup() == {"queued": 0}
    assert calls == ["queue"]
    assert background.last_stage_catchup() == {"queued": 0}



# --- the app's reading: the stage of the officer's own photo, whatever the gate says


def _app_scenes(construction=True):
    scenes = MagicMock()
    scenes.get_many.return_value = {"img-app": {
        "image_id": "img-app", "construction_present": construction,
        "construction_stage": "structural_frame",
        "floor_stages": [
            {"floor_index": 0, "stage": "structural_frame", "work_complete": False},
            {"floor_index": 1, "stage": "structural_frame", "work_complete": False},
        ],
    }}
    return scenes


def _app_visits():
    visits = MagicMock()
    visits.floor_estimate_candidates.return_value = {}
    return visits


def test_the_apps_reading_is_read_whatever_the_gate_says_and_never_kept():
    # A photograph under suspicion has no row the gate passes. The field officer
    # still sees its stage: an absent reading would tell them they are suspected.
    from app.core.floor_stage_source import reading_for_photo

    refusing_gate = MagicMock()
    refusing_gate.select.side_effect = AssertionError("the gate must not be asked")
    keeper = MagicMock()
    reading = reading_for_photo(
        "img-app", subject="dh:14143681", source_url="https://example.invalid/a.png",
        dealer_id="233195638", visit_date="2026-11-05",
        record_db=refusing_gate, scene_store=_app_scenes(), visit_db=_app_visits(),
        reading_store=keeper,
    )

    assert reading["headline_stage"] == "structural_frame"
    assert reading["headline_floor"] == 1
    assert [row["floor_index"] for row in reading["floor_stages"]] == [0, 1]
    assert reading["passed_gate"] == ""
    assert not keeper.put.called


def test_a_photograph_with_no_building_work_has_no_reading_for_the_app():
    from app.core.floor_stage_source import reading_for_photo

    assert reading_for_photo(
        "img-app", subject="dh:1", source_url="https://example.invalid/a.png", dealer_id="D1",
        scene_store=_app_scenes(construction=False), visit_db=_app_visits(),
    ) is None


def test_a_known_position_spares_the_crm_its_link_scan():
    # `details_for_urls` is a full scan of 3.3M rows for a link the visit index
    # does not hold yet; the app asks again every few seconds.
    from app.core.floor_stage_source import reading_for_photo

    visits = _app_visits()
    reading_for_photo(
        "img-app", subject="dh:1", source_url="https://example.invalid/a.png", dealer_id="D1",
        latitude=22.58, longitude=88.48, scene_store=_app_scenes(), visit_db=visits,
    )

    assert not visits.details_for_urls.called
