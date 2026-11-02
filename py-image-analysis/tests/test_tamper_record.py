"""The tamper check's log: what one row holds and how it is read back."""
from app.config import get_settings
from app.core.tamper_check import CHECK_KEYS, TamperFinding
from app.core.tamper_record import (
    TABLE,
    TAMPER_COLUMNS,
    TamperRecordStore,
    check_id,
    normalise,
    to_row,
)


def _settings(**changes):
    values = {
        "tamper_flag_level": "clear",
        "tamper_flag_recaptured": True,
        "tamper_flag_screenshot": True,
        "tamper_flag_stamp_edited": True,
        "tamper_flag_ai_made": True,
        "tamper_flag_ai_shape": True,
        "price_tamper_input_per_m": 0.25,
        "price_tamper_output_per_m": 1.50,
    }
    values.update(changes)
    return get_settings().model_copy(update=values)


def _finding(**levels):
    return TamperFinding(
        levels={**{key: "no" for key in CHECK_KEYS}, **levels},
        evidence="a phone bezel runs down the left edge",
        model="gemini-3.1-flash-lite", prompt_tokens=1600, output_tokens=60,
    )


class _Db:
    """Enough of RecordDatabase to see what the store sends and hand rows back."""

    def __init__(self, rows=None):
        self.rows = rows or []
        self.executed = []
        self.selected = []
        self.ensured = []

    def ensure_table(self, table, sql):
        self.ensured.append(table)

    def execute(self, sql, params=()):
        self.executed.append((sql, list(params)))
        return 1

    def select(self, sql, params=()):
        self.selected.append((sql, list(params)))
        return self.rows

    def select_one(self, sql, params=()):
        self.selected.append((sql, list(params)))
        return self.rows[0] if self.rows else None

    def scalar(self, sql, params=(), default=None):
        self.selected.append((sql, list(params)))
        return default


# --- one row -----------------------------------------------------------------


def test_a_row_carries_the_answer_the_flags_and_the_bill():
    row = to_row("img_1", _finding(recaptured="clear", ai_made="possible"), _settings(),
                 source_url="https://example.test/a.jpg", checked_at="2026-10-13 12:00:00")
    assert set(row) == set(TAMPER_COLUMNS)
    assert row["image_id"] == "img_1"
    assert (row["recaptured"], row["ai_made"], row["screenshot"]) == ("clear", "possible", "no")
    # Only what reached the bar at the time, so the row says what was acted on.
    assert row["flags"] == "recaptured"
    assert row["answered"] == 1
    assert row["model"] == "gemini-3.1-flash-lite"
    assert abs(row["cost_usd"] - (1600 * 0.25 + 60 * 1.50) / 1e6) < 1e-12
    assert row["check_id"] == check_id("img_1", "2026-10-13 12:00:00", row["prompt_version"])


def test_an_unanswered_check_is_a_row_too_and_flags_nothing():
    row = to_row("img_2", TamperFinding(error="Gemini API returned 503", model="m"), _settings())
    assert row["answered"] == 0
    assert row["flags"] == ""
    assert row["error"] == "Gemini API returned 503"
    assert row["checked_at"]


def test_normalise_gives_levels_and_flags_back_as_structures():
    row = to_row("img_1", _finding(screenshot="clear", stamp_edited="clear"), _settings(),
                 checked_at="2026-10-13 12:00:00")
    back = normalise(row)
    assert back["levels"]["screenshot"] == "clear"
    assert back["flags"] == ["screenshot", "stamp_edited"]
    assert back["answered"] is True
    assert back["flagged"] is True
    assert back["labels"] == ["Screenshot", "Edited stamp"]


# --- the store ---------------------------------------------------------------


def test_save_writes_one_row_and_hands_it_back():
    db = _Db()
    saved = TamperRecordStore(db).save("img_1", _finding(recaptured="clear"), _settings())
    assert db.ensured == [TABLE]
    assert len(db.executed) == 1
    sql, params = db.executed[0]
    assert sql.startswith(f"INSERT INTO {TABLE}")
    assert len(params) == len(TAMPER_COLUMNS)
    assert saved["flags"] == ["recaptured"]


def test_latest_reads_the_newest_row_for_one_photograph():
    stored = to_row("img_1", _finding(ai_made="clear"), _settings(), checked_at="2026-10-13 12:00:00")
    db = _Db([stored])
    found = TamperRecordStore(db).latest("img_1")
    sql, params = db.selected[0]
    assert "ORDER BY checked_at DESC" in sql and params == ["img_1"]
    assert found["flags"] == ["ai_made"]
    assert TamperRecordStore(_Db()).latest("img_1") is None
    assert TamperRecordStore(_Db()).latest("") is None


def test_for_ids_is_one_query_and_keeps_the_newest_per_photograph():
    old = to_row("img_1", _finding(), _settings(), checked_at="2026-10-12 09:00:00")
    new = to_row("img_1", _finding(recaptured="clear"), _settings(), checked_at="2026-10-13 09:00:00")
    other = to_row("img_2", _finding(), _settings(), checked_at="2026-10-13 10:00:00")
    db = _Db([new, other, old])
    found = TamperRecordStore(db).for_ids(["img_1", "img_2", "img_1", ""])
    assert len(db.selected) == 1
    assert found["img_1"]["flags"] == ["recaptured"]
    assert set(found) == {"img_1", "img_2"}
    assert TamperRecordStore(_Db()).for_ids([]) == {}


def test_round_trip_on_the_database(record_tables):
    store = TamperRecordStore(record_tables)
    store.clear()
    store.save("img_rt", _finding(recaptured="clear"), _settings(), source_url="https://example.test/a.jpg")
    found = store.latest("img_rt")
    assert found["levels"]["recaptured"] == "clear"
    assert found["flags"] == ["recaptured"]
    assert store.for_ids(["img_rt"])["img_rt"]["image_id"] == "img_rt"
    assert store.counts()["flagged"] == 1
    record_tables.execute(f"DELETE FROM {TABLE}")
