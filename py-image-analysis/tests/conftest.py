"""Pytest fixtures.

The suite never touches the real Gemini API: the embedding
provider and the vector store are replaced with in-process fakes, and images
are written to a per-test temporary directory.

The three record logs are the exception. They are PostgreSQL tables now, and a
fake would test the fake -- what is worth testing is that a `DECIMAL(9,6)` gives
back the score that went in, that an over-long URL is cut to the column width
rather than rejected, and that re-submitting a link updates its row instead of
colliding on the primary key. None of that exists without a server, so the
record tests run against a real one and SKIP when there is none. There is no
SQLite fallback any more, in the suite or in the application.

Point them at a database with TEST_RECORD_DB_HOST (falling back to
RECORD_DB_HOST), and see `_test_settings` below for the guard rail on which
database they are willing to write to. With no server the log assertions do not
run at all -- so `docker compose up -d` before a run that is meant to cover them.
"""
import hashlib
import io
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from PIL import Image

os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key-not-real")
# `Settings` refuses a blank RECORD_DB_HOST, because the vectors live in
# `image_vectors` in that database and an install without one cannot store a
# single one. A checkout with no `.env` would therefore fail at COLLECTION --
# every test, including the hundreds that never open a socket -- so when no host
# is configured anywhere the suite names one that cannot resolve.
# `_test_settings` reads that name back as "no server configured" and the record
# tests skip, exactly as a blank host used to make them skip.
#
# `.env` is consulted by hand here because pydantic reads it *after* this line
# and only into `Settings`, never into `os.environ`: without this a developer
# who configured the server the normal way would have it overridden by the
# placeholder and see every record test skip.
NO_RECORD_DB = "record-db.invalid"
if not (
    os.environ.get("RECORD_DB_HOST")
    or dotenv_values(Path(__file__).resolve().parents[1] / ".env").get("RECORD_DB_HOST")
):
    os.environ["RECORD_DB_HOST"] = NO_RECORD_DB
os.environ["SEED_SAMPLE_IMAGE"] = "false"
# No cache under test. A developer's .env points REDIS_URL at the local
# container, and a suite that read through it would see one test's counts in
# the next. tests/test_cache.py drives the cache with its own stand-in.
os.environ["REDIS_URL"] = ""
# `TestClient` runs the lifespan, and the lifespan starts the background loops,
# which would read the CRM and the record database between tests.
os.environ["BACKGROUND_TASKS_ENABLED"] = "false"
# The location search reads its own index in the record database when there is
# one. Under test there is not, and every search would wait on a connection to
# find that out, so it is off and the search asks the test's CRM reader directly.
# tests/test_visit_index.py drives the index itself.
os.environ["VISIT_INDEX_ENABLED"] = "false"
# No config-manager, ever, under pytest. `get_settings()` fetches from it first,
# and app/core/config_manager.py reads an UNSET APP_ENV as stage -- so on a
# machine that can reach the private network, a bare `pytest` would pull stage's
# credentials into os.environ before a single test ran, and `_test_settings`
# below would then take stage's RECORD_DB_HOST for the record tests' server.
# This is the client's own escape hatch and it is NOT `setdefault`: the suite
# reads its settings from this file and `.env`, and nowhere else.
os.environ["CONFIG_FROM_ENV"] = "true"
# `app/core/db_guard.py` reads this: with it set, both connection layers refuse any
# database or schema whose name does not end in `_test`, so a test that builds a
# database object from `.env` fails instead of writing to the live stage tables.
os.environ["UZI_TEST_SUITE"] = "1"
# The configured record database, under pytest, IS the test one. `.env` names the
# live stage database, and anything that reached for `get_record_db()` -- a store
# built with no database, a cached singleton, a background loop -- wrote there: on
# 2026-10-26 a verdict test left a row in the live `submission_verdicts`, re-keyed
# the live `image_reviews` under the deployed code, and a stage job followed it.
# Set before `get_settings()` is first read, so no path can see the live tables;
# `record_db_is_the_test_schema` below also hands the shared test pool to it.
# The stage database is the same server and the same live database, so it is routed
# the same way -- the one pooled connection that was never pointed at the test target.
def point_suite_at_test_db(environ):
    if environ.get("TEST_RECORD_DB_NAME"):
        environ["RECORD_DB_NAME"] = environ["TEST_RECORD_DB_NAME"]
        environ["STAGE_DB_NAME"] = environ["TEST_RECORD_DB_NAME"]
    else:
        environ["RECORD_DB_SCHEMA"] = environ.get("TEST_RECORD_DB_SCHEMA", "uzi_test")
        environ["STAGE_DB_SCHEMA"] = environ["RECORD_DB_SCHEMA"]


