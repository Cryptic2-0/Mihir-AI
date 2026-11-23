"""Numbered migrations: the runner, the baseline, and start-up.

The baseline is held to two things the code before it did:

* on an empty schema it builds what the old `ensure_table` paths built --
  `tests/fixtures/schema_before_migrations.json`, written by
  `scripts/schema_snapshot.py --capture` from that code before it was deleted;
* on a schema the old code had already built it changes nothing, writes one
  version row, and the next run applies nothing.

Every schema here is a scratch `_test` schema of its own, dropped afterwards, so
nothing in the suite's schema is touched.
"""
import importlib.util
import json
import logging
import re
import threading
from pathlib import Path

import psycopg
import psycopg.sql
import pytest

from app.core import migrations
from app.core.migrations import RECORD_MIGRATIONS, MigrationError
from app.core.record_db import RecordDatabase

ROOT = Path(__file__).resolve().parents[1]
BASELINE = RECORD_MIGRATIONS / "0001_baseline.sql"


def _load_snapshot():
    spec = importlib.util.spec_from_file_location("schema_snapshot", ROOT / "scripts" / "schema_snapshot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


snapshot = _load_snapshot()


# --- scratch schemas ------------------------------------------------------------


def _bare(settings, statement):
    """One statement on a connection with no schema: CREATE/DROP SCHEMA."""
    extra = {"sslmode": settings.record_db_sslmode.strip()} if (settings.record_db_sslmode or "").strip() else {}
    with psycopg.connect(host=settings.record_db_host, port=int(settings.record_db_port),
                         user=settings.record_db_user, password=settings.record_db_password,
                         dbname=settings.record_db_name, autocommit=True,
                         connect_timeout=int(settings.record_db_connect_timeout), **extra) as bare:
        bare.execute(statement)


@pytest.fixture
def scratch(record_db):
    """`scratch(tag)` -> a RecordDatabase on a new, empty `_test` schema of its own."""
    if record_db is None:
        pytest.skip("No record database server configured.")
    suite = record_db.settings.record_db_schema or "uzi_test"
    base = suite[: -len("_test")] if suite.endswith("_test") else suite
    made = []

    def make(tag):
        schema = f"{base}_m{tag}_test"
        assert schema.endswith("_test") and schema != suite
        name = psycopg.sql.Identifier(schema)
        _bare(record_db.settings, psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(name))
        _bare(record_db.settings, psycopg.sql.SQL("CREATE SCHEMA {}").format(name))
        settings = record_db.settings.model_copy(update={"record_db_schema": schema, "record_db_pool_size": 3})
        database = RecordDatabase(settings)
        made.append((schema, database))
        return database

    yield make
    for schema, database in made:
        database.close()
        _bare(record_db.settings, psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
            psycopg.sql.Identifier(schema)))


def _described(db):
    with db.connection() as connection:
        return snapshot.describe(connection, db.settings.record_db_schema)


def _versions(db):
    return [row["version"] for row in db.select("SELECT version FROM schema_migrations ORDER BY version")]


def _expected(db):
    """The fixture, less the pgvector column and index where the server has no extension."""
    expected = json.loads(snapshot.SNAPSHOT_JSON.read_text(encoding="utf-8"))
    with db.connection() as connection:
        if not snapshot.has_pgvector(connection):
            vectors = expected["tables"]["image_vectors"]
            vectors["columns"].pop("embedding_v")
            vectors["indexes"].pop("image_vectors_idx_embedding_v")
    return expected


def _baseline_only(tmp_path):
    folder = tmp_path / "record"
    folder.mkdir()
    (folder / BASELINE.name).write_bytes(BASELINE.read_bytes())
    return folder


# --- the baseline ---------------------------------------------------------------


def test_baseline_matches_the_schema_the_code_built(scratch, tmp_path):
    # The baseline alone: later steps add tables the code before migrations never built.
    db = scratch("fresh")
    assert migrations.apply(db, _baseline_only(tmp_path)) == ["0001"]
    assert snapshot.diff(_expected(db), _described(db)) == []


