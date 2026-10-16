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