point_suite_at_test_db(os.environ)
# Every image in this suite comes out of `make_image` below: a 64x64 rectangle
# of one flat colour. That is precisely what the local quality gate exists to
# refuse -- no edge detail at all, and under its size floor -- so left on it
# would withhold the vision probe from every test that has nothing to do with
# it. Off by default here, and turned on explicitly by the tests that are about
# it (tests/test_image_quality.py). `setdefault`, so a deliberate
# QUALITY_GATE_ENABLED=true in the environment still wins.
os.environ.setdefault("QUALITY_GATE_ENABLED", "false")
# Layer three off for the whole suite, and NOT `setdefault`. Every other switch
# here defers to a deliberate value in the environment; this one overrides it,
# because the environment that matters is `.env` and a developer who has turned
# the judge on to use the app would otherwise have the test suite make a live
# `generateContent` call per comparison -- real money, real latency, and a
# different answer every run. Layer three is exercised against a fake client in
# tests/test_judgement.py and a fake `judge_pair` in tests/test_comparison_api.py,
# which is where a judgement's behaviour is actually pinned down.
os.environ["JUDGE_ENABLED"] = "false"
# The intake gate now sits inside `EmbeddingService.ingest_image`, so with it on
# every ingest test in this suite would make a live `generateContent` call --
# real money, real latency, and a refusal on the flat 64x64 rectangles the suite
# ingests. Off for the suite; the tests that are ABOUT the gate turn it on and
# inject a fake client. NOT `setdefault`: the environment that matters is `.env`,
# and a developer who has enabled the gate to use the app must not have the test
# suite start spending because of it.
os.environ["INTAKE_GATE_INGEST"] = "false"
# The upright check is one more live `generateContent` per ingest, for the same
# reasons as the two above. Off for the suite; tests/test_upright.py pins it down
# against a fake transport.
os.environ["UPRIGHT_ENABLED"] = "false"
# And the same again for the tamper check: one more paid call on every accepted
# photograph, resolved lazily inside `ingest_image` and never fatal by design, so
# left on it would bill a live account from any test that ingests with a record
# database configured. The tests that are about it switch it on with a fake.
os.environ["TAMPER_CHECK_ENABLED"] = "false"
# No test buys a candidate's questionnaire; the tests that are about it pass their own.
os.environ["CANDIDATE_READ_ON_DEMAND"] = "0"

# The near-copy check spends nothing, but it writes a print per ingest and, for
# a candidate with none, downloads the photograph -- and the suite's links are
# placeholders. Off for the suite; tests/test_near_copy.py turns it on with a
# fake print store.
os.environ["NEAR_COPY_ENABLED"] = "false"

from app.config import get_settings  # noqa: E402
from app.core.gemini_client import GeminiAPIError  # noqa: E402
from app.core.intake_record import CREATE_TABLE_SQL as INTAKE_DDL  # noqa: E402
from app.core.intake_record import TABLE as INTAKE_TABLE  # noqa: E402
from app.core.intake_record import IntakeRecordStore  # noqa: E402
from app.core.match_record import CREATE_TABLE_SQL as MATCH_DDL  # noqa: E402
from app.core.match_record import TABLE as MATCH_TABLE  # noqa: E402
from app.core.match_record import MatchRecordStore  # noqa: E402
from app.core.record_db import RecordDatabase, RecordDatabaseError  # noqa: E402
from app.core.scene_record import CREATE_TABLE_SQL as SCENE_DDL  # noqa: E402
from app.core.scene_record import TABLE as SCENE_TABLE  # noqa: E402
from app.core.scene_record import SceneRecordStore  # noqa: E402
from app.core.url_record import CREATE_TABLE_SQL as URL_DDL  # noqa: E402
from app.core.url_record import TABLE as URL_TABLE  # noqa: E402
from app.core.url_record import UrlRecordStore  # noqa: E402
from app.core.vector_store_pg import CREATE_TABLE_SQL as VECTOR_DDL  # noqa: E402
from app.core.vector_store_pg import TABLE as VECTOR_TABLE  # noqa: E402
from app.core.verdict_record import CREATE_TABLE_SQL as VERDICT_DDL  # noqa: E402
from app.core.verdict_record import TABLE as VERDICT_TABLE  # noqa: E402
from app.core.verdict_rule_store import CREATE_TABLE_SQL as VERDICT_RULES_DDL  # noqa: E402
from app.core.verdict_rule_store import TABLE as VERDICT_RULES_TABLE  # noqa: E402
from app.core.job_store import CREATE_TABLE_SQL as JOB_DDL  # noqa: E402
from app.core.job_store import TABLE as JOB_TABLE  # noqa: E402
from app.core.submission_verdict import CREATE_TABLE_SQL as SUBMISSION_DDL, TABLE as SUBMISSION_TABLE  # noqa: E402
from app.core.feeder import CREATE_TABLE_SQL as FEED_DDL  # noqa: E402
from app.core.feeder import FEED_TABLE  # noqa: E402
from app.core.feeder import SWITCH_TABLE as FEED_SWITCH_TABLE  # noqa: E402
from app.core.feeder import SWITCH_TABLE_SQL as FEED_SWITCH_DDL  # noqa: E402
from app.core.vector_store import VectorStore  # noqa: E402
from app.core.vision_client import SceneAnalysis  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.embedding_service import EmbeddingService, get_embedding_service  # noqa: E402

EMBED_DIM = 8