def test_every_step_applies_to_a_fresh_schema_and_adds_the_lookalike_tables(scratch):
    db = scratch("all")
    applied = migrations.apply(db, RECORD_MIGRATIONS)
    assert applied[:2] == ["0001", "0002"]
    tables = {row["table_name"] for row in db.select(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
    assert {"image_lookalikes", "image_lookalike_runs"} <= tables
    assert migrations.apply(db, RECORD_MIGRATIONS) == []


def test_baseline_on_an_existing_schema_changes_nothing(scratch, tmp_path):
    db = scratch("old")
    snapshot.build_old_way(db)
    before = _described(db)
    assert snapshot.diff(_expected(db), before) == []   # the replay is today's shape

    folder = _baseline_only(tmp_path)
    assert migrations.apply(db, folder) == ["0001"]
    assert snapshot.diff(before, _described(db)) == []
    assert _versions(db) == ["0001"]
    assert migrations.apply(db, folder) == []
    assert _versions(db) == ["0001"]


def test_baseline_on_an_existing_schema_waits_on_no_writer(scratch, tmp_path):
    """Every table of the old shape held by a writer (ROW EXCLUSIVE). The baseline must
    not need a lock that conflicts with one: an ALTER (ACCESS EXCLUSIVE) or a CREATE
    INDEX (SHARE) on a table that has it would queue behind the writer, and every
    later reader and writer behind the migration."""
    db = scratch("locks")
    snapshot.build_old_way(db)
    tables = sorted(_described(db)["tables"])
    other = RecordDatabase(db.settings)
    outcome = {}

    def run():
        try:
            outcome["applied"] = migrations.apply(other, _baseline_only(tmp_path))
        except Exception as exc:  # noqa: BLE001 -- reported below
            outcome["error"] = exc

    worker = threading.Thread(target=run)
    try:
        with db.connection() as writer:
            with writer.transaction():
                writer.execute(f"LOCK TABLE {', '.join(tables)} IN ROW EXCLUSIVE MODE")
                worker.start()
                worker.join(30)
                stuck = worker.is_alive()
        worker.join(120)   # the writer has let go; a stuck run can finish now
    finally:
        other.close()
    assert not stuck, "the baseline waited on a writer"
    assert outcome == {"applied": ["0001"]}


def _old_shape(table, drop_columns):
    """`table` as 0001 creates it, less `drop_columns`, keyed by the photograph alone."""
    found = re.search(rf"CREATE TABLE IF NOT EXISTS {table} \(.*?\n\);", BASELINE.read_text(encoding="utf-8"), re.S)
    lines = [line for line in found.group(0).splitlines()
             if not line.strip().startswith(tuple(f"{name} " for name in drop_columns))]
    return "\n".join(lines).replace("PRIMARY KEY (image_id, subject)", "PRIMARY KEY (image_id)")


def test_baseline_rekeys_a_review_keyed_by_the_photograph_alone(scratch):
    from app.core.review_record import ReviewStore

    db = scratch("reviews")
    db.execute(_old_shape("image_reviews", ("subject", "source_url", "dealer_id", "dh_id", "visit_date")))
    db.execute("INSERT INTO image_reviews (image_id, reason, decision, reviewer, note) "
               "VALUES ('photo', 'fraud', 1, 'legacy-reviewer', 'old decision')")

    assert migrations.apply(db, RECORD_MIGRATIONS)[0] == "0001"

    assert _described(db)["tables"]["image_reviews"]["primary_key"] == "PRIMARY KEY (image_id, subject)"
    reviews = ReviewStore(db)
    assert reviews.get("photo")["reviewer"] == "legacy-reviewer"
    reviews.open({"image_id": "photo", "subject": "dh:11", "reason": "fraud"})
    assert reviews.get("photo", "dh:11")["decision"] is None
    assert reviews.count() == 2
    assert migrations.apply(db, RECORD_MIGRATIONS) == []


def test_baseline_rekeys_a_floor_reading_keyed_by_the_photograph_alone(scratch):
    from app.core.floor_stage_record import FloorReadingStore

    db = scratch("floors")
    db.execute(_old_shape("floor_readings", ("subject",)))
    db.execute("INSERT INTO floor_readings (image_id, headline_stage, dealer_id) "
               "VALUES ('photo', 'structural_frame', 'legacy-dealer')")

    migrations.apply(db, RECORD_MIGRATIONS)

    assert _described(db)["tables"]["floor_readings"]["primary_key"] == "PRIMARY KEY (image_id, subject)"
    readings = FloorReadingStore(db)
    assert readings.get("photo")["headline_stage"] == "structural_frame"
    readings.put({"image_id": "photo", "subject": "dh:11", "dealer_id": "new-dealer"})
    assert readings.count() == 2
    assert readings.get("photo")["dealer_id"] == "legacy-dealer"


@pytest.mark.parametrize("table, columns", [
    ("pipeline_jobs", ("outcome",)),
    ("image_intake_challenges", ("released", "released_at")),
    ("pipeline_feed", ("lookback_floor",)),
    ("image_scenes", ("cost_usd", "answer_temperature")),
])
def test_baseline_adds_the_columns_an_older_table_lacks(scratch, table, columns):
    """What `_ensure_columns` did on first use: a table from before a column gains
    it, before any index that names it is made."""
    db = scratch("cols")
    db.execute(_old_shape(table, columns))

    migrations.apply(db, RECORD_MIGRATIONS)

    described = _described(db)["tables"][table]
    expected = _expected(db)["tables"][table]
    assert {name: described["columns"].get(name) for name in columns} == \
        {name: expected["columns"][name] for name in columns}
    assert described["indexes"] == expected["indexes"]


def test_baseline_gives_an_older_match_table_its_url_key(scratch):
    """`query_url_sha256` came with a backfill: the rows already there get their key."""
    db = scratch("matches")
    db.execute(_old_shape("image_matches", ("query_url_sha256",)))
    db.execute("INSERT INTO image_matches (match_row_id, query_url, checked_at) "
               "VALUES ('row-1', 'https://x/a.jpg', now())")

    migrations.apply(db, RECORD_MIGRATIONS)

    assert db.scalar("SELECT query_url_sha256 FROM image_matches") == \
        __import__("hashlib").sha256(b"https://x/a.jpg").hexdigest()


def test_baseline_drops_and_retypes_nothing():
    """The only DROP is the conditional key move; nothing is retyped or renamed."""
    text = BASELINE.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    assert not re.search(r"\bDROP\s+(TABLE|INDEX|COLUMN|SCHEMA|EXTENSION)\b", code, re.I)
    assert not re.search(r"\b(ALTER\s+COLUMN|RENAME|CREATE\s+EXTENSION|TRUNCATE|DELETE\s+FROM)\b", code, re.I)
    assert len(re.findall(r"DROP CONSTRAINT", code)) == 2
    assert all(f"IF FOUND AND key.width = 1 THEN\n    EXECUTE format('ALTER TABLE {table} DROP CONSTRAINT"
               in code for table in ("image_reviews", "floor_readings"))


# --- 0003: one copy of each vector, in pgvector ----------------------------------


PGVECTOR_ONLY = RECORD_MIGRATIONS / "0003_pgvector_only.py"


def _before_pgvector_only(tmp_path):
    folder = tmp_path / "record"
    folder.mkdir()
    for step in sorted(RECORD_MIGRATIONS.iterdir()):
        if step.name[:4].isdigit() and step.name[:4] < "0003":
            (folder / step.name).write_bytes(step.read_bytes())
    return folder


def test_pgvector_only_fills_the_column_from_the_bytes_and_frees_them(scratch, tmp_path):
    """A row written as bytes alone, by code from before pgvector, keeps its vector."""
    import struct

    db = scratch("vec")
    migrations.apply(db, _before_pgvector_only(tmp_path))
    with db.connection() as connection:
        if not snapshot.has_pgvector(connection):
            pytest.skip("this server has no pgvector")
    values = [0.0] * 1536
    values[0], values[7] = 0.6, -0.8
    db.execute("INSERT INTO image_vectors (namespace, doc_id, dimension, embedding) "
               "VALUES ('', 'old', 1536, %s)", (struct.pack("<1536f", *values),))
    db.execute("INSERT INTO image_vectors (namespace, doc_id, dimension, embedding) "
               "VALUES ('', 'short', 1536, %s)", (b"\x00\x00\x80?",))

    through_0006 = _before(tmp_path, "0007")
    assert "0003" in migrations.apply(db, through_0006)

    filled = db.select_one("SELECT (embedding_v::real[])[1] AS first, (embedding_v::real[])[8] AS eighth, "
                           "embedding IS NOT NULL AS kept FROM image_vectors WHERE doc_id = 'old'")
    assert filled["first"] == pytest.approx(0.6) and filled["eighth"] == pytest.approx(-0.8)
    assert filled["kept"], "the bytes are left where they are; dropping them is a later step"
    assert db.scalar("SELECT embedding_v IS NULL FROM image_vectors WHERE doc_id = 'short'") is True
    # And a row can now be written with no bytes at all.
    db.execute("INSERT INTO image_vectors (namespace, doc_id, dimension) VALUES ('', 'new', 1536)")
    assert migrations.apply(db, through_0006) == []


# --- 0005: Decoy upload removed ----------------------------------------------


def _before(tmp_path, version):
    """The steps numbered below `version`, alone."""
    folder = tmp_path / f"before_{version}"
    folder.mkdir()
    for step in sorted(RECORD_MIGRATIONS.iterdir()):
        if step.name[:4].isdigit() and step.name[:4] < version:
            (folder / step.name).write_bytes(step.read_bytes())
    return folder


def test_remove_decoys_drops_their_tables_and_every_row_their_photographs_left(scratch, tmp_path):
    db = scratch("decoy")
    migrations.apply(db, _before(tmp_path, "0005"))
    links = {"file": "decoy://900000012", "crm": "http://svc/api/v1/decoy/crm/3/photo",
             "real": "https://s3.invalid/visit/real.jpg"}
    ids = {"file": "img-decoy-file", "crm": "img-decoy-crm", "real": "img-real"}
    for kind, link in links.items():
        db.execute("INSERT INTO image_urls (url_sha256, source_url, image_id) VALUES (%s, %s, %s)",
                   (kind.ljust(64, "0"), link, ids[kind]))
    # A real photograph paired with a decoy candidate, a decoy paired with a real
    # one, and a real pair that must survive.
    pairs = [("p1", ids["real"], links["real"], ids["file"], links["file"]),
             ("p2", ids["crm"], links["crm"], ids["real"], links["real"]),
             ("p3", ids["real"], links["real"], "img-other", "https://s3.invalid/other.jpg")]
    for cid, left_id, left, right_id, right in pairs:
        db.execute("INSERT INTO image_comparisons (comparison_id, left_image_id, left_url, right_image_id, right_url) "
                   "VALUES (%s, %s, %s, %s, %s)", (cid.ljust(64, "0"), left_id, left, right_id, right))
    db.execute("INSERT INTO pipeline_feed (source, position) VALUES ('decoy', 12), ('crm', 99)")

    assert "0005" in migrations.apply(db, RECORD_MIGRATIONS)

    tables = {row["table_name"] for row in db.select(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
    assert not {"decoy_uploads", "decoy_crm_uploads", "decoy_ihbs", "decoy_employees"} & tables
    assert [r["image_id"] for r in db.select("SELECT image_id FROM image_urls")] == [ids["real"]]
    assert [r["comparison_id"].strip("0") for r in db.select(
        "SELECT comparison_id FROM image_comparisons")] == ["p3"]
    assert [r["source"] for r in db.select("SELECT source FROM pipeline_feed")] == ["crm"]
    assert migrations.apply(db, RECORD_MIGRATIONS) == []


# --- 0006: the print thumbnail leaves the record --------------------------------


def test_drop_print_thumb_keeps_every_hash(scratch, tmp_path):
    db = scratch("thumb")
    migrations.apply(db, _before(tmp_path, "0006"))
    db.execute("INSERT INTO image_prints (image_id, source_url, phash, width, height, thumb, crop_hashes) "
               "VALUES ('img-a', 's3://a.jpg', 42, 640, 480, '\\x00ff'::bytea, ARRAY[1,2]::bigint[])")

    assert "0006" in migrations.apply(db, RECORD_MIGRATIONS)

    cols = {r["column_name"] for r in db.select(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name = 'image_prints'")}
    assert "thumb" not in cols
    assert {"phash", "crop_hashes", "width", "height", "source_url"} <= cols
    row = db.select("SELECT phash, crop_hashes FROM image_prints WHERE image_id = 'img-a'")[0]
    assert row["phash"] == 42 and list(row["crop_hashes"]) == [1, 2]
    assert migrations.apply(db, RECORD_MIGRATIONS) == []


# --- 0007: four tables nothing writes ----------------------------------------------


UNUSED_TABLES = {"decoy_sites", "image_ingest_queue", "auto_watcher_runs", "project_floors"}


def test_drop_unused_tables_removes_the_four_and_nothing_else(scratch, tmp_path):
    db = scratch("unused")
    migrations.apply(db, _before(tmp_path, "0007"))
    # decoy_sites is in no migration; stage grew it by hand. Made here so the
    # step is seen dropping it where it exists.
    db.execute("CREATE TABLE IF NOT EXISTS decoy_sites (id INTEGER PRIMARY KEY)")

    def tables():
        return {row["table_name"] for row in db.select(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}

    before = tables()
    assert UNUSED_TABLES <= before

    assert "0007" in migrations.apply(db, RECORD_MIGRATIONS)

    assert before - tables() == UNUSED_TABLES
    assert migrations.apply(db, RECORD_MIGRATIONS) == []


def test_pgvector_only_refuses_a_database_without_the_extension():
    """There is no second form to keep a vector in, so start-up says what to run."""
    spec = importlib.util.spec_from_file_location("pgvector_only", PGVECTOR_ONLY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class NoExtension:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append(sql)

        def fetchone(self):
            return None

    cursor = NoExtension()
    with pytest.raises(RuntimeError, match="CREATE EXTENSION vector"):
        module.up(cursor)
    assert len(cursor.statements) == 1 and "pg_extension" in cursor.statements[0]


# --- the runner -----------------------------------------------------------------


def _write(folder, name, text):
    (folder / name).write_text(text, encoding="utf-8")


def test_pending_steps_apply_in_order(scratch, tmp_path):
    db = scratch("order")
    _write(tmp_path, "0001_first.sql", "CREATE TABLE t (n INTEGER, step TEXT);")
    _write(tmp_path, "0002_second.py",
           "def up(cursor):\n    cursor.execute(\"INSERT INTO t VALUES (2, 'py')\")\n")
    _write(tmp_path, "0003_third.sql", "INSERT INTO t VALUES (3, 'sql');")
    _write(tmp_path, "README.md", "not a step")

    assert migrations.apply(db, tmp_path) == ["0001", "0002", "0003"]
    assert [row["n"] for row in db.select("SELECT n FROM t ORDER BY n")] == [2, 3]
    rows = db.select("SELECT version, name, checksum, applied_at FROM schema_migrations ORDER BY version")
    assert [(row["version"], row["name"]) for row in rows] == [("0001", "first"), ("0002", "second"),
                                                                ("0003", "third")]
    assert all(len(row["checksum"]) == 64 and row["applied_at"] for row in rows)

    _write(tmp_path, "0004_fourth.sql", "INSERT INTO t VALUES (4, 'later');")
    assert migrations.apply(db, tmp_path) == ["0004"]
    assert migrations.apply(db, tmp_path) == []


def test_a_failed_step_rolls_back_and_stops(scratch, tmp_path):
    db = scratch("fail")
    _write(tmp_path, "0001_good.sql", "CREATE TABLE kept (n INTEGER);")
    _write(tmp_path, "0002_bad.sql", "CREATE TABLE half (n INTEGER); SELECT 1 / 0;")
    _write(tmp_path, "0003_after.sql", "CREATE TABLE never (n INTEGER);")

    with pytest.raises(MigrationError, match="0002"):
        migrations.apply(db, tmp_path)

    assert _versions(db) == ["0001"]
    names = {row["table_name"] for row in db.select(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
    assert "kept" in names and "half" not in names and "never" not in names

    _write(tmp_path, "0002_bad.sql", "CREATE TABLE half (n INTEGER);")   # fixed before it ever applied
    assert migrations.apply(db, tmp_path) == ["0002", "0003"]


def test_checksum_mismatch_refuses(scratch, tmp_path):
    db = scratch("sum")
    _write(tmp_path, "0001_first.sql", "CREATE TABLE t (n INTEGER);")
    migrations.apply(db, tmp_path)
    _write(tmp_path, "0001_first.sql", "CREATE TABLE t (n INTEGER, m INTEGER);")
    _write(tmp_path, "0002_second.sql", "CREATE TABLE u (n INTEGER);")

    with pytest.raises(MigrationError, match="0001.*changed"):
        migrations.apply(db, tmp_path)
    assert _versions(db) == ["0001"]


def test_line_endings_are_not_a_change(scratch, tmp_path):
    """A Windows checkout writes CRLF, the image LF: one step, one checksum."""
    db = scratch("crlf")
    (tmp_path / "0001_first.sql").write_bytes(b"CREATE TABLE t (n INTEGER);\nSELECT 1;\n")
    migrations.apply(db, tmp_path)
    (tmp_path / "0001_first.sql").write_bytes(b"CREATE TABLE t (n INTEGER);\r\nSELECT 1;\r\n")
    assert migrations.apply(db, tmp_path) == []


def test_two_numbered_alike_are_refused(tmp_path):
    _write(tmp_path, "0001_a.sql", "SELECT 1;")
    _write(tmp_path, "0001_b.sql", "SELECT 1;")
    with pytest.raises(MigrationError, match="0001"):
        migrations.steps(tmp_path)


def test_two_processes_apply_once(scratch, tmp_path):
    """Two tasks start together. One applies; the other waits on the lock, then finds
    nothing pending. The step is slow enough that the second asks while the first
    is still inside it."""
    db = scratch("race")
    _write(tmp_path, "0001_slow.sql", "SELECT pg_sleep(1); CREATE TABLE once (n INTEGER); "
                                      "INSERT INTO once VALUES (1);")
    first, second = RecordDatabase(db.settings), RecordDatabase(db.settings)
    start = threading.Barrier(2)
    results, errors = [], []

    def run(database):
        try:
            start.wait()
            results.append(migrations.apply(database, tmp_path))
        except Exception as exc:  # noqa: BLE001 -- asserted below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(database,)) for database in (first, second)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    finally:
        first.close()
        second.close()
    assert errors == []
    assert sorted(results) == [[], ["0001"]]
    assert db.scalar("SELECT count(*) FROM once") == 1
    assert _versions(db) == ["0001"]


# --- start-up -------------------------------------------------------------------


def test_the_lifespan_applies_migrations_before_the_queues_start(monkeypatch, service):
    from fastapi.testclient import TestClient

    from app.core import background
    from app.main import create_app

    order = []
    monkeypatch.setattr(background, "use_worker_threads", lambda settings: order.append("threads"))
    monkeypatch.setattr(migrations, "apply_at_start", lambda settings: order.append("migrations") or {})
    monkeypatch.setattr(background, "start", lambda settings: order.append("queues"))

    async def stopped():
        order.append("stopped")

    monkeypatch.setattr(background, "stop", stopped)
    with TestClient(create_app()):
        pass
    assert order == ["threads", "migrations", "queues", "stopped"]


def test_a_failed_migration_stops_start_up_with_the_error_logged(monkeypatch, service, caplog):
    from fastapi.testclient import TestClient

    from app.core import background
    from app.main import create_app

    started = []

    def refuse(settings):
        raise MigrationError("Migration 0002 (0002_x.sql) failed and was rolled back: boom")

    monkeypatch.setattr(migrations, "apply_at_start", refuse)
    monkeypatch.setattr(background, "start", lambda settings: started.append(True))
    with caplog.at_level(logging.ERROR, logger="app.main"):
        with pytest.raises(MigrationError):
            with TestClient(create_app()):
                pass
    assert started == []
    assert any("0002" in record.getMessage() or "0002" in str(record.exc_info)
               for record in caplog.records if record.levelno >= logging.ERROR)


def test_start_up_migrates_each_distinct_database_once(monkeypatch):
    """The stage store falls back to the record database: one database, one run. A
    stage database of its own is migrated too."""
    from types import SimpleNamespace

    from app.core import record_db, stage_db

    ran = []
    monkeypatch.setattr(migrations, "apply", lambda db, folder: ran.append(db) or ["0001"])
    monkeypatch.setattr(record_db, "get_record_db", lambda: "record")
    monkeypatch.setattr(stage_db, "get_stage_db", lambda: "stage")
    same = dict(record_db_host="h", record_db_port=5432, record_db_name="uzi", record_db_schema="",
                stage_db_host="h", stage_db_port=5432, stage_db_name="uzi", stage_db_schema="")

    assert migrations.apply_at_start(SimpleNamespace(**same)) == {"record": ["0001"]}
    assert ran == ["record"]

    ran.clear()
    own = SimpleNamespace(**{**same, "stage_db_name": "uzi_stage_detection"})
    assert migrations.apply_at_start(own) == {"record": ["0001"], "stage": ["0001"]}
    assert ran == ["record", "stage"]

    ran.clear()
    assert migrations.apply_at_start(SimpleNamespace(**{**same, "record_db_host": ""})) == {}
    assert ran == []


# --- describing a schema read-only, for the comparison with live ----------------


def test_describe_prints_a_schema_and_cannot_change_it(scratch, capsys, monkeypatch):
    from app import config

    db = scratch("describe")
    migrations.apply(db, RECORD_MIGRATIONS)
    monkeypatch.setattr(config, "get_settings", lambda: db.settings)

    assert snapshot.main(["--describe", "record"]) == 0
    assert snapshot.diff(_described(db), json.loads(capsys.readouterr().out)) == []

    connection, schema = snapshot._connect("record")
    try:
        assert schema == db.settings.record_db_schema
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            connection.execute("CREATE TABLE nothing_here (n INTEGER)")
    finally:
        connection.close()


def test_describe_refuses_a_live_schema_under_the_suite(record_db, monkeypatch):
    """The suite never reads a live schema, even read-only: refused before connecting."""
    if record_db is None:
        pytest.skip("No record database server configured.")
    from app import config

    live = record_db.settings.model_copy(update={"record_db_schema": "", "record_db_name": "uzi_image_analysis"})
    monkeypatch.setattr(config, "get_settings", lambda: live)
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail("connected to a live target"))
    with pytest.raises(SystemExit, match="live target"):
        snapshot.main(["--describe", "record"])


def test_diff_exits_one_on_a_difference(tmp_path, capsys):
    same = tmp_path / "a.json"
    same.write_text(snapshot.SNAPSHOT_JSON.read_text(encoding="utf-8"), encoding="utf-8")
    assert snapshot.main(["--diff", str(snapshot.SNAPSHOT_JSON), str(same)]) == 0
    changed = json.loads(same.read_text(encoding="utf-8"))
    changed["tables"]["image_urls"]["columns"].pop("status")
    other = tmp_path / "b.json"
    other.write_text(json.dumps(changed), encoding="utf-8")
    capsys.readouterr()
    assert snapshot.main(["--diff", str(snapshot.SNAPSHOT_JSON), str(other)]) == 1
    assert "image_urls.columns.status" in capsys.readouterr().out


# --- the image ------------------------------------------------------------------


def test_the_image_ships_the_migrations_where_the_runner_looks():
    """Read from the Dockerfile and .dockerignore; no Docker run. The runner looks
    for migrations/record beside app/, so the image must COPY the folder to
    WORKDIR/migrations and the build context must not ignore it."""
    import fnmatch

    lines = [line.strip() for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()]
    workdirs = [line.split(None, 1)[1] for line in lines if line.startswith("WORKDIR ")]
    copies = [line.split()[1:] for line in lines if line.startswith("COPY ") and "--from" not in line]
    assert ["migrations", "./migrations"] in copies
    assert ["app", "./app"] in copies
    assert workdirs[-1] == "/app"
    assert RECORD_MIGRATIONS == ROOT / "migrations" / "record"   # app/core -> ../../migrations

    ignore = ROOT / ".dockerignore"
    patterns = [line.strip().rstrip("/") for line in ignore.read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.strip().startswith(("#", "!"))] if ignore.exists() else []
    shipped = [path.relative_to(ROOT).as_posix() for path in RECORD_MIGRATIONS.iterdir()
               if migrations._STEP_NAME.match(path.name)]
    assert shipped, "no migration steps found"
    for relative in shipped:
        parts = relative.split("/")
        prefixes = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
        hit = [p for p in patterns for prefix in prefixes
               if fnmatch.fnmatch(prefix, p) or fnmatch.fnmatch(parts[-1], p)]
        assert not hit, f".dockerignore drops {relative} ({hit})"


# --- one place ------------------------------------------------------------------


def test_no_module_makes_its_own_tables():
    """Tables, columns and keys are made by migrations and nowhere else under app/."""
    pattern = re.compile(r"ensure_table\(|_ensure_columns|ensure_subject_key|CREATE TABLE"
                         r"|ALTER TABLE .*(ADD|DROP|ALTER)|CREATE (UNIQUE )?INDEX")
    offenders = sorted(
        str(path.relative_to(ROOT)) for path in (ROOT / "app").rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8")))
    assert offenders == [str(Path("app") / "core" / "migrations.py")]


# --- no statement timeout on a migration ------------------------------------------


def _short_timeout(db, seconds=1):
    """The pool's `statement_timeout`, cut to `seconds` before its first connection."""
    db.settings = db.settings.model_copy(update={"record_db_read_timeout": seconds})
    return db


def test_a_long_step_is_not_cut_by_the_statement_timeout(scratch, tmp_path):
    """A step that outlasts the pool's statement timeout still applies: cancelling it
    would refuse start-up on every restart, and the step could never land."""
    db = _short_timeout(scratch("slow"))
    _write(tmp_path, "0001_slow.sql", "SELECT pg_sleep(2.5); CREATE TABLE slow (n INTEGER);")

    assert migrations.apply(db, tmp_path) == ["0001"]
    assert _versions(db) == ["0001"]
    # The connection goes back to the pool, so its timeout is put back as it was.
    assert db.scalar("SHOW statement_timeout") == "1s"


def test_waiting_for_the_lock_is_not_cut_by_the_statement_timeout(scratch, tmp_path):
    """A second process waits out the first one's migration instead of dying at 120 s."""
    db = _short_timeout(scratch("wait"))
    _write(tmp_path, "0001_first.sql", "CREATE TABLE waited (n INTEGER);")
    held, release = threading.Event(), threading.Event()

    def hold():
        with db.connection() as holder:
            holder.execute(migrations.LOCK_SQL)
            held.set()
            release.wait(10)
            holder.execute(migrations.UNLOCK_SQL)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        threading.Timer(2.5, release.set).start()
        assert migrations.apply(db, tmp_path) == ["0001"]
    finally:
        release.set()
        holder.join(10)


def test_a_failed_unlock_is_loud_and_frees_the_lock(scratch, tmp_path, monkeypatch, caplog):
    """If the lock cannot be released, the connection is closed rather than pooled
    holding it, so the next deploy does not wait out a lock nobody owns."""
    db = scratch("unlock")
    _write(tmp_path, "0001_first.sql", "CREATE TABLE t (n INTEGER);")
    monkeypatch.setattr(migrations, "UNLOCK_SQL", "SELECT 1/0")

    with caplog.at_level(logging.WARNING, logger=migrations.logger.name):
        assert migrations.apply(db, tmp_path) == ["0001"]
    assert any("release the migration lock" in record.getMessage() and record.levelno >= logging.WARNING
               for record in caplog.records)
    settings = db.settings
    with psycopg.connect(host=settings.record_db_host, port=int(settings.record_db_port),
                         user=settings.record_db_user, password=settings.record_db_password,
                         dbname=settings.record_db_name, autocommit=True) as other:
        got = other.execute("SELECT pg_try_advisory_lock(hashtext('uzi-migrations'))").fetchone()[0]
        other.execute("SELECT pg_advisory_unlock(hashtext('uzi-migrations'))")
    assert got is True


def test_the_baseline_takes_both_scope_locks_before_it_alters_anything():
    """An old task's re-key holds these two locks and then alters; this step must take
    them first, in the old code's order, or the two can wait on each other."""
    # Comments describe the statements and name them too; only the SQL counts.
    lines = BASELINE.read_text(encoding="utf-8").splitlines()
    text = " ".join(line for line in lines if not line.lstrip().startswith("--"))
    first_alter = min(i for i in (text.find("ALTER TABLE"), text.find("CREATE TABLE")) if i >= 0)
    for table in ("image_reviews", "floor_readings"):
        taken = text.find(f"pg_advisory_xact_lock(hashtext('submission-scope:{table}'))")
        assert 0 <= taken < first_alter, f"{table}'s scope lock is not taken before the first change"


def _columns(db, table):
    return {row["column_name"] for row in db.select(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name = %s", (table,))}


def _with_pgvector(db):
    with db.connection() as connection:
        if not snapshot.has_pgvector(connection):
            pytest.skip("this server has no pgvector")


def test_drop_unused_tables_drops_the_vector_bytes_and_keeps_every_vector(scratch, tmp_path):
    """`image_vectors.embedding` is the old bytes copy; `embedding_v` holds every vector."""
    db = scratch("bytes")
    migrations.apply(db, _before(tmp_path, "0007"))
    _with_pgvector(db)
    values = [0.0] * 1536
    values[0] = 0.25
    # An untyped literal takes the column's type, wherever the extension's schema is.
    db.execute("INSERT INTO image_vectors (namespace, doc_id, dimension, embedding_v) "
               f"VALUES ('', 'kept', 1536, '{values}')")
    assert "embedding" in _columns(db, "image_vectors")

    assert "0007" in migrations.apply(db, RECORD_MIGRATIONS)

    assert "embedding" not in _columns(db, "image_vectors")
    assert db.scalar("SELECT (embedding_v::real[])[1] FROM image_vectors WHERE doc_id = 'kept'") == pytest.approx(0.25)


def test_drop_unused_tables_refuses_while_a_vector_lives_only_in_the_bytes(scratch, tmp_path):
    """A full-length vector with no `embedding_v` would be lost, so the step stops instead."""
    import struct

    db = scratch("onlybytes")
    migrations.apply(db, _before(tmp_path, "0007"))
    _with_pgvector(db)
    db.execute("INSERT INTO image_vectors (namespace, doc_id, dimension, embedding) "
               "VALUES ('', 'stranded', 1536, %s)", (struct.pack("<1536f", *([0.5] * 1536)),))

    with pytest.raises(MigrationError):
        migrations.apply(db, RECORD_MIGRATIONS)

    assert "embedding" in _columns(db, "image_vectors")
    assert "auto_watcher_runs" in {row["table_name"] for row in db.select(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
