"""Gate 4 through the API: the queue a person works, and the ruling they file.

    GET  /api/v1/review                    the queue, oldest first, with the
                                           counts behind it
    GET  /api/v1/review/{image_id}         one photograph, everything joined on
    POST /api/v1/review/{image_id}         approve it, or uphold the flag
    POST /api/v1/review/{image_id}/reopen  take a decision off again

Four things are worth asserting through the routes rather than only against the
store, and the fourth is the reason this file exists at all:

  * **the queue answers oldest first.** Every other listing in this service is a
    log and is read newest first; this one is a worklist, and the row at the top
    is the photograph that has been waiting longest for a person. The two orders
    look identical on a page of one and diverge on a page of three, which is why
    the test seeds three.
  * **a decision with no note is a 400**, refused before it reaches the store. A
    rejection here closes a photograph for good -- gate 5 never sees it, nothing
    downstream reopens it -- and a `no` with no sentence behind it cannot be
    argued with by the field executive it lands on, nor fitted against later by
    anybody re-examining the rules. On a queue with no authentication in front of
    it, where the name against a decision is whatever the caller typed, the
    sentence is the only thing that makes the ruling auditable.
  * **the ruling moves the funnel with it**: `cleared` on a tick, which is the
    state gate 5 admits from, and `closed` on a cross, which is the end of the
    line. Two tables, one action, and a screen that showed a photograph approved
    while the funnel still said `in_review` would be a discrepancy nobody could
    explain.
  * **a CLEAN fraud verdict on a CHALLENGED photograph still appears on the
    queue.** This is the user's explicit requirement and the single most valuable
    assertion in this change. A field executive who objects their way past the
    front door must not be able to release their own photograph all the way to a
    permanent stage reading unreviewed -- and a clean fraud verdict is not a
    reason to skip the review, because a reused photograph of the right building
    at the right site is exactly the thing the intake rules do not refuse and the
    fraud check may well not catch. `test_a_clean_fraud_verdict_...` below asserts
    it directly, against a stored `no_evidence` verdict, and asserts the
    consequence too: gate 5 does not admit the photograph while the row is open.
"""
import pytest

from app.config import get_settings
from app.core.comparison_record import CREATE_TABLE_SQL as COMPARISON_DDL
from app.core.comparison_record import TABLE as COMPARISONS_TABLE
from app.core.comparison_record import ComparisonRecordStore
from app.core.intake_challenge import TABLE as CHALLENGE_TABLE
from app.core.intake_challenge import IntakeChallengeStore
from app.core.intake_photo import IntakePhotoStore
from app.core.pipeline_record import (
    STATE_CLEARED,
    STATE_CLOSED,
    STATE_IN_REVIEW,
    TABLE as PIPELINE_TABLE,
    PipelineStore,
)
from app.core.review_record import (
    REASON_CHALLENGE,
    REASON_FRAUD,
    TABLE as REVIEW_TABLE,
    ReviewStore,
)

A_PAIR = "c" * 64
A_CHECK = "1" * 64


def _seed_check(store, *, intake_id=A_CHECK, image_id="img-challenged",
                verdict="reupload", primary_reason="building_incomplete"):
    """One intake refusal written straight to the table, without running the gate.

    A route test needs a row to join against, and the row has to be one THIS test
    put there. Reading `/api/v1/intake?limit=1` and using whatever came back was
    the first shape of these tests elsewhere in the suite and it is two bugs: it
    skips itself on an empty database, so the assertions never run in CI, and
    where it does find a row it is asserting about a real photograph in whatever
    `RECORD_DB_NAME` points at.

    Copied from `tests/test_intake_challenge.py::_seed_check`, including the
    reason for the numeric/text split: PostgreSQL refuses '' for a
    DOUBLE PRECISION, and a row of empty strings is not what the writer produces
    anyway.
    """
    from app.core.intake_record import (
        INTAKE_COLUMNS, _BOOL_COLUMNS, _FLOAT_COLUMNS, _INT_COLUMNS,
    )

    numeric = set(_BOOL_COLUMNS) | set(_FLOAT_COLUMNS) | set(_INT_COLUMNS) | {"checked_at"}
    row = {column: (None if column in numeric else "") for column in INTAKE_COLUMNS}
    row.update({
        "intake_id": intake_id,
        "image_id": image_id,
        "checked_at": "2026-08-28 10:00:00",
        "source_url": "https://example.invalid/visit.jpg",
        "dealer_id": "D-9001",
        "post_user": "ravi.k",
        "visit_date": "2026-08-28",
        "verdict": verdict,
        "status": "ok",
        "stage": "model",
        "primary_reason": primary_reason,
        "reasons": primary_reason,
        "reupload_required": 1 if verdict == "reupload" else 0,
    })
    store.put(row)
    return intake_id