# --- the record database -----------------------------------------------------
#
# Its own database or its own schema, never the live tables. Every record test starts from an
# empty table, which means DELETE, and a suite that can be pointed at production
# by an unset environment variable will eventually be pointed at production.
# The name must end in `_test` and that is not negotiable in code.
TEST_DB_SUFFIX = "_test"


def _test_settings():
    """Settings for the throwaway record database, or None if none is configured.

    Three sources, in order: `TEST_RECORD_DB_*` in the environment, then
    `RECORD_DB_*` in the environment, then whatever the application itself
    resolved -- which is what picks the server up out of `.env`. That last step
    matters: a developer who configures the server the normal way, in `.env`,
    and then runs a bare `pytest` would otherwise see every record test skip
    while believing they had been covered.

    Never the live tables, though. Either the database is a `_test` one
    (`TEST_RECORD_DB_NAME`), or it is the configured database with every table
    in a `_test` schema (`TEST_RECORD_DB_SCHEMA`, default `uzi_test`), because
    every record test empties every table it touches.
    """
    configured = get_settings()
    host = (
        os.environ.get("TEST_RECORD_DB_HOST")
        or os.environ.get("RECORD_DB_HOST")
        or configured.record_db_host
    )
    if not host or host == NO_RECORD_DB:
        return None
    # Two ways to be safe, and one of them is required: a database whose name
    # ends in `_test`, or the configured database with a schema that does. The
    # second is the default, because the application login can create a schema
    # but not a database.
    name = os.environ.get("TEST_RECORD_DB_NAME")
    schema = ""
    if name:
        if not name.endswith(TEST_DB_SUFFIX):
            raise RuntimeError(
                f"TEST_RECORD_DB_NAME must end in {TEST_DB_SUFFIX!r}; got {name!r}. "
                "The record tests empty every table they touch."
            )
    else:
        name = configured.record_db_name
        schema = os.environ.get("TEST_RECORD_DB_SCHEMA", "uzi_test")
        if not schema.endswith(TEST_DB_SUFFIX):
            raise RuntimeError(
                f"TEST_RECORD_DB_SCHEMA must end in {TEST_DB_SUFFIX!r}; got {schema!r}. "
                "The record tests empty every table they touch."
            )
    return configured.model_copy(
        update={
            "record_db_host": host,
            "record_db_port": int(
                os.environ.get("TEST_RECORD_DB_PORT")
                or os.environ.get("RECORD_DB_PORT")
                or configured.record_db_port
            ),
            "record_db_user": os.environ.get("TEST_RECORD_DB_USER")
            or os.environ.get("RECORD_DB_USER")
            or configured.record_db_user,
            "record_db_password": os.environ.get("TEST_RECORD_DB_PASSWORD")
            or os.environ.get("RECORD_DB_PASSWORD")
            or configured.record_db_password,
            "record_db_name": name,
            "record_db_schema": schema,
            "record_db_pool_size": 2,
        }
    )


@pytest.fixture(scope="session")
def record_db():
    """A PostgreSQL record database on the test tables, or None when there is none.

    None rather than a skip: most of the suite does not care, and `service`
    below switches the logs off rather than dragging every fraud and scene test
    down with them. The tests that DO care take `record_tables`, which skips.

    There was a SQLite fallback here so the log tests ran on a laptop with no
    server. It went with the application's -- the suite cannot keep exercising a
    backend the service no longer has, or it proves the translation rather than
    the statements. The cost is real and is the point: with no server, "one row
    per candidate, each carrying its link" is asserted nowhere that runs. Start
    the container before a run that is meant to cover the logs.
    """
    settings = _test_settings()
    database = None
    if settings is not None:
        try:
            if settings.record_db_schema:
                # The schema has to exist before a connection can search it, so
                # this one is opened without it. It is a bare driver connection
                # and not a RecordDatabase, because the db guard refuses any
                # database object with no test schema and must stay unconditional.
                import psycopg
                import psycopg.sql

                try:
                    with psycopg.connect(
                        host=settings.record_db_host,
                        port=int(settings.record_db_port),
                        user=settings.record_db_user,
                        password=settings.record_db_password,
                        dbname=settings.record_db_name,
                        connect_timeout=int(settings.record_db_connect_timeout),
                        autocommit=True,
                        **({"sslmode": settings.record_db_sslmode.strip()}
                           if (settings.record_db_sslmode or "").strip() else {}),
                    ) as bootstrap:
                        bootstrap.execute(
                            psycopg.sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                                psycopg.sql.Identifier(settings.record_db_schema)))
                except psycopg.Error as exc:
                    raise RecordDatabaseError(str(exc)) from exc
            database = RecordDatabase(settings)
            # `RecordDatabase.__init__` opens no socket -- it validates the
            # settings and builds an empty pool. So the unreachable-server case
            # only surfaces on the first statement, and creating the tables
            # below used to raise straight out of the fixture and ERROR every
            # test in the session rather than leaving them to skip. Probe here,
            # inside the `except`, so "configured but not running" degrades the
            # same way "not configured" does.
            database.ensure_table(URL_TABLE, URL_DDL)
            database.ensure_table(MATCH_TABLE, MATCH_DDL)
            database.ensure_table(SCENE_TABLE, SCENE_DDL)
            database.ensure_table(INTAKE_TABLE, INTAKE_DDL)
            # Tests that used to skip for want of a database, now that there is
            # one: each finds its table here rather than building it first.
            database.ensure_table(VECTOR_TABLE, VECTOR_DDL)
            database.ensure_table(VERDICT_TABLE, VERDICT_DDL)
            database.ensure_table(VERDICT_RULES_TABLE, VERDICT_RULES_DDL)
            database.ensure_table(JOB_TABLE, JOB_DDL)
            database.ensure_table(FEED_TABLE, FEED_DDL)
            database.ensure_table(FEED_SWITCH_TABLE, FEED_SWITCH_DDL)
        except RecordDatabaseError:
            if database is not None:
                database.close()
            database = None
    # Always a yield, never a return: a generator fixture that returns yields
    # nothing at all, and pytest reports that as an error rather than as None.
    yield database
    if database is not None:
        database.close()


