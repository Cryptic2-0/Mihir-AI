"""The waiting line, and the ways a row can end up in the wrong place in it.

`POST /main/ingest` now answers as soon as the intake gate has decided and puts
the rest -- the embed and the fifty-eight-field probe, about three quarters of
the $0.002828 and rather more than three quarters of the wall-clock time -- into
`image_ingest_queue` for one sequential worker to drain. Which means the table is
not a log. It is the only record that a photograph the caller was already told
about in a 200 has not been embedded yet, and nothing will ever ask again, so a
row left in the wrong state is a photograph silently missing from the corpus.

What is pinned here is therefore the state machine and the ordering, not the
getters. Four of these tests exist because of a consequence of the DDL rather
than a feature of it: `PRIMARY KEY (image_id)` means one row per photograph for
ever, so an enqueue has to be an upsert, and an upsert is a chance to reset a row
a worker is holding, resurrect one already in the corpus, or push a resubmission
in front of the images submitted before it. Each of those is a test below.

The fairness half is worth spelling out because it is invisible in a green run:
the queue is drained in `queued_at` order, timestamps in this service are
'%Y-%m-%d %H:%M:%S' -- one second of resolution -- and a bulk submission puts
dozens of rows inside one second. So every test that cares about ordering writes
its own explicit timestamps rather than relying on two calls landing in
different seconds, which they will not.

A real PostgreSQL, and a skip when there is none, exactly like the other record
tests. A fake would prove the fake: what actually bites here is a `CHAR(64)`
blank-padding an absent `intake_id` into sixty-four spaces, an upsert whose
`WHERE` decides the outcome inside the database, and a claim that has to be one
statement -- none of which a dict can be wrong about.
"""
import pytest

from app.core.ingest_queue import (
    CREATE_TABLE_SQL,
    STATE_DONE,
    STATE_ERROR,
    STATE_RUNNING,
    STATE_WAITING,
    TABLE,
    IngestQueueStore,
    normalise,
    to_row,
)

# Explicit timestamps, seconds apart, because one second is the resolution of the
# column and two `enqueue` calls in a row land inside the same one. Written out
# rather than computed so that a failure names the order it expected.
EARLY = "2026-01-01 09:00:00"
LATER = "2026-01-01 09:00:05"
LATEST = "2026-01-01 09:00:11"