@pytest.fixture()
def wired(client, record_tables, intake_records, monkeypatch):
    """The routes, pointed at the TEST database instead of the live one.

    **Every lookup this endpoint makes is rebound here, and that is not belt and
    braces.** `tests/conftest.py::no_live_clients` blocks
    `app.core.review_record.get_review_store` and
    `app.core.pipeline_record.get_pipeline_store`, but
    `app/api/v1/endpoints/review.py` imports both names at module scope, so those
    patches do not reach the endpoint's own bindings -- the same trap
    `tests/test_comparison_api.py::wired` documents about `get_record_db`. Left
    unwired, this file would file rulings into whatever `RECORD_DB_NAME` names,
    which is the LIVE database on a developer's machine, and would still pass,
    because `_move_pipeline` and all six joins swallow their own failures by
    design.

    `image_pipeline` makes that worse than the usual stray-row problem rather
    than the same, because it is the one MUTABLE table in the schema: a stray
    write does not add a row somebody can spot and delete, it MOVES a real
    photograph's state and resets the clock on how long it has been there.

    `record_db_enabled` is patched TRUE deliberately, and it is the one patch here
    that is not about safety. The routes consult it before touching a store, and
    it reads `RECORD_DB_HOST` -- while the test database is resolved from
    `TEST_RECORD_DB_HOST`, which `tests/conftest.py::_test_settings` will happily
    use on its own. On a machine configured that way every route below would
    answer `saving: false` with an empty list and every assertion would be
    vacuous. `test_with_no_record_database_...` patches it the other way, which is
    where the false branch is actually tested.

    `pipeline_state_enabled` is forced on for the same class of reason: it governs
    whether a ruling moves the funnel at all, and a `.env` that has it off would
    make the two state assertions below silently meaningless.
    """
    import app.api.v1.endpoints.review as module

    reviews = ReviewStore(record_tables)
    reviews.db  # noqa: B018 -- through the property, in production's own order
    pipeline = PipelineStore(record_tables)
    pipeline.db  # noqa: B018
    challenges = IntakeChallengeStore(record_tables)
    challenges.db  # noqa: B018 -- _ensure_columns before ensure_table; see its docstring
    # Columns before the table on this one too, and `tests/test_comparison_api.py`
    # explains why: on a test database that predates layer three the CREATE is a
    # no-op and nothing else would ever add the twenty-odd columns it brought,
    # and the `fraud` index in the same script is then a hard error.
    ComparisonRecordStore._ensure_columns(record_tables)
    record_tables.ensure_table(COMPARISONS_TABLE, COMPARISON_DDL)

    # Emptied BEFORE, so a run that dies mid-test leaves the evidence behind and
    # the next run still starts clean. `clean_record_tables` in conftest.py does
    # this for the four logs it knows about and knows about none of these.
    for table in (REVIEW_TABLE, PIPELINE_TABLE, CHALLENGE_TABLE, COMPARISONS_TABLE):
        record_tables.execute(f"DELETE FROM {table}")

    monkeypatch.setattr(module, "get_review_store", lambda: reviews)
    monkeypatch.setattr(module, "get_pipeline_store", lambda: pipeline)
    monkeypatch.setattr(module, "get_record_db", lambda: record_tables)
    monkeypatch.setattr(module, "get_intake_challenge_store", lambda: challenges)
    # The thumbnail join, rebound for a reason worth stating separately: it is
    # the one lookup on this page whose store CREATEs and ALTERs its own table on
    # first access, so leaving it unwired would not merely read the live database
    # -- it would reshape it. `_photos` swallows the failure either way, so
    # nothing would ever have said so.
    monkeypatch.setattr(module, "get_intake_photo_store",
                        lambda: IntakePhotoStore(record_tables))
    monkeypatch.setattr(module, "record_db_enabled", lambda *a, **k: True)
    monkeypatch.setattr(get_settings(), "pipeline_state_enabled", True)
    # The job queue and the verdict log, on the test database too: an approval
    # adds a stage job and the review reads the photo's logged verdict.
    from app.core.verdict_record import VerdictRecordStore

    verdict_log = VerdictRecordStore(record_tables)
    verdict_log.db  # noqa: B018
    record_tables.execute("DELETE FROM image_verdicts")
    monkeypatch.setattr(module, "get_verdict_record_store", lambda: verdict_log)

    yield module, reviews, pipeline, challenges

    for table in (REVIEW_TABLE, PIPELINE_TABLE, CHALLENGE_TABLE, COMPARISONS_TABLE):
        record_tables.execute(f"DELETE FROM {table}")