@pytest.fixture(autouse=True)
def clean_record_tables(record_db):
    """Empty the three logs before **every** test that has a database at all.

    Autouse, and that is the whole point. It used to run only for tests that
    asked for `record_tables` — but the logs are written by `url_log_enabled` and
    `match_log_enabled`, not by whether a test declared an interest in them, so
    every test using `client` was writing rows into the same real tables and
    every test that did not truncate inherited them. That made assertions on
    counts and totals depend on which tests had run before, and the suite failed
    a different two to ten tests on each run. Reproduced on an unmodified
    checkout, so it long predates the visit join.

    Emptied before rather than after, so a run that died mid-test leaves the
    evidence behind and the next run still starts clean.
    """
    if record_db is None:
        return
    record_db.ensure_table(SUBMISSION_TABLE, SUBMISSION_DDL)
    record_db.execute(f"DELETE FROM {SUBMISSION_TABLE}")
    record_db.execute(f"DELETE FROM {URL_TABLE}")
    record_db.execute(f"DELETE FROM {MATCH_TABLE}")
    record_db.execute(f"DELETE FROM {SCENE_TABLE}")
    record_db.execute(f"DELETE FROM {INTAKE_TABLE}")
    record_db.execute(f"DELETE FROM {JOB_TABLE}")
    record_db.execute(f"DELETE FROM {FEED_TABLE}")
    record_db.execute(f"DELETE FROM {FEED_SWITCH_TABLE}")


class _SuiteRecordDb:
    """The test database behind the global accessor. Closing it is the session's
    job, so `reset_record_db()` in a test cannot shut the pool every test shares."""

    def __init__(self, database):
        self._database = database

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._database, name)


class _NoRecordDb:
    """No test database: the global accessor refuses rather than reaching `.env`'s."""

    def close(self):
        pass

    def __getattr__(self, name):
        from app.core.record_db import RecordDatabaseError

        raise RecordDatabaseError("No test record database; the suite never uses the configured one.")


@pytest.fixture(autouse=True)
def record_db_is_the_test_schema(record_db, monkeypatch):
    """`get_record_db()` under pytest is the test schema, never `.env`'s database.

    `.env` names the live stage database, and code that reaches for the global
    accessor -- a store built with no database, as `SubmissionVerdictStore()` is in
    the verdict step -- used to write there: on 26 October a verdict test put a row
    in the live `submission_verdicts` and re-keyed the live `image_reviews` while
    the deployed code still wrote the old key.
    """
    from app.core import record_db as module

    monkeypatch.setattr(module, "_record_db",
                        _SuiteRecordDb(record_db) if record_db is not None else _NoRecordDb())


@pytest.fixture(autouse=True)
def stage_db_is_built_fresh(monkeypatch):
    """The `get_stage_db()` singleton is rebuilt from the suite's settings each test.

    A handle cached by an earlier test, or by an import, would outlive the settings
    the suite routes to the test schema.
    """
    from app.core import stage_db as module

    module.reset_stage_db()
    yield
    module.reset_stage_db()


@pytest.fixture
def record_tables(record_db, clean_record_tables):
    """The record database, already emptied — or a skip when there is none.

    The emptying is `clean_record_tables`'s job now; this is the handle, and the
    skip for the tests that genuinely cannot run without a server.
    """
    if record_db is None:
        pytest.skip(
            "No record database. Set TEST_RECORD_DB_HOST (and RECORD_DB_USER/"
            "RECORD_DB_PASSWORD), and create the databases with "
            "scripts/postgres_init.sql."
        )
    return record_db


def make_image(width: int = 64, height: int = 64, fmt: str = "PNG", colour=(70, 130, 180)) -> bytes:
    """Return encoded image bytes of the requested size."""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buf, format=fmt)
    return buf.getvalue()