@pytest.fixture()
def queue(record_tables):
    """A store bound to the TEST database, emptied before each test.

    Given the handle explicitly rather than by patching `get_record_db`, for the
    reason `tests/test_intake_challenge.py::challenges` gives: the module imports
    that function at import time, so patching it leaves this store's own binding
    pointing at whatever `RECORD_DB_HOST` names -- which on a working checkout is
    the live database, and this queue is a table things are deleted out of.

    Emptied here rather than by `clean_record_tables`, which knows about the four
    original logs only.
    """
    record_tables.ensure_table(TABLE, CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {TABLE}")
    store = IngestQueueStore(record_tables)
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


def _submit(queue, image_id, **overrides):
    """One ordinary front-door enqueue, with a stated place in the line."""
    record = {
        "image_id": image_id,
        "source_url": f"https://example.test/{image_id}.jpg",
        "mime_type": "image/jpeg",
        "queued_at": EARLY,
        "released_by": "intake_accept",
    }
    record.update(overrides)
    return queue.enqueue(record)


# --- the shape of one row, with no database ------------------------------------


def test_a_queue_row_keyed_on_nothing_is_refused():
    """The one failure in this module that raises rather than being swallowed.

    Everywhere else here a bad row is logged and carried past, because an answer
    that reached the caller is worth more than a row. Not this one: a queue row
    with no `image_id` is a row no later reader can ever match back to a
    photograph, and it would sit there being claimed and failed for ever. The
    caller has the bytes in hand and can hash them, so refusing is both cheap and
    the only recoverable answer.
    """
    with pytest.raises(ValueError, match="image_id"):
        IngestQueueStore(None).enqueue({"source_url": "https://example.test/x.jpg"})


def test_unreadable_metadata_is_an_empty_dict_and_not_an_exception():
    """The worker is draining a queue, so one bad row must cost one row.

    `meta` is JSON text written by whatever enqueued the photograph -- a route, a
    challenge release, an operator's hand-written INSERT -- and the reader is
    either the one sequential worker or the screen listing the line. A raise here
    would stop both of them dead on every row after the bad one, which turns one
    unparseable column into a queue that never drains again.

    Three shapes have to answer `{}`: nothing at all, text that is not JSON, and
    JSON that parses to something other than an object. The round trip is
    asserted too, or all three would be satisfied by a function that always said
    `{}` and lost every caller's metadata on the way to the vector.
    """
    assert normalise({"image_id": "a", "meta": ""})["meta"] == {}
    assert normalise({"image_id": "a", "meta": "{not json at all"})["meta"] == {}
    assert normalise({"image_id": "a", "meta": "[1, 2, 3]"})["meta"] == {}
    stored = to_row({"image_id": "a", "meta": {"dh_id": 41, "dealer_id": "D-9"}})
    assert normalise({"image_id": "a", "meta": stored["meta"]})["meta"] == {
        "dh_id": 41,
        "dealer_id": "D-9",
    }


def test_the_row_never_says_the_probe_was_declined_when_it_said_nothing():
    """NULL is not False, and here the difference is two thirds of the bill.

    `want_scene` NULL means the enqueue expressed no opinion and the worker is to
    follow `SCENE_ANALYSIS_ENABLED`; False means this photograph is to be
    embedded and not probed. Collapsing the first into the second turns every
    queued ingest from the $0.002828 full path into the $0.000181 vector-only
    one, silently, and the missing questionnaires surface months later as an
    unexplained hole in the corpus.
    """
    assert to_row({"image_id": "a"})["want_scene"] is None
    assert normalise({"image_id": "a", "want_scene": None})["want_scene"] is None
    assert normalise({"image_id": "a", "want_scene": 0})["want_scene"] is False
    assert normalise({"image_id": "a", "want_scene": 1})["want_scene"] is True


# --- the upsert, which is the whole state machine ------------------------------


def test_submitting_the_same_photograph_twice_is_one_row(queue):
    """"Save if not already saved", at the queue's level.

    `image_id` is a hash of the bytes, so the same photograph arriving under a
    second link resolves to the same key -- which in this corpus is not an edge
    case but the thing the service exists to find. One row per photograph for
    ever is what `PRIMARY KEY (image_id)` buys, and what stops a link submitted
    forty times being embedded forty times at $0.002828 each.
    """
    first = _submit(queue, "img-one")
    second = _submit(queue, "img-one", source_url="https://example.test/second.jpg")

    assert first["state"] == STATE_WAITING
    assert second["state"] == STATE_WAITING
    assert queue.count() == 1


def test_resubmitting_a_waiting_photograph_does_not_jump_the_queue(queue):
    """**The fairness rule, and the one an upsert breaks by default.**

    A caller that submits the same link twice -- a retry on a flaky connection, a
    screen with an eager button -- must not thereby move in front of the
    photographs submitted between its two attempts. Their callers are waiting on
    an answer they have already been promised in a 200, and a resubmission has no
    claim on being served first. So a `waiting` row keeps the `queued_at` it
    arrived with, and only the columns the second call actually supplied are
    refreshed.
    """
    _submit(queue, "img-early", queued_at=EARLY)
    _submit(queue, "img-later", queued_at=LATER)
    # The early one is resubmitted, well after the later one arrived.
    again = _submit(queue, "img-early", queued_at=LATEST)

    assert again["queued_at"] == EARLY, "a resubmission must not move a waiting row"
    assert queue.claim_next()["image_id"] == "img-early"


def test_the_refresh_of_a_waiting_row_never_overwrites_with_a_blank(queue):
    """What makes a challenge release safe on a photograph already in the line.

    A release knows the `intake_id` and that it came from a challenge, and
    nothing else -- no link, no metadata. A plain `column = EXCLUDED.column` would
    write those blanks over the link the original submission recorded, and a
    screen following the photograph would lose where it came from.

    **`mime_type` is deliberately not asserted here any more.** It used to be,
    and the assertion was right when this queue deferred the EMBED: the worker
    had to fetch bytes and needed to know what kind of file it was about to hand
    to the probe. Since the probe moved in front of the gate the queue defers the
    FRAUD CHECK instead, which works entirely from stored vectors and stored
    questionnaires -- there is no fetch and no file -- so `to_row` now blanks the
    column whatever the caller passes. Asserting it would pin a value nothing
    writes. The column stays in the DDL because `scripts/postgres_init.sql` is
    compared against it byte for byte; dropping it is a later migration.
    """
    _submit(queue, "img-refresh", source_url="https://example.test/original.jpg")
    released = queue.enqueue({
        "image_id": "img-refresh",
        "intake_id": "c" * 64,
        "released_by": "challenge",
    })

    assert released["source_url"] == "https://example.test/original.jpg"
    assert released["intake_id"] == "c" * 64
    assert released["released_by"] == "challenge"


def test_a_photograph_already_in_the_corpus_is_not_queued_again(queue):
    """A `done` row is not resurrected, and the answer says so rather than lying.

    The vector exists. Re-buying the embed and the probe would reach a
    byte-identical answer for $0.002828, and would put a row in front of a worker
    that has real work behind it. So the upsert's `WHERE` declines, and `enqueue`
    reads the row back rather than reporting nothing -- the caller learns that the
    photograph is `done`, which is the true and useful answer, instead of being
    told an insert happened.
    """
    _submit(queue, "img-done")
    queue.claim_next()
    assert queue.finish("img-done", STATE_DONE) is True

    again = _submit(queue, "img-done", queued_at=LATEST)
    assert again["state"] == STATE_DONE, "a finished photograph must not go round again"
    assert again["finished_at"], "and it keeps the record of when it finished"
    assert queue.claim_next() is None, "nothing is waiting"


def test_a_photograph_a_worker_is_holding_is_left_alone(queue):
    """`running` is declined for the same reason `done` is, one step earlier.

    Resetting a claimed row to `waiting` would hand the same photograph to a
    second claim while the first is still mid-embed, and the two would race to
    upsert one vector and to close one row out. The upsert refuses inside the
    database rather than in Python, because a read-then-decide-then-write loses
    exactly this race, and loses it in the worst direction.
    """
    _submit(queue, "img-held")
    claimed = queue.claim_next()
    assert claimed["state"] == STATE_RUNNING

    again = _submit(queue, "img-held", queued_at=LATEST)
    assert again["state"] == STATE_RUNNING
    assert again["started_at"] == claimed["started_at"]


def test_a_failed_photograph_goes_back_in_the_line_at_the_back(queue):
    """The one finished state an enqueue does reopen -- and it loses its place.

    An `error` row is a photograph the corpus does not have, so re-submitting it
    has to mean something. It returns to `waiting` with the failure message
    cleared, and `queued_at` moves to now: a retry that jumped the queue would
    starve the photographs that arrived while it was failing, and those have a
    caller who has not yet been given a wrong answer.

    `attempts` is kept, and that is the load-bearing half. It is incremented on
    the CLAIM rather than on the failure, precisely so an attempt that died with
    its process is still counted, and it is the only thing that lets a drain give
    up on a photograph that will never work. Reset here, a poisonous image would
    circulate for ever with the counter reading zero.
    """
    _submit(queue, "img-bad", queued_at=EARLY)
    queue.claim_next()
    queue.finish("img-bad", STATE_ERROR, "the link answered 404")
    failed = queue.get("img-bad")
    assert failed["state"] == STATE_ERROR
    assert failed["attempts"] == 1
    assert "404" in failed["message"]

    retried = _submit(queue, "img-bad", queued_at=LATEST)
    assert retried["state"] == STATE_WAITING
    assert retried["queued_at"] == LATEST, "a retry joins the back of the line"
    assert retried["attempts"] == 1, "the count of tries survives the retry"
    assert retried["message"] == ""
    assert retried["finished_at"] is None


def test_an_absent_intake_id_reads_back_empty_rather_than_padded(queue):
    """`CHAR(64)` blank-pads on read, and sixty-four spaces are truthy.

    The column is `CHAR(64) NOT NULL DEFAULT ''` to match
    `image_intake.intake_id`, so the join back is a primary-key lookup. The price
    is that a row with no intake check behind it -- the ordinary case for a
    watcher fill-in -- comes back as a string of sixty-four spaces, and
    `if row["intake_id"]:` is then true for a row that has no intake_id at all.
    `normalise` strips it, which is what makes emptiness testable.
    """
    _submit(queue, "img-nokey")
    assert queue.get("img-nokey")["intake_id"] == ""


# --- the claim, which must never hand one photograph to two workers ------------


def test_the_oldest_waiting_row_is_the_one_claimed(queue):
    """Drained in `queued_at` order, oldest first, by one sequential worker.

    Submitted out of order on purpose. The order rows went into the table is not
    the order they come out of it -- only the timestamps decide -- because a
    challenge release and a bulk submission can and do interleave, and the
    release is the older photograph of the two.
    """
    _submit(queue, "img-third", queued_at=LATEST)
    _submit(queue, "img-first", queued_at=EARLY)
    _submit(queue, "img-second", queued_at=LATER)

    assert [queue.claim_next()["image_id"] for _ in range(3)] == [
        "img-first", "img-second", "img-third",
    ]
    assert queue.claim_next() is None


def test_a_claimed_row_is_never_handed_out_twice(queue):
    """One statement claims it, so there is no window between read and mark.

    This is the whole of the concurrency story in this module and it is
    deliberately the whole of it: no pool, no semaphore, no lanes -- the
    concurrency machinery was removed from this repo rather than pinned to one.
    There is still more than one possible claimant, because a hand-run drain
    beside the watcher's worker is a thing an operator does, and both of them
    embedding the same photograph is $0.002828 spent twice for one vector.
    """
    _submit(queue, "img-only")

    first = queue.claim_next()
    second = queue.claim_next()

    assert first["image_id"] == "img-only"
    assert first["attempts"] == 1, "the attempt is counted on the claim, not the failure"
    assert first["started_at"]
    assert second is None, "the only waiting row was already claimed"


def test_a_row_ends_done_or_error_and_nothing_else(queue):
    """`finish` is the door out of `running`, and it has exactly two keys.

    A fifth state would be invisible to `_as_state` and to every query in the
    module, so a caller asking for one is refused and told rather than being
    allowed to write a word no reader understands. Refused with a return value
    and a warning rather than an exception, because the caller is the worker
    closing a row out and an exception there would leave the row `running` for
    `release_stale` to find -- a worse outcome than a row that stayed put.
    """
    _submit(queue, "img-ends")
    queue.claim_next()

    assert queue.finish("img-ends", STATE_WAITING) is False
    assert queue.get("img-ends")["state"] == STATE_RUNNING, "and nothing was written"
    assert queue.finish("img-nosuchthing", STATE_DONE) is False

    assert queue.finish("img-ends", STATE_DONE) is True
    closed = queue.get("img-ends")
    assert closed["state"] == STATE_DONE
    assert closed["finished_at"]


def test_only_a_finished_row_can_be_requeued_by_hand(queue):
    """`IngestQueueStore.requeue` (its route, `POST /auto/queue/.../requeue`, is
    gone; `POST /queues/jobs/{job_id}/requeue` is the step queues'), and what it
    declines.

    The two cases a person asks for are an errored ingest worth another go, and a
    `done` row whose vector has since been dropped -- an emptied `image_vectors`, a
    wiped local mirror. A `waiting` row is already in the line and a `running` one
    is being worked on, so resetting either would be doing something underneath
    whoever holds it.
    """
    _submit(queue, "img-wait", queued_at=EARLY)
    assert queue.requeue("img-wait") is False, "it is already in the line"

    queue.claim_next()
    assert queue.requeue("img-wait") is False, "a worker is holding it"

    queue.finish("img-wait", STATE_DONE)
    assert queue.requeue("img-wait") is True
    back = queue.get("img-wait")
    assert back["state"] == STATE_WAITING
    assert back["queued_at"] != EARLY, "a hand retry joins the back of the line"
    assert back["finished_at"] is None
    assert back["attempts"] == 1, "and the count of tries is not forgiven"


def test_a_waiting_row_can_be_withdrawn_and_a_running_one_cannot(queue):
    """Withdrawing an objection dequeues its photograph -- if nothing has it yet.

    A `running` row is refused because the worker holding it would then finish
    into nothing and its embed would be spent for a row no screen can find. A
    `done` one is refused because deleting the row is not undoing the ingest: the
    vector is in the corpus either way, and a table that had forgotten the
    photograph would queue it again on its next arrival and pay a second time.
    """
    _submit(queue, "img-drop")
    assert queue.delete("img-drop") is True
    assert queue.get("img-drop") is None

    _submit(queue, "img-keep")
    queue.claim_next()
    assert queue.delete("img-keep") is False
    assert queue.get("img-keep")["state"] == STATE_RUNNING


def test_a_photograph_abandoned_mid_ingest_comes_back(queue, record_tables):
    """The only path that unwedges a `running` row nobody is holding.

    A deployment, a `docker compose down` -- which this repo's operators do often
    enough that the forty-second hang it causes is written down -- or a Ctrl-C
    between `claim_next` and `finish` leaves a row `running` with no process
    behind it. Nothing else would ever move it: `claim_next` looks only at
    `waiting` and `enqueue` deliberately refuses to touch `running`, so the
    photograph would sit there for ever while its caller had been told it was
    queued.

    `started_at` is aged by hand rather than by waiting fifteen minutes, which is
    the only way to test a window measured in minutes. **`queued_at` must not
    move**: unlike a retry after an error this row did nothing wrong -- it was
    picked up and the machine went away underneath it -- so it keeps the place it
    earned when it arrived and is drained before the work that queued up behind.
    """
    _submit(queue, "img-abandoned", queued_at=EARLY)
    queue.claim_next()
    record_tables.execute(
        f"UPDATE {TABLE} SET started_at = %s WHERE image_id = %s",
        ("2026-01-01 09:01:00", "img-abandoned"),
    )

    assert queue.release_stale(older_than_s=900) == 1
    back = queue.get("img-abandoned")
    assert back["state"] == STATE_WAITING
    assert back["started_at"] is None
    assert back["queued_at"] == EARLY, "an abandoned row keeps the place it earned"
    assert back["attempts"] == 1, "the trace that it was claimed once already"

    # And a row genuinely being worked on right now is not taken off a live
    # worker, which is the half of this method that would be catastrophic: two
    # ingests of one photograph at $0.002828 each, and the second closing a row
    # the first still believes it owns. The released row above is claimed again,
    # which is exactly the state that must now be protected.
    assert queue.claim_next()["image_id"] == "img-abandoned"
    assert queue.release_stale(older_than_s=900) == 0


def test_a_running_row_with_no_start_time_is_released_too(queue, record_tables):
    """It should be impossible, and the alternative is a row nothing can see.

    The claim writes `state` and `started_at` in one statement, so a `running`
    row with a NULL `started_at` cannot arise from this module -- it would take a
    hand-written UPDATE or a build predating the column. But the whole point of
    `release_stale` is that a row no query can reach must not exist, and a cutoff
    comparison against NULL is false, so without the explicit NULL arm such a row
    would be the one thing this method could never rescue.
    """
    _submit(queue, "img-nostart")
    queue.claim_next()
    record_tables.execute(
        f"UPDATE {TABLE} SET started_at = NULL WHERE image_id = %s", ("img-nostart",)
    )

    assert queue.release_stale(older_than_s=900) == 1
    assert queue.get("img-nostart")["state"] == STATE_WAITING


# --- the deferred route puts a job in the step queues -----------------------------


def test_a_deferred_upload_becomes_an_intake_job_with_the_door_answered(
        client, record_tables, monkeypatch):
    """`POST /main/ingest` answers `queued`, and the row is a `pipeline_jobs` intake job.

    The door's model call keeps the suite's stand-in (an accept, as a reused
    verdict so no intake row is written). What is asserted is the database row.
    """
    from app.config import get_settings
    from app.core.image_fetch import ImageFetchError  # noqa: F401
    from app.core.intake_gate import IntakeResult
    from app.core.job_store import JobStore
    from tests.conftest import make_image

    url = "https://ssilcrmimage.s3.ap-south-1.amazonaws.com/image/SELFI_9-1-1.png"
    image = make_image(colour=(12, 34, 56))

    async def fetch(_url):
        return image, "image/png"

    async def door(_bytes, _mime, _settings, image_id=None):
        return IntakeResult(status="ok", verdict="accept"), True

    jobs = JobStore(record_tables)
    monkeypatch.setattr("app.api.v1.main_api.fetch_image", fetch)
    monkeypatch.setattr("app.api.v1.main_api.check_intake_once", door)
    monkeypatch.setattr("app.api.v1.main_api.get_job_store", lambda: jobs)
    settings = get_settings()
    monkeypatch.setattr(settings, "ingest_defer", True)
    monkeypatch.setattr(settings, "ingest_queue_enabled", True)
    monkeypatch.setattr(settings, "intake_gate_ingest", True)

    metadata = {"dh_id": 777, "dealer_id": "D-77", "post_user": "ravi.k",
                "visit_date": "2026-10-14", "latitude": 22.5, "longitude": 88.3,
                "location": "Kolkata"}
    import json

    response = client.post("/api/v1/main/ingest",
                           data={"urls": url, "metadata": json.dumps(metadata)})

    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["status"] == "queued"
    rows = record_tables.select("SELECT * FROM pipeline_jobs", [])
    assert len(rows) == 1
    assert (rows[0]["step"], rows[0]["subject"], rows[0]["source_url"]) == ("intake", "dh:777", url)
    assert (rows[0]["dealer_id"], rows[0]["post_user"]) == ("D-77", "ravi.k")
    meta = jobs.pending_for("intake", "dh:777")["meta"]
    assert meta["door_answered"] is True
    assert meta["released_by"] == "intake_accept"  # the route's existing word for the door
    assert meta["source"] == "direct"
    assert (meta["visit_date"], meta["latitude"], meta["longitude"], meta["location"]) == (
        "2026-10-14", 22.5, 88.3, "Kolkata")

    # The same photo posted again while its job is pending is no second job.
    again = client.post("/api/v1/main/ingest",
                        data={"urls": url, "metadata": json.dumps(metadata)})
    assert again.json()["results"][0]["status"] == "queued"
    assert len(record_tables.select("SELECT * FROM pipeline_jobs", [])) == 1