def _pin(record_tables, image_id, opened_at):
    """One review's place in the queue, stamped by hand.

    `opened_at` is second-resolution and the store stamps it from the clock, so
    three rows opened inside one test all land in the same second and "oldest
    first" could not be told from "in whatever order they came back".
    """
    record_tables.execute(
        f"UPDATE {REVIEW_TABLE} SET opened_at = %s WHERE image_id = %s",
        (opened_at, image_id),
    )


# --- the queue ------------------------------------------------------------------


def test_the_queue_answers_oldest_first(wired, client, record_tables):
    """Somebody is waiting, and has been waiting longest for the row at the top.

    The opposite order from the intake log and the verdict log, and the
    difference is the difference between a log and a worklist. `depth` and
    `oldest` are computed over the WHOLE table rather than over the page, which
    is the entire point of them -- a small `limit` must not be able to make a
    backlog look shallow -- so this asserts them against a page of one as well.
    """
    _, reviews, _, _ = wired
    for index, key in enumerate(("img-tuesday", "img-wednesday", "img-thursday")):
        reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
        _pin(record_tables, key, f"2026-01-0{index + 5} 09:00:00")

    body = client.get("/api/v1/review").json()

    assert [item["image_id"] for item in body["items"]] == [
        "img-tuesday", "img-wednesday", "img-thursday"
    ]
    assert body["saving"] is True
    assert body["depth"] == 3
    assert body["oldest"] == "2026-01-05 09:00:00"
    assert body["counts"]["open"] == 3
    assert body["counts"][f"{REASON_FRAUD}_open"] == 3

    page = client.get("/api/v1/review?limit=1").json()
    assert [item["image_id"] for item in page["items"]] == ["img-tuesday"]
    assert page["depth"] == 3, "the backlog is counted behind the page, not on it"
    assert page["total"] == 3


def test_a_waiting_photograph_reads_as_waiting_and_not_as_rejected(wired, client):
    """The three-state column, through the response model.

    `decision` has to arrive as null. Any layer that coerced it to false would
    report every photograph on the queue as rejected by head office, which is the
    one misreading this whole column exists to prevent.
    """
    _, reviews, _, _ = wired
    reviews.open({"image_id": "img-waiting", "reason": REASON_FRAUD,
                  "comparison_id": A_PAIR})

    item = client.get("/api/v1/review/img-waiting").json()
    assert item["decision"] is None
    assert item["reason"] == [REASON_FRAUD], "the grounds arrive split, not joined"
    assert item["comparison_id"] == A_PAIR
    assert item["intake_id"] == "", (
        "CHAR(64) blank-pads, and an absent check must not reach a screen as "
        "sixty-four spaces"
    )