class FakeGeminiClient:
    """Deterministic stand-in for the Gemini embedding API.

    Embeddings are derived from a hash of the input, so identical input always
    yields an identical vector and different input yields a different one.

    `embed_image` is the whole surface, because it is the whole surface of the
    real client: `embed_text` is gone, and this fake deliberately does not keep
    it. A fake that still answered text would let a caller reintroduce a text
    embed and pass here while failing against the live client with an
    AttributeError.
    """

    def __init__(self):
        self.image_calls: List[Tuple[bytes, str, str]] = []
        self.fail_with: Optional[Exception] = None

    @staticmethod
    def _vector(payload: bytes) -> List[float]:
        digest = hashlib.sha256(payload).digest()
        return [digest[i] / 255.0 for i in range(EMBED_DIM)]

    async def embed_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", task_type: str = "RETRIEVAL_DOCUMENT") -> List[float]:
        if self.fail_with:
            raise self.fail_with
        self.image_calls.append((image_bytes, mime_type, task_type))
        return self._vector(image_bytes)

    async def close(self):
        pass


class FakeVisionClient:
    """Stand-in for the generateContent scene probe.

    Answers are canned; what the tests care about is that the probe is called
    once per ingest and that a failure does not take the image down with it.
    """

    def __init__(self):
        self.calls: List[Tuple[bytes, str]] = []
        self.fail_with: Optional[Exception] = None
        self.scene = SceneAnalysis(
            people_count=2,
            scene="Building Construction",
            construction_state="Masonry",
            summary="Workers laying brick on an unfinished two-storey structure.",
            equipment=["concrete mixer"],
            materials=["bricks", "sand"],
            activity_level="Moderate",
            ppe_observed=["helmet"],
            model="fake-vision",
            total_tokens=910,
            prompt_tokens=803,
            output_tokens=107,
            thought_tokens=0,
        )

    async def analyse_image(self, image_bytes: bytes, mime_type: str = "image/jpeg") -> SceneAnalysis:
        if self.fail_with:
            raise self.fail_with
        self.calls.append((image_bytes, mime_type))
        return self.scene

    async def close(self):
        pass


