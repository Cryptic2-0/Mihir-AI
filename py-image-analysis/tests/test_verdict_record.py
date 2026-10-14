"""The verdict log: one row a verdict, with the facts it was reached on and the rules that fired."""
import json
from types import SimpleNamespace

from app.core.candidates import Candidate
from app.core.judgement import Brief
from app.core.verdict_record import (
    TABLE,
    VERDICT_COLUMNS,
    VerdictRecordStore,
    normalise,
    to_row,
)

FIRED = [
    {"id": "nothing_to_compare", "name": "Nothing to compare against", "family": "note",
     "outcome": "note", "kind": "none", "reason": "No earlier photo.", "settles": False},
    {"id": "ai_picture_shape", "name": "AI tool's picture shape", "family": "tampering",
     "outcome": "suspected", "kind": "staged_or_unrelated", "reason": "AI shape.", "settles": False},
]


def _brief():
    upload = Candidate(index=0, source_url="s3://upload.jpg", image_id="img_upload",
                       dealer_id="D1", post_user="U1", visit_date="2026-09-08")
    return Brief(upload=upload)


def _judgement(**known):
    held = dict(fraud="suspected", rules=list(FIRED), facts={"ai_shape": True, "photos_compared": 0},
                rule_version=3, by_identity=False, model="rules", cost_usd=0.0, answered=True)
    held.update(known)
    return SimpleNamespace(**held)


class _Db:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.executed = []
        self.selected = []

    def ensure_table(self, table, sql):
        assert table == TABLE

    def execute(self, sql, params=()):
        self.executed.append((sql, list(params)))
        return 1

    def select(self, sql, params=()):
        self.selected.append((sql, list(params)))
        return self.rows

    def select_one(self, sql, params=()):
        self.selected.append((sql, list(params)))
        return self.rows[0] if self.rows else None


def test_a_row_carries_the_verdict_its_facts_and_the_rules_that_fired():
    row = to_row(_judgement(), _brief(), judged_at="2026-10-13 12:00:00")
    assert set(row) == set(VERDICT_COLUMNS)
    assert (row["image_id"], row["dealer_id"], row["visit_date"]) == ("img_upload", "D1", "2026-09-08")
    assert row["verdict"] == "suspected" and row["rule_version"] == 3
    # The first rule that flags, not the first that fired: a note leads nothing.
    assert row["top_rule"] == "ai_picture_shape"
    assert json.loads(row["rules"])[1]["id"] == "ai_picture_shape"
    assert json.loads(row["facts"]) == {"ai_shape": True, "photos_compared": 0}
    assert row["decided_by"] == "rules"


def test_who_decided_is_told_apart():
    assert to_row(_judgement(by_identity=True, model="identity"), _brief())["decided_by"] == "identity"
    assert to_row(_judgement(model="gemini-2.5-flash"), _brief())["decided_by"] == "judge"
    assert to_row(_judgement(model="rules"), _brief())["decided_by"] == "rules"


def test_a_verdict_nothing_fired_on_has_no_top_rule_and_reads_clear():
    row = to_row(_judgement(fraud="no_evidence", rules=[FIRED[0]]), _brief())
    assert row["top_rule"] == "" and row["verdict"] == "no_evidence"
    unasked = to_row(_judgement(fraud=None, rules=[], answered=False), _brief())
    assert unasked["verdict"] == "" and unasked["rule_version"] == 3


def test_normalise_gives_the_rules_and_facts_back_as_structures():
    back = normalise(to_row(_judgement(), _brief(), judged_at="2026-10-13 12:00:00"))
    assert back["rules"][1]["family"] == "tampering"
    assert back["facts"]["ai_shape"] is True
    assert back["flagged"] is True and back["judged_at"] == "2026-10-13 12:00:00"
    assert normalise({"rules": "not json", "facts": None})["rules"] == []


def test_save_writes_one_row():
    db = _Db()
    VerdictRecordStore(db).save(to_row(_judgement(), _brief()))
    sql, params = db.executed[0]
    assert sql.startswith(f"INSERT INTO {TABLE}") and len(params) == len(VERDICT_COLUMNS)


def test_latest_and_for_ids_keep_the_newest_verdict_on_a_photograph():
    old = to_row(_judgement(fraud="no_evidence", rules=[]), _brief(), judged_at="2026-10-12 09:00:00")
    new = to_row(_judgement(), _brief(), judged_at="2026-10-13 09:00:00")
    db = _Db([new, old])
    store = VerdictRecordStore(db)
    assert store.latest("img_upload")["verdict"] == "suspected"
    assert "ORDER BY judged_at DESC" in db.selected[0][0]
    found = store.for_ids(["img_upload", "img_upload", ""])
    assert list(found) == ["img_upload"] and found["img_upload"]["verdict"] == "suspected"
    assert VerdictRecordStore(_Db()).for_ids([]) == {}


def test_recent_is_newest_first_and_bounded():
    db = _Db([to_row(_judgement(), _brief())])
    assert len(VerdictRecordStore(db).recent(limit=5)) == 1
    sql, params = db.selected[0]
    assert "ORDER BY judged_at DESC" in sql and params == [5]


def test_round_trip_on_the_database(record_tables):
    store = VerdictRecordStore(record_tables)
    record_tables.execute(f"DELETE FROM {TABLE}")
    store.save(to_row(_judgement(), _brief()))
    assert store.latest("img_upload")["top_rule"] == "ai_picture_shape"
    assert store.counts()["suspected"] == 1
    record_tables.execute(f"DELETE FROM {TABLE}")


def test_a_verdict_nobody_gave_is_decided_by_nobody():
    row = to_row(_judgement(fraud=None, rules=[], answered=False, model=""), _brief())
    assert row["decided_by"] == "none"