def test_a_photograph_nothing_ever_queued_is_a_404(wired, client):
    """The ordinary answer for almost everything in the corpus -- gate 4 is
    reached only by a fraud finding or a released challenge. It is NOT the same
    as a photograph that was reviewed and let through, which has a row with
    `decision` true."""
    assert client.get("/api/v1/review/img-never-queued").status_code == 404


# --- the ruling -----------------------------------------------------------------


def test_a_decision_with_no_note_is_a_400(wired, client):
    """Refused before it reaches the store, and nothing is written.

    This row is the only record anywhere of why a flagged photograph was let
    through, or why an objecting field executive was overruled: there is no
    history table beside it, and `image_approvals` holds a different fact about a
    different key. A rejection is final -- gate 5 never sees the photograph and
    `closed` is the end of the line -- so a ruling with no sentence behind it
    cannot be argued with by the person it lands on and cannot be fitted against
    later by anybody re-examining the rules.

    The whitespace-only body is the case worth having: `bool("   ")` is true, so a
    check written the obvious way would have let it through.
    """
    _, reviews, pipeline, _ = wired
    reviews.open({"image_id": "img-needs-words", "reason": REASON_FRAUD,
                  "comparison_id": A_PAIR})

    answer = client.post("/api/v1/review/img-needs-words",
                         json={"approved": True, "note": "   ", "reviewer": "ho.desk"})

    assert answer.status_code == 400
    assert "note" in answer.json()["detail"].lower()
    assert reviews.get("img-needs-words")["decision"] is None, "nothing was ruled"
    assert pipeline.get("img-needs-words") is None, "and the funnel was not moved"


def test_approving_clears_the_photograph_and_rejecting_closes_it(wired, client):
    """One action, two tables, and the funnel has to follow the ruling.

    `cleared` is the state gate 5 admits from and `closed` is terminal. A screen
    showing a photograph approved while the funnel still said `in_review` would
    be a discrepancy with no explanation on it, and the funnel is the one place a
    stalled pipeline is visible at all.

    The rows start at `in_review`, which is where `ingest_worker._run_one` leaves
    a photograph it has queued for a person, so this is the move the route
    actually makes rather than an insert dressed up as one.
    """
    _, reviews, pipeline, _ = wired
    for key in ("img-yes", "img-no"):
        reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
        pipeline.mark(key, STATE_IN_REVIEW, dealer_id="D-9001")

    ticked = client.post("/api/v1/review/img-yes", json={
        "approved": True, "reviewer": "ho.desk",
        "note": "Two genuine visits by one executive; the face drove the score.",
    })
    crossed = client.post("/api/v1/review/img-no", json={
        "approved": False, "reviewer": "ho.desk",
        "note": "Last month's photograph, refiled against a new visit.",
    })

    assert ticked.status_code == 200
    assert ticked.json()["decision"] is True
    assert ticked.json()["reviewer"] == "ho.desk"
    assert crossed.status_code == 200
    assert crossed.json()["decision"] is False

    assert pipeline.get("img-yes")["state"] == STATE_CLEARED
    assert pipeline.get("img-no")["state"] == STATE_CLOSED
    assert pipeline.get("img-yes")["dealer_id"] == "D-9001", (
        "the move must not blank what the ingest recorded"
    )
    assert reviews.approved_ids() == {"img-yes"}, (
        "and gate 5 now admits exactly the one a person cleared"
    )