class InMemoryVectorStore(VectorStore):
    """Minimal VectorStore implementation backed by a dict.

    Mirrors the store's contract: cosine *similarity* (higher is better),
    metadata returned on query, and unknown-id deletes that do not raise.
    """

    def __init__(self):
        self.records: Dict[str, Tuple[List[float], Dict[str, Any]]] = {}

    @staticmethod
    def _cosine(a: List[float], b: List[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)

    def upsert(self, ids, embeddings, metadatas=None):
        metadatas = metadatas or [{} for _ in ids]
        for doc_id, embedding, metadata in zip(ids, embeddings, metadatas):
            self.records[doc_id] = (list(embedding), dict(metadata or {}))

    @staticmethod
    def _matches(metadata: Dict[str, Any], filter_metadata: Dict[str, Any]) -> bool:
        """Evaluate the subset of the filter language the app uses.

        A bare value is an equality test; a dict is a set of operators, all of
        which must hold. The geo pre-filter depends on $gte/$lte, and the
        cross-user stage on $ne, so a fake that only did equality would let
        those stages pass untested.
        """
        for key, condition in filter_metadata.items():
            value = metadata.get(key)
            if not isinstance(condition, dict):
                if value != condition:
                    return False
                continue
            for operator, operand in condition.items():
                if operator == "$eq" and value != operand:
                    return False
                if operator == "$ne" and value == operand:
                    return False
                if operator in ("$gte", "$lte", "$gt", "$lt"):
                    if value is None:
                        return False
                    if operator == "$gte" and not value >= operand:
                        return False
                    if operator == "$lte" and not value <= operand:
                        return False
                    if operator == "$gt" and not value > operand:
                        return False
                    if operator == "$lt" and not value < operand:
                        return False
                if operator == "$in" and value not in operand:
                    return False
                if operator == "$nin" and value in operand:
                    return False
        return True

    def search(self, query_embedding, top_k=5, filter_metadata=None):
        scored = []
        for doc_id, (embedding, metadata) in self.records.items():
            if filter_metadata and not self._matches(metadata, filter_metadata):
                continue
            score = max(0.0, min(1.0, self._cosine(query_embedding, embedding)))
            scored.append((doc_id, score, metadata))
        scored.sort(key=lambda row: row[1], reverse=True)
        return scored[:top_k]

    def delete(self, ids):
        for doc_id in ids:
            self.records.pop(doc_id, None)

    def clear(self):
        self.records.clear()

    def get(self, doc_id):
        record = self.records.get(doc_id)
        return dict(record[1]) if record else None

    def get_vector(self, doc_id):
        """The stored values. Not part of `VectorStore` -- `PgVectorStore` has it.

        Here so the half-ingested path is exercised: an image whose vector is
        already stored but whose scene is missing must have its metadata
        refreshed without a second `embedContent`, and that upsert needs the
        values back.
        """
        record = self.records.get(doc_id)
        return list(record[0]) if record else None

    def exists(self, doc_id):
        return doc_id in self.records

    def count(self):
        return len(self.records)


class _NoVisits:
    """The visit database, answering nothing.

    Stands in for `dealerhistory` in every test that does not deliberately fake
    it. It has to be *something* rather than nothing, because `/main/match` now
    joins each link back to the visit it was logged for -- and the real one is a
    remote MySQL over the corporate network, four seconds a call because the
    column has no index. Left live, that made a unit test's timing depend on a
    VPN, which is how a suite starts failing for reasons that have nothing to do
    with the code.

    Tests that care about the join install their own fake -- see
    `tests/test_match_visit.py`.
    """

    def details_for_urls(self, urls):
        return {}

    # What `app.core.dealer_search` asks for. Every worklist route now resolves
    # its dealers' names, addresses and states through that module, so a stub
    # missing these lets the real remote MySQL back in through a door the
    # `main_api` patch does not cover -- see `no_live_clients`.
    def dealer_profiles(self, dealer_ids):
        return {}

    def dealer_names(self, dealer_ids):
        return {}

    def dealers_matching(self, query, limit=500):
        return []


@pytest.fixture(autouse=True)
def seed_stage_ladder(request):
    """Every test reads the stage ladder that ships, never the one published.

    Stages are rows now, and the ladder in force is read off the configured record
    database -- which, on a developer machine, is the shared staging one. A stage
    somebody added there would change what `stage_index` and the schema enum answer
    in the middle of an unrelated test. The stage-ladder tests pin their own.

    `@pytest.mark.live_ladder` opts out: the end-to-end test drives the real routes
    against the test database and has to see the ladder they publish.
    """
    from app.core import stage_ladder

    if "live_ladder" in request.keywords:
        stage_ladder.invalidate()
        yield
        stage_ladder.invalidate()
        return
    with stage_ladder.pin(stage_ladder.seed()):
        yield


@pytest.fixture(autouse=True)
def no_live_clients(monkeypatch):
    """Stop a service built without fakes from reaching the real APIs.

    The vision probe and the three record stores are all resolved lazily, so a
    fixture that forgets to inject them would otherwise make live calls -- or
    write into the real database -- and still pass, because those failures are
    swallowed by design.

    The visit database is the same hazard arriving by a different door: it is
    reached through a module-level `get_visit_db()` rather than through the
    service, and a failure there is swallowed on purpose so a match survives the
    CRM being unreachable. Both halves of that are correct in production and
    wrong in a test, so it is stubbed here too.
    """

    def blocked(*_args, **_kwargs):
        raise AssertionError(
            "A test constructed a live Gemini client. Inject a fake instead."
        )

    monkeypatch.setattr("app.services.embedding_service.get_vision_client", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_scene_record_store", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_url_record_store", blocked)
    monkeypatch.setattr("app.services.embedding_service.get_match_record_store", blocked)
    monkeypatch.setattr("app.api.v1.main_api.get_visit_db", lambda: _NoVisits())
    # The SAME hazard through the other door. `app.core.dealer_search` imports
    # `get_visit_db` from `app.core.visit_db` at call time, so patching the
    # `main_api` name above does not cover it -- and every worklist route calls
    # into that module now, for the dealer names, the registered addresses and
    # the state mix. Unpatched, each of those opens a real connection to the
    # remote MySQL, whose failure `dealer_search` then swallows by design: the
    # test passes, slowly, over the corporate network. A test that wants the
    # lookups installs its own fake, as `tests/test_comparison_api.py` does.
    monkeypatch.setattr("app.core.visit_db.get_visit_db", lambda: _NoVisits())
    # The screens read names, places and states through the CRM directory, which
    # keeps a copy in the record database. Under test it passes straight through
    # to whatever CRM reader the test installed -- the fake above, or a test's
    # own -- so every test that fakes the CRM still fakes what the screens see.
    from app.core.crm_directory import CrmPassThrough

    monkeypatch.setattr("app.core.crm_directory.get_crm_directory", lambda: CrmPassThrough())
    # The intake log resolves its own store, and the endpoint swallows a failed
    # write on purpose -- so without this a route test would write a row into
    # whatever RECORD_DB_NAME points at, silently, and still pass. That is the
    # LIVE database on a developer's machine.
    monkeypatch.setattr("app.api.v1.endpoints.intake.get_intake_record_store", blocked)
    # Same hazard, one layer down: the gate inside `ingest_image` resolves its own
    # client and its own store, and both failures are swallowed by design. Belt
    # and braces with INTAKE_GATE_INGEST=false above -- that switch stops the
    # calls, and these make a test that turns it on without a fake fail loudly
    # rather than quietly bill a live account.
    monkeypatch.setattr("app.services.embedding_service.get_intake_record_store", blocked)
    monkeypatch.setattr("app.core.intake_gate.get_intake_client", blocked)
    # The pipeline cursor and the head office queue, blocked for exactly the
    # reason the intake log above is: both are resolved lazily inside the ingest
    # path, and `_mark` is never-fatal by design, so an unblocked test writes
    # rows into whatever RECORD_DB_NAME names -- the LIVE database on a
    # developer's machine -- and still passes, silently.
    #
    # `image_pipeline` makes that worse than the others rather than the same,
    # because it is the one MUTABLE table in the schema: a stray write does not
    # add a row that can be spotted and deleted later, it MOVES a real
    # photograph's state and resets the clock on how long it has been there. A
    # test that quietly marked a production photograph `held` would take it out
    # of the pipeline for good.
    #
    # A test that wants either installs its own store bound to `record_tables`,
    # the way tests/test_intake_challenge.py::wired does.
    monkeypatch.setattr("app.services.embedding_service.get_pipeline_store", blocked)
    monkeypatch.setattr("app.core.pipeline_record.get_pipeline_store", blocked)
    monkeypatch.setattr("app.core.review_record.get_review_store", blocked)
    # The tamper check's client and its log, on the same terms: both resolved
    # lazily, both swallowed on failure.
    monkeypatch.setattr("app.core.tamper_check.get_tamper_client", blocked)
    monkeypatch.setattr("app.core.tamper_record.get_tamper_record_store", blocked)
    # The building check fetches both photographs and asks Gemini, and swallows
    # either failure. Under test it is not asked unless a test installs a fake.
    from app.core.same_building import SameBuilding

    async def not_asked(*_args, **_kwargs):
        return SameBuilding()

    monkeypatch.setattr("app.core.same_building.ask", not_asked)
    monkeypatch.setattr("app.core.same_building.get_same_building_client", blocked)
    # The verdict rule versions and the verdict log, on the same terms. With no
    # record database the verdict path reads the starting rules and logs nothing,
    # so these only bite a test that configures a database and forgets a fake.
    monkeypatch.setattr("app.core.verdict_rule_store.get_verdict_rule_store", blocked)
    import datetime as _dt

    monkeypatch.setattr("app.core.intake_model._today", lambda: _dt.date(2099, 1, 1))
    # And the verdict path reads the starting rules without asking a store, so a
    # judge test is not handed a "could not be read" gap it never asked for.
    from app.core.verdict_rules import STARTING_RULE_SET

    monkeypatch.setattr("app.core.judgement.active_rule_set",
                        lambda settings=None: (STARTING_RULE_SET, None, ""))
    monkeypatch.setattr("app.core.verdict_record.get_verdict_record_store", blocked)
    # **And the same names again, on the ENDPOINT modules that bound them.**
    # Patching `app.core.x.get_y` does not reach a module that did
    # `from app.core.x import get_y` at import time -- it holds its own
    # reference, and the guard above sails straight past it. Every route module
    # below binds these at module scope, so without these lines a route test
    # reaches the live getters, and both the challenge and the release paths
    # swallow their failures by design: rows filed into whatever RECORD_DB_NAME
    # points at, silently, with the test still green.
    #
    # `get_intake_challenge_store` and `get_ingest_queue_store` are the two that
    # bit: `POST /intake/{id}/challenge` and its DELETE both reach
    # `_release_challenged`, which calls them through the module's own bindings.
    for name in (
        "app.api.v1.endpoints.intake.get_pipeline_store",
        "app.api.v1.endpoints.intake.get_review_store",
        "app.api.v1.endpoints.intake.get_intake_challenge_store",
        "app.api.v1.endpoints.intake.get_ingest_queue_store",
        "app.api.v1.endpoints.intake.get_url_record_store",
        "app.api.v1.endpoints.review.get_review_store",
        "app.api.v1.endpoints.review.get_pipeline_store",
        "app.api.v1.endpoints.pipeline.get_pipeline_store",
        "app.api.v1.endpoints.pipeline.get_tamper_record_store",
        "app.api.v1.endpoints.review.get_tamper_record_store",
        "app.core.ingest_worker.get_tamper_record_store",
        "app.core.ingest_worker.get_review_store",
        "app.api.v1.endpoints.verdict_rules.get_verdict_rule_store",
        "app.api.v1.endpoints.verdict_rules.get_verdict_record_store",
    ):
        try:
            monkeypatch.setattr(name, blocked)
        except AttributeError:
            # A module that does not bind this name is not a failure -- the list
            # is deliberately wider than any one module, so a name moving between
            # them cannot quietly stop being blocked.
            pass


class _NoDecorations:
    """An intake-page decoration store that knows nothing, quietly.

    `GET /intake` hangs four lookups off each row -- the objection, the queue
    state, the pipeline state, the review -- and each resolves its own store
    inside the route. `no_live_clients` blocks all four on purpose, and the block
    raises AssertionError, which the route's own `except RecordDatabaseError` does
    not catch: the assertion escapes and fails the request. That is the guard
    being loud, which is what it is for.

    A test whose subject is the decoration installs a real store on the test
    database. A test whose subject is the CHECK installs this instead, and gets
    the page it was asking about with every decoration absent -- which is exactly
    what the route renders for a row nobody has objected to or queued, so nothing
    is being faked into a state the application cannot produce.
    """

    def for_ids(self, ids):
        return {}

    def have(self, ids):
        return set()

    def get(self, key):
        return None

    def relink(self, url, image_id):
        return False


@pytest.fixture
def quiet_intake_decorations(monkeypatch):
    """The four decoration lookups on `GET /intake`, answering nothing.

    Use where the objection, the queue and the pipeline are not the subject. Where
    one of them IS, install a real store bound to `record_tables` instead -- see
    `tests/test_intake_challenge.py::wired`.
    """
    import app.api.v1.endpoints.intake as module

    for name in ("get_intake_challenge_store", "get_ingest_queue_store",
                 "get_pipeline_store", "get_review_store"):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, lambda: _NoDecorations())
    return module


