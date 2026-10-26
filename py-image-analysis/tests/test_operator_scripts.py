"""The operator scripts' free parts: the corpus fill's mark, and the refill's jobs."""
import importlib.util
from pathlib import Path

import pytest

from app.core.job_store import JobStore
from app.core.pipeline_record import TABLE as PIPELINE_TABLE
from app.core.pipeline_record import PipelineStore
from app.core.visit_db import VisitDetail

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _script(name):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fill = _script("fill_corpus")
refill = _script("refill_last_uploads")

LINK = "https://example.invalid/fill.jpg"


# --- fill_corpus: a filled photo is counted as corpus -----------------------------


@pytest.fixture
def pipeline(record_tables):
    store = PipelineStore(record_tables)
    store.db  # noqa: B018 -- creates the table
    record_tables.execute(f"DELETE FROM {PIPELINE_TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {PIPELINE_TABLE}")


def test_a_new_fill_photo_is_counted_as_corpus(pipeline):
    """`ingest_image` has just marked it `described`: that, and no row, become corpus."""
    pipeline.mark("img-described", "described", source_url=LINK)

    assert fill.mark_corpus(pipeline, "img-described", LINK) is True
    assert fill.mark_corpus(pipeline, "img-absent", LINK) is True

    assert pipeline.get("img-described")["state"] == "corpus"
    assert pipeline.get("img-absent")["state"] == "corpus"


@pytest.mark.parametrize("state", ["held", "in_review", "cleared", "staged"])
def test_a_photo_further_along_keeps_its_state(pipeline, state):
    pipeline.mark("img-upload", state, source_url=LINK)

    assert fill.mark_corpus(pipeline, "img-upload", LINK) is False
    assert pipeline.get("img-upload")["state"] == state


# --- fill_corpus: lanes, each one photo at a time ----------------------------------


@pytest.fixture
def points(record_tables):
    """Thirty visit photos, dh_id 100..129, none of them in the corpus yet."""
    from app.core import visit_index

    record_tables.ensure_table(visit_index.TABLE, visit_index.CREATE_TABLE_SQL)
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")
    record_tables.execute_many(
        f"INSERT INTO {visit_index.TABLE} (dh_id, source_url, latitude, longitude) VALUES (%s, %s, 0, 0)",
        [(dh_id, f"https://example.invalid/{dh_id}.jpg") for dh_id in range(100, 130)])
    yield record_tables
    record_tables.execute(f"DELETE FROM {visit_index.TABLE}")


def test_lanes_share_the_photos_out_with_none_left_over_and_none_twice(points):
    from app.core.url_record import UrlRecordStore

    urls = UrlRecordStore(points)
    everything = fill.newest_links(100, db=points, urls=urls)
    lanes = [fill.newest_links(100, lane=(i, 4), db=points, urls=urls) for i in range(4)]

    assert len(everything) == 30
    assert sorted(sum(lanes, [])) == sorted(everything)
    # Each lane newest first, like the whole run.
    assert lanes[1] == [f"https://example.invalid/{dh_id}.jpg" for dh_id in range(129, 100, -4)]


def test_a_photo_that_failed_is_offered_again_and_a_stored_one_is_not(points):
    """With ten lanes Gemini answers 429 at times; a photo whose retries ran out
    must come back on the next run, not stay out of the corpus for good."""
    from app.core.url_record import UrlRecordStore

    urls = UrlRecordStore(points)
    urls.put({"source_url": "https://example.invalid/129.jpg", "image_id": "img-129", "status": "success"})
    urls.put({"source_url": "https://example.invalid/128.jpg", "image_id": "", "status": "error"})

    offered = fill.newest_links(3, db=points, urls=urls)

    assert offered == [f"https://example.invalid/{dh_id}.jpg" for dh_id in (128, 127, 126)]


def test_each_lane_gets_its_share_of_the_count_and_the_cap():
    commands = fill.lane_commands(count=1001, max_inr=250.0, lanes=10, dry_run=False)

    def value(command, flag):
        return command[command.index(flag) + 1]

    assert [value(c, "--lane") for c in commands] == [f"{i}/10" for i in range(10)]
    assert {value(c, "--count") for c in commands} == {"101"}
    assert sum(float(value(c, "--max-inr")) for c in commands) <= 250.0
    assert not any("--dry-run" in c for c in commands)


def test_a_lane_runs_numpy_on_one_thread():
    """One photo at a time gains nothing from a math thread per core, and each one
    reserves memory: 453 MB committed a lane, 99 MB on one thread. Sixty lanes
    committed 28 GB and took the laptop to 54.7 of its 61.2 GB."""
    env = fill.lane_env({"PATH": "x"})

    assert env["PATH"] == "x"
    assert env["OPENBLAS_NUM_THREADS"] == env["OMP_NUM_THREADS"] == env["MKL_NUM_THREADS"] == "1"


def test_the_lanes_totals_add_up():
    lines = ["finished: 3 stored, 1 failed, $0.0010 (Rs 0.1) in 1.0 min",
             "[  50.0 min] 50/100 done 50 failed 0 spent $0.0120 (Rs 1.1) 4.0 s a photo",
             "finished: 2 stored, 0 failed, $0.0005 (Rs 0.0) in 1.0 min"]
    assert fill.add_up(lines) == (5, 1, pytest.approx(0.0015))


# --- refill_last_uploads: intake jobs, the feeder's shape --------------------------


def visit(dh_id, url=None):
    return VisitDetail(
        source_url=f"https://example.invalid/{dh_id}.jpg" if url is None else url,
        dh_id=dh_id, dealer_id="D1", post_user="u1", location="Pune",
        latitude=18.5, longitude=73.8, visit_date="2026-10-15",
    )


def test_the_refill_adds_one_intake_job_per_visit_in_the_feeders_shape(record_tables):
    jobs = JobStore(record_tables)
    visits = [visit(1), visit(2, url=""), visit(3), visit(4)]
    known = {"https://example.invalid/4.jpg"}  # already logged by the corpus

    assert refill.add_intake_jobs(visits, jobs, known) == 2

    rows = record_tables.select(
        "SELECT step, subject, dh_id FROM pipeline_jobs ORDER BY job_id", [])
    assert [(row["step"], row["subject"], row["dh_id"]) for row in rows] == [
        ("intake", "dh:1", 1), ("intake", "dh:3", 3)]
    job = jobs.pending_for("intake", "dh:3")
    assert (job["source_url"], job["dealer_id"], job["post_user"]) == (
        "https://example.invalid/3.jpg", "D1", "u1")
    assert job["meta"] == {"visit_date": "2026-10-15", "latitude": 18.5, "longitude": 73.8,
                           "location": "Pune", "source": "refill"}
    # A repeat run adds nothing: both visits already wait.
    assert refill.add_intake_jobs(visits, jobs, known) == 0


def test_the_refill_reads_its_stretch_forward_the_feeders_way():
    class Crm:
        rows = [visit(n) for n in (5, 6, 7, 8, 9, 10)]

        def new_since(self, dh_id, limit=500):
            return [row for row in self.rows if row.dh_id > dh_id][:2]

    found = refill.visits_between(Crm(), 6, 9, {6, 8, 9, 10})

    assert [one.dh_id for one in found] == [6, 8, 9]