def test_each_decision_adds_a_stage_reconciliation_job(wired, client, record_tables):
    """Approvals materialize; rejections retract. Both actions need durable work."""
    _, reviews, pipeline, _ = wired
    for key, dh_id in (("img-yes", 501), ("img-no", 502)):
        reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR,
                      "dh_id": dh_id, "dealer_id": "D-9001",
                      "source_url": f"https://example.invalid/{key}.jpg"})
        pipeline.mark(key, STATE_IN_REVIEW, dealer_id="D-9001", dh_id=dh_id,
                      source_url=f"https://example.invalid/{key}.jpg", post_user="ravi.k")

    for key, approved in (("img-yes", True), ("img-no", False)):
        done = client.post(f"/api/v1/review/{key}", json={
            "approved": approved, "reviewer": "ho.desk", "note": "Ruled on the evidence."})
        assert done.status_code == 200

    rows = record_tables.select("SELECT * FROM pipeline_jobs", [])
    assert len(rows) == 2
    assert {job["image_id"] for job in rows} == {"img-yes", "img-no"}
    import json
    for job in rows:
        assert job["step"] == "stage" and job["subject"].startswith("review:")
        assert job["source_url"] == f"https://example.invalid/{job['image_id']}.jpg"
        assert job["dealer_id"] == "D-9001"
        assert json.loads(job["meta"])["review_subject"] == ""


def test_two_approvals_of_linkless_photos_are_two_stage_jobs(wired, client, record_tables):
    """No dh_id and no link: the image id keeps their subjects apart."""
    _, reviews, pipeline, _ = wired
    for key in ("img-a", "img-b"):
        reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
        pipeline.mark(key, STATE_IN_REVIEW, dealer_id="D-9001")
        done = client.post(f"/api/v1/review/{key}", json={
            "approved": True, "reviewer": "ho.desk", "note": "Ruled on the evidence."})
        assert done.status_code == 200
    rows = record_tables.select("SELECT step, subject FROM pipeline_jobs ORDER BY job_id", [])
    assert len(rows) == 2
    assert all(row["step"] == "stage" and row["subject"].startswith("review:") for row in rows)
    assert len({row["subject"] for row in rows}) == 2


def test_a_review_carries_its_verdict(wired, client, record_tables):
    """The rules that fired, the judge's reason and the comparison, on every route."""
    import json

    from app.core.verdict_record import VERDICT_COLUMNS

    module, reviews, pipeline, _ = wired
    reviews.open({"image_id": "img-judged", "reason": REASON_FRAUD, "comparison_id": A_PAIR})
    pipeline.mark("img-judged", STATE_IN_REVIEW, dealer_id="D-9001")
    fired = [
        {"id": "no_building_work", "name": "No building work", "outcome": "note",
         "kind": "", "reason": "Nothing is being built."},
        {"id": "judge_flags", "name": "The judge's flag", "outcome": "suspected",
         "kind": "staged_or_unrelated", "reason": "A different yard from the earlier photos."},
    ]
    row = {column: "" for column in VERDICT_COLUMNS}
    row.update({"verdict_id": "v" * 64, "image_id": "img-judged",
                "judged_at": "2026-10-14 10:00:00", "rule_version": None,
                "verdict": "suspected", "top_rule": "judge_flags",
                "rules": json.dumps(fired), "facts": "{}", "decided_by": "judge",
                "cost_usd": 0.001})
    module.get_verdict_record_store().save(row)

    one = client.get("/api/v1/review/img-judged").json()
    assert one["verdict"] == "suspected"
    assert one["fraud_kind"] == "staged_or_unrelated"
    assert one["comparison_id"] == A_PAIR
    assert one["rules"] == ["No building work", "The judge's flag"]
    assert one["judge_reason"] == "A different yard from the earlier photos."
    assert one["reason"] == ["fraud"], "`reason` is still the grounds the row was opened on"

    listed = client.get("/api/v1/review").json()["items"][0]
    assert listed["rules"] == one["rules"]
    assert listed["judge_reason"] == one["judge_reason"]

    decided = client.post("/api/v1/review/img-judged", json={
        "approved": False, "reviewer": "ho.desk", "note": "The flag stands."}).json()
    assert decided["verdict"] == "suspected"
    assert decided["rules"] == one["rules"]