@pytest.fixture(autouse=True)
def ingest_in_line(monkeypatch):
    """`/main/ingest` ingests IN THE REQUEST for the suite, as it always did.

    `INGEST_DEFER` ships on, so the route now answers `status="queued"` and leaves
    the embed and the probe to the drainer. That is the right default for a field
    executive holding a phone, and it is wrong for almost every test in this file's
    neighbourhood: they ingest a photograph and then assert on what the corpus
    holds -- a match, a scene row, a duplicate found under a second link -- and
    with deferral on there is no vector to find, because nothing has drained yet.
    Twenty-three of them failed that way, all with the same shape: "the fixture
    itself must produce a match".

    Turning it off here rather than in each of them is the honest framing. Those
    tests are about WHAT an ingest produces, not about WHEN; the tests that are
    about the when -- the queue, the worker, the release -- set it themselves and
    are unaffected, because an explicit `monkeypatch.setattr` in a test body wins
    over this.

    It is also a real caller-facing consequence worth stating somewhere: any
    client that ingests and then immediately matches gets nothing back until the
    drainer runs, and the drainer only runs while the auto watcher is on.
    """
    monkeypatch.setattr(get_settings(), "ingest_defer", False)


@pytest.fixture
def fake_gemini():
    return FakeGeminiClient()


