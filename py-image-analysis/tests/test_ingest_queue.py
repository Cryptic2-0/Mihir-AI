"""The old waiting line, `image_ingest_queue`, read back.

Nothing live writes this table any more: the step queues replaced the drainer
that worked it, and the waiting rows moved across as verdict jobs. What is left
is history a screen still reads -- `GET /intake` shows what the queue last said
about a photograph -- so what is pinned here is the read side: rows come back in
the shape a caller can test, a page of them is one query, and the listing keeps
its two orders.

A real PostgreSQL, and a skip when there is none, exactly like the other record
tests. What bites here is a `CHAR(64)` blank-padding an absent `intake_id` into
sixty-four spaces, which a dict cannot be wrong about. Rows are inserted directly,
as the old drainer's enqueue left them.
"""
import json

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
)

# Explicit timestamps, seconds apart, because one second is the resolution of the
# column. Written out rather than computed so that a failure names the order.
EARLY = "2026-01-01 09:00:00"
LATER = "2026-01-01 09:00:05"
LATEST = "2026-01-01 09:00:11"


@pytest.fixture()
def queue(record_tables):
    """A store bound to the TEST database, emptied before and after each test.

    Given the handle explicitly rather than by patching `get_record_db`: the
    module imports that function at import time, so patching it would leave this
    store's own binding pointing at whatever `RECORD_DB_HOST` names.
    """
    record_tables.ensure_table(TABLE, CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield IngestQueueStore(record_tables)
    record_tables.execute(f"DELETE FROM {TABLE}")


def _row(queue, image_id, *, state=STATE_WAITING, queued_at=EARLY, **columns):
    """One historical row, as the old drainer's enqueue left it."""
    values = {
        "image_id": image_id,
        "source_url": f"https://example.test/{image_id}.jpg",
        "queued_at": queued_at,
        "released_by": "intake_accept",
        "state": state,
        "meta": json.dumps({"dh_id": 41, "dealer_id": "D-9"}),
        **columns,
    }
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    queue.db.execute(f"INSERT INTO {TABLE} ({names}) VALUES ({marks})", list(values.values()))


# --- the shape of one row, with no database ------------------------------------


def test_nothing_writes_the_old_queue_any_more():
    """The drainer is gone, and with it every way of putting a row in the line."""
    for name in ("enqueue", "claim_next", "finish", "requeue", "release_stale", "delete", "clear"):
        assert not hasattr(IngestQueueStore, name), name


def test_unreadable_metadata_is_an_empty_dict_and_not_an_exception():
    """A screen listing the rows must not stop dead on one bad `meta` column.

    Three shapes answer `{}`: nothing at all, text that is not JSON, and JSON that
    parses to something other than an object. The round trip is asserted too, or
    all three would be satisfied by a function that always said `{}`.
    """
    assert normalise({"image_id": "a", "meta": ""})["meta"] == {}
    assert normalise({"image_id": "a", "meta": "{not json at all"})["meta"] == {}
    assert normalise({"image_id": "a", "meta": "[1, 2, 3]"})["meta"] == {}
    stored = json.dumps({"dh_id": 41, "dealer_id": "D-9"})
    assert normalise({"image_id": "a", "meta": stored})["meta"] == {"dh_id": 41, "dealer_id": "D-9"}


def test_the_row_never_says_the_probe_was_declined_when_it_said_nothing():
    """NULL is not False: rows written before the reorder carry all three."""
    assert normalise({"image_id": "a", "want_scene": None})["want_scene"] is None
    assert normalise({"image_id": "a", "want_scene": 0})["want_scene"] is False
    assert normalise({"image_id": "a", "want_scene": 1})["want_scene"] is True


def test_a_state_no_reader_knows_reads_back_as_waiting():
    """A hand-written row holding 'Queued' must not reach a screen as a fifth word."""
    assert normalise({"image_id": "a", "state": "Queued"})["state"] == STATE_WAITING
    assert normalise({"image_id": "a", "state": "DONE"})["state"] == STATE_DONE


# --- reading rows back -----------------------------------------------------------


def test_an_absent_intake_id_reads_back_empty_rather_than_padded(queue):
    """`CHAR(64)` blank-pads on read, and sixty-four spaces are truthy."""
    _row(queue, "img-nokey")

    row = queue.get("img-nokey")
    assert row["intake_id"] == ""
    assert row["meta"] == {"dh_id": 41, "dealer_id": "D-9"}
    assert queue.get("img-never-queued") is None
    assert queue.get("  ") is None


def test_a_page_of_photographs_is_one_lookup(queue):
    """`GET /intake` decorates a whole page; an id with no row is simply absent."""
    _row(queue, "img-a", state=STATE_DONE)
    _row(queue, "img-b", state=STATE_ERROR)

    found = queue.for_ids(["img-a", " img-b ", "img-never-queued", ""])

    assert set(found) == {"img-a", "img-b"}
    assert found["img-a"]["state"] == STATE_DONE
    assert found["img-b"]["state"] == STATE_ERROR
    assert queue.for_ids([]) == {}


def test_the_waiting_line_lists_oldest_first_and_the_log_newest_first(queue):
    """`waiting` is the drain order; everything else is a log, latest at the top."""
    _row(queue, "img-third", queued_at=LATEST)
    _row(queue, "img-first", queued_at=EARLY)
    _row(queue, "img-second", queued_at=LATER)
    _row(queue, "img-done", state=STATE_DONE, queued_at=LATER)

    waiting = [row["image_id"] for row in queue.all(state=STATE_WAITING)]
    assert waiting == ["img-first", "img-second", "img-third"]

    everything = [row["image_id"] for row in queue.all()]
    assert everything[0] == "img-third"
    assert set(everything) == {"img-first", "img-second", "img-third", "img-done"}

    assert queue.all(state="queued") == [], "a state that cannot exist narrows to nothing"


def test_the_counts_read_the_line_as_it_was_left(queue):
    _row(queue, "img-late", queued_at=LATER)
    _row(queue, "img-early", queued_at=EARLY)
    _row(queue, "img-held", state=STATE_RUNNING)
    _row(queue, "img-done", state=STATE_DONE)

    assert queue.depth() == 2
    assert queue.oldest() == EARLY
    assert queue.counts() == {STATE_WAITING: 2, STATE_RUNNING: 1, STATE_DONE: 1,
                              STATE_ERROR: 0, "total": 4}
    assert queue.count() == 4
    assert queue.count(STATE_DONE) == 1
    assert queue.count("queued") == 0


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