def test_ruling_twice_is_a_404_and_the_first_ruling_stands(wired, client):
    """Deciding twice does not overwrite, on purpose.

    404 covers two cases that read the same way to a caller -- nothing ever
    opened a row, or the row has already been decided -- and the second is the
    point: reversing a ruling is `POST /review/{image_id}/reopen` and then
    deciding again, so that a reversal is something somebody asked for rather
    than something that happened because a button was pressed twice.
    """
    _, reviews, pipeline, _ = wired
    reviews.open({"image_id": "img-once", "reason": REASON_FRAUD,
                  "comparison_id": A_PAIR})
    client.post("/api/v1/review/img-once", json={
        "approved": False, "note": "The same scaffolding, three weeks apart.",
    })

    again = client.post("/api/v1/review/img-once", json={
        "approved": True, "note": "second thoughts",
    })

    assert again.status_code == 404
    assert reviews.get("img-once")["decision"] is False
    assert pipeline.get("img-once")["state"] == STATE_CLOSED


def test_reopening_puts_it_back_on_the_queue_and_back_in_the_funnel(wired, client):
    """The explicit undo, in both tables.

    The pipeline row goes back to `in_review` because that is the state the
    photograph is actually in again: leaving it at `cleared` after undoing the
    approval would put a photograph in the funnel's "through" column that nothing
    has cleared. 404 where there is no decision to undo, which includes a row
    that is already open -- touching that would reset the wait and send a row
    queued since Tuesday to the back of the line for nothing.
    """
    _, reviews, pipeline, _ = wired
    reviews.open({"image_id": "img-undo", "reason": REASON_FRAUD,
                  "comparison_id": A_PAIR})
    client.post("/api/v1/review/img-undo", json={
        "approved": True, "note": "Cleared on the strength of the second photograph.",
    })
    assert pipeline.get("img-undo")["state"] == STATE_CLEARED

    reopened = client.post("/api/v1/review/img-undo/reopen",
                           params={"reason": "a later visit turned up"})

    assert reopened.status_code == 200
    assert reopened.json()["decision"] is None
    assert reopened.json()["decided_at"], (
        "the moment somebody ruled is kept -- it is the only evidence the ruling "
        "ever happened, and this is what is being reversed"
    )
    assert REASON_FRAUD in reopened.json()["reason"]
    assert pipeline.get("img-undo")["state"] == STATE_IN_REVIEW
    assert reviews.approved_ids() == set(), "gate 5 stops admitting it again"

    assert client.post("/api/v1/review/img-undo/reopen").status_code == 404, (
        "there is nothing to undo on a row that is already waiting"
    )


# --- the requirement this change exists for -------------------------------------