@pytest.fixture
def fake_store():
    return InMemoryVectorStore()


@pytest.fixture
def fake_vision():
    return FakeVisionClient()


@pytest.fixture
def scene_records(record_tables):
    """The scene log, on an empty `image_scenes`. Skips when there is no server.

    A real store rather than a fake: the round trip -- ints coming back as ints,
    lists surviving the join and split, a presence flag that was never asked
    coming back as None rather than False -- is exactly the part worth testing.
    """
    return SceneRecordStore(record_tables)


@pytest.fixture
def url_records(record_tables):
    """The URL log, on an empty `image_urls`. Skips when there is no server."""
    return UrlRecordStore(record_tables)


@pytest.fixture
def match_records(record_tables):
    """The match log, on an empty `image_matches`. Skips when there is no server."""
    return MatchRecordStore(record_tables)


@pytest.fixture
def intake_records(record_tables):
    """The intake log, on an empty `image_intake`. Skips when there is no server."""
    return IntakeRecordStore(record_tables)


@pytest.fixture
def service(monkeypatch, fake_gemini, fake_store, fake_vision, record_db):
    """The service, wired to fakes -- and to the record tables when there are any.

    Without a record database the three logs are switched *off* rather than
    faked. That is a configuration the application genuinely supports (blank
    RECORD_DB_HOST), every reader already returns an empty answer for it, and it
    keeps the fraud and match tests running on a machine with no database at
    all. Tests that assert on a log take
    `url_records`/`match_records`/`scene_records` instead, and those skip.

    Resolved from `record_db` rather than from those fixtures so that a skip in
    one of them does not take every test using `service` down with it.
    """
    settings = get_settings()
    if record_db is None:
        monkeypatch.setattr(settings, "url_log_enabled", False)
        monkeypatch.setattr(settings, "match_log_enabled", False)
        monkeypatch.setattr(settings, "scene_log_enabled", False)
        url_store: Any = UrlRecordStore(_UnusableRecordDb())
        match_store: Any = MatchRecordStore(_UnusableRecordDb())
        scene_store: Any = SceneRecordStore(_UnusableRecordDb())
    else:
        record_db.execute(f"DELETE FROM {URL_TABLE}")
        record_db.execute(f"DELETE FROM {MATCH_TABLE}")
        record_db.execute(f"DELETE FROM {SCENE_TABLE}")
        url_store = UrlRecordStore(record_db)
        match_store = MatchRecordStore(record_db)
        scene_store = SceneRecordStore(record_db)

    return EmbeddingService(
        gemini_client=fake_gemini,
        vector_store=fake_store,
        vision_client=fake_vision,
        record_store=scene_store,
        url_store=url_store,
        match_store=match_store,
    )


class _UnusableRecordDb:
    """Stands in for the record database when there is none.

    Every method raises, which is the point: with the logs switched off nothing
    should reach it, and a silent no-op would let a reader that forgot to check
    the flag pass here and fail in production.
    """

    def __getattr__(self, name):
        def refuse(*_args, **_kwargs):
            raise RecordDatabaseError(
                f"The record log is disabled in this test, but {name}() was called on it."
            )

        return refuse


@pytest.fixture
def client(service):
    """TestClient wired to the fakes."""
    app = create_app()
    app.dependency_overrides[get_embedding_service] = lambda: service
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def gemini_error():
    return GeminiAPIError("Gemini API returned 503 for model 'fake'", status_code=503)


def ingest(client, image_bytes, image_id=None, metadata=None):
    """Helper: push an image through API 1 and return the parsed result."""
    import json

    data = {}
    if image_id is not None:
        data["image_id"] = image_id
    if metadata is not None:
        data["metadata"] = json.dumps(metadata)
    response = client.post(
        "/api/v1/images",
        data=data,
        files={"file": ("upload.png", image_bytes, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()["results"][0]