def test_a_clean_fraud_verdict_on_a_challenged_photograph_is_still_on_the_queue(
    wired, client, intake_records, record_tables
):
    """**The user's explicit requirement, asserted directly.**

    A field executive cannot release their own photograph all the way to a
    permanent stage reading unreviewed. The whole shape of this photograph is the
    awkward case:

        gate 2 refused it            `building_incomplete` -- no whole building
        the executive objected       one sentence, one button, no authentication
        it was released              embedded at $0.002828 the gate had declined
        gate 3 found NOTHING wrong   `fraud = 'no_evidence'`, no flag at all

    With only the fraud veto in front of gate 5, that photograph walks into a
    permanent floor reading on the strength of one unauthenticated sentence typed
    by the party being checked. And a clean fraud verdict is no comfort here: a
    reused photograph of the right building at the right site is exactly the thing
    the intake rules do not refuse and the fraud check may well not catch, which
    is why `app/core/floor_stage_source.py` calls a clean verdict on a released
    photograph "an ordinary outcome rather than a reassuring one".

    So the row is queued on the CHALLENGE alone, it is queued with no fraud
    ground on it at all, and the queue hands it to a reviewer regardless of what
    gate 3 concluded. The consequence is asserted too, because the requirement is
    about the consequence: `approved_ids` is empty while the row is open, so gate
    5 admits nothing, and it is only after a person rules that the photograph can
    produce a reading.
    """
    module, reviews, pipeline, challenges = wired
    image_id = "img-challenged"
    intake_id = _seed_check(intake_records, image_id=image_id)
    challenges.put({
        "intake_id": intake_id,
        "challenged": True,
        "challenger": "ravi.k",
        "reason": "Foundation stage. The gate asked for a whole building that does not exist.",
    })
    assert challenges.release(intake_id) is not None

    # Gate 3 ran and found nothing. Written as the verdict row it really is, so
    # this test proves its own premise rather than asserting about a case it
    # merely describes.
    record_tables.execute(
        f"INSERT INTO {COMPARISONS_TABLE} "
        "(comparison_id, left_image_id, verdict, fraud, fraud_kind, similarity) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (A_PAIR, image_id, "different", "no_evidence", "", 0.412345),
    )
    assert record_tables.select_one(
        f"SELECT fraud FROM {COMPARISONS_TABLE} WHERE comparison_id = %s", (A_PAIR,)
    )["fraud"] == "no_evidence", "the premise: the fraud check said nothing was wrong"

    # What the worker does with that pair of facts: queued on the challenge
    # alone, and held at `in_review` with `released` still on the row -- the
    # column outliving the state is what keeps it bound for this queue.
    reviews.open({"image_id": image_id, "reason": REASON_CHALLENGE,
                  "intake_id": intake_id, "comparison_id": A_PAIR})
    pipeline.mark(image_id, STATE_IN_REVIEW, released=True, intake_id=intake_id,
                  dealer_id="D-9001")

    body = client.get("/api/v1/review").json()

    queued = [item for item in body["items"] if item["image_id"] == image_id]
    assert queued, "a challenged photograph must reach head office on a clean verdict"
    item = queued[0]
    assert item["reason"] == [REASON_CHALLENGE], (
        "queued on the objection alone -- there is no fraud ground on this row"
    )
    assert item["decision"] is None, "and nobody has ruled on it"
    assert item["fraud_kind"] is None, "the fraud check named nothing; it is queued anyway"
    assert item["verdict"] == "different"
    assert item["primary_reason"] == "building_incomplete", (
        "the reviewer is shown what the door was wrong about"
    )
    assert item["note"].startswith("Foundation stage"), (
        "and the objector's own sentence, which is the only human evidence on a "
        "challenge row"
    )
    assert item["dealer_id"] == "D-9001"

    assert body["counts"][f"{REASON_CHALLENGE}_open"] == 1
    assert body["depth"] == 1

    # The consequence, which is the requirement. Nothing is cleared for gate 5
    # until a person says so.
    assert reviews.approved_ids() == set()
    approved = client.post(f"/api/v1/review/{image_id}", json={
        "approved": True, "reviewer": "ho.desk",
        "note": "Foundation stage confirmed against the project record; the door was wrong.",
    })
    assert approved.status_code == 200
    assert reviews.approved_ids() == {image_id}
    assert pipeline.get(image_id)["state"] == STATE_CLEARED
    assert pipeline.get(image_id)["released"] is True, (
        "the objection is still the reason this photograph is in the corpus"
    )


def test_the_two_grounds_are_one_queue_and_a_row_can_carry_both(wired, client):
    """Refused at the door, argued in, and afterwards flagged -- one row, two grounds.

    Normal rather than exotic: the two gates write independently, at two
    different moments, and a reviewer has to see both because the case to answer
    is neither half alone. The per-ground filter finds the row under EITHER, and
    the per-ground counts deliberately do not add up to the total -- this
    photograph is counted under both, which is why no combined figure is reported.
    """
    _, reviews, _, _ = wired
    reviews.open({"image_id": "img-both", "reason": REASON_CHALLENGE,
                  "intake_id": A_CHECK})
    reviews.open({"image_id": "img-both", "reason": REASON_FRAUD,
                  "comparison_id": A_PAIR})

    body = client.get("/api/v1/review").json()
    assert len(body["items"]) == 1
    assert body["items"][0]["reason"] == [REASON_CHALLENGE, REASON_FRAUD]

    for ground in (REASON_CHALLENGE, REASON_FRAUD):
        filtered = client.get(f"/api/v1/review?reason={ground}").json()
        assert [item["image_id"] for item in filtered["items"]] == ["img-both"]
        assert filtered["counts"][f"{ground}_open"] == 1

    assert body["counts"]["open"] == 1, "one photograph, whatever the grounds say"


def test_the_decided_log_is_read_newest_first(wired, client, record_tables):
    """`decided=true` is a log and not a worklist, so it reverses the order.

    The same store call, the same rows, a different question: which of these has
    somebody already ruled on, most recent first. `decided` asks whether a
    decision EXISTS and not what it was, so both a tick and a cross appear -- a
    two-valued filter over a three-state column would have had to guess which of
    "not approved" and "not decided" the caller meant, and keeping those apart is
    what the column is for.
    """
    _, reviews, _, _ = wired
    for index, key in enumerate(("img-first", "img-second")):
        reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
        _pin(record_tables, key, f"2026-01-0{index + 5} 09:00:00")
    reviews.decide("img-first", approved=True, note="A different site, months apart.")
    reviews.decide("img-second", approved=False, note="The same photograph twice.")

    body = client.get("/api/v1/review?decided=true").json()

    assert [item["image_id"] for item in body["items"]] == ["img-second", "img-first"]
    assert [item["decision"] for item in body["items"]] == [False, True]
    assert body["counts"]["approved"] == 1
    assert body["counts"]["rejected"] == 1
    assert body["depth"] == 0, "nothing is waiting on a person any more"


# --- the deployment that keeps nothing ------------------------------------------


def test_with_no_record_database_the_queue_says_so_rather_than_failing(
    wired, client, monkeypatch
):
    """`saving: false` and an empty list, not a 503.

    This screen is a legitimate thing to open against a deployment that stores
    nothing, and it should say the queue is not being kept rather than fail --
    an empty list with `saving` true would read as "nothing was ever flagged",
    which is a different and much more comfortable fact than "nothing is being
    recorded at all".

    The two detail routes answer 404 rather than 503 for the same reason: there
    is no row to show and no ruling to file, which is an absence and not a fault.
    """
    module, _, _, _ = wired
    monkeypatch.setattr(module, "record_db_enabled", lambda *a, **k: False)

    body = client.get("/api/v1/review").json()
    assert body["saving"] is False
    assert body["items"] == []
    assert body["depth"] == 0

    assert client.get("/api/v1/review/img-anything").status_code == 404
    assert client.post("/api/v1/review/img-anything",
                       json={"approved": True, "note": "nothing to rule on"}
                       ).status_code == 404


def test_a_ruling_moves_the_funnel_row_of_its_own_visit(monkeypatch):
    """The ruling names its visit, so ruling on a copy cannot move the genuine
    visit's row (stage run, 2026-10-30)."""
    import app.api.v1.endpoints.review as endpoint

    marked = []

    class Pipeline:
        def mark(self, image_id, state, **fields):
            marked.append((image_id, state, fields))

    monkeypatch.setattr(endpoint, "get_pipeline_store", lambda: Pipeline())
    endpoint._move_pipeline("img-1", "closed", "dh:12")
    endpoint._move_pipeline("img-1", "cleared", "")
    assert marked == [("img-1", "closed", {"dh_id": 12}), ("img-1", "cleared", {})]
