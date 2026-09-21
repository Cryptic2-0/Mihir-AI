"""Saved candidates: kept, overwritable, invalid on purpose, and inert.

The four properties worth pinning, in order of what breaks if they go:

  * a draft NEVER touches a reading -- nothing on the photograph path reads this
    table, and the day somebody wires it in is the day an unfinished wording
    starts judging site photographs;
  * an invalid body is stored and merely reported -- refuse it and people go back
    to keeping candidates in a browser tab, which is the problem this table
    exists to solve;
  * saving again with an id OVERWRITES -- a draft is a workspace, and a trail of
    near-identical rows makes "open the one I saved" a search;
  * two saves racing cannot overwrite each other's row.

Fake cursor rather than the shared Postgres, for the reason `test_stage_prompt`
gives: the race is a timing fight against a real database and an exact statement
order against a fake one.
"""
import pytest

from app.core.record_db import RecordDatabaseError
from app.core.stage_draft import MAX_DRAFTS, StageDraftStore, normalise
from tests.test_stage_prompt import FakeCursor, FakeDb, body_for


class DraftCursor(FakeCursor):
    """`FakeCursor` speaks `version`; drafts are keyed on `draft_id`."""

    def execute(self, sql, params=()):
        upper = sql.lstrip().upper()
        if upper.startswith("SELECT COALESCE(MAX(DRAFT_ID)"):
            live = list(self.rows)
            if self.stale_reads and live:
                self.stale_reads -= 1
                live = live[:-1]
            self._answer = {"next": (max(live) if live else 0) + 1}
            self.rowcount = 1
            self.log.append((" ".join(sql.split()), tuple(params or ())))
            return
        if upper.startswith("INSERT"):
            from app.core.stage_draft import DRAFT_COLUMNS

            row = dict(zip(DRAFT_COLUMNS, params))
            self.rowcount = 0 if row["draft_id"] in self.rows else 1
            if self.rowcount:
                self.rows[row["draft_id"]] = row
            self.log.append((" ".join(sql.split()), tuple(params or ())))
            return
        super().execute(sql, params)


class DraftDb(FakeDb):
    def __init__(self, rows=None, stale_reads=0):
        super().__init__(rows=rows, stale_reads=stale_reads)
        self.cursor = DraftCursor(self.rows, stale_reads)
        self.statements = []

    # `save` uses the plain query methods for the update path and the count.
    def select_one(self, sql, params=()):
        self.statements.append(sql)
        if "WHERE draft_id" in sql:
            row = self.rows.get(int(params[0]))
            return dict(row) if row else None
        return None

    def select(self, sql, params=()):
        self.statements.append(sql)
        # The draft-to-stage relation is its own table, and this fake keeps only
        # the draft rows. Answering the relation with draft rows handed
        # `definitions()` the wrong shape; empty is the honest answer here, and
        # `tests/test_stage_ladder_live.py` covers the relation against a real one.
        if "stage_draft_definitions" in sql:
            return []
        return [dict(row) for row in self.rows.values()]

    def scalar(self, sql, params=(), default=None):
        self.statements.append(sql)
        return len(self.rows)

    def execute(self, sql, params=()):
        self.statements.append(sql)
        if sql.lstrip().upper().startswith("UPDATE"):
            row = self.rows.get(int(params[-1]))
            if row is None:
                return 0
            (row["body"], row["author"], row["summary"], row["notes"],
             row["based_on"], row["model"], row["cost_usd"], row["updated_at"]) = params[:8]
            return 1
        if sql.lstrip().upper().startswith("DELETE"):
            if params:
                return 1 if self.rows.pop(int(params[0]), None) is not None else 0
            count = len(self.rows)
            self.rows.clear()
            return count
        return 0


# --- inert by construction ---------------------------------------------------


def test_no_code_on_the_reading_path_reads_a_draft():
    """The property that matters most, asserted against the source.

    `build_prompt()` asks `stage_prompt.active_body()`, which reads published
    rows only. If a draft ever reaches the prompt, an unfinished wording starts
    judging real photographs -- so the import graph is checked rather than
    trusted to stay this way.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "app"
    readers = []
    for path in root.rglob("*.py"):
        if path.name == "stage_draft.py" or "endpoints" in path.parts:
            continue
        if "stage_draft" in path.read_text(encoding="utf-8"):
            readers.append(path.name)
    assert readers == [], f"the draft store is read outside the endpoints by {readers}"


# --- a draft is allowed to be unfinished -------------------------------------


def test_an_invalid_body_is_saved_and_its_problems_reported():
    from app.core.image_fields import CONSTRUCTION_STAGES

    db = DraftDb()
    short = body_for(stages=[r for r in CONSTRUCTION_STAGES if r != "plinth"])

    saved = StageDraftStore(db=db).save(short, author="a", summary="half done")

    assert saved["draft_id"] == 1
    assert db.rows[1]["body"] == short, "the body must be stored as written"
    assert any("plinth" in problem for problem in saved["problems"])


def test_a_body_over_the_limit_is_refused_and_never_clipped():
    """The failure the 25,000-token generation budget makes reachable.

    `save` used to truncate at `MAX_BODY` and then compute `problems` from the
    truncated text -- so a draft that had silently lost half its definitions
    could come back reading as ready to publish. Refusing keeps the loss visible;
    the text is still on screen either way.
    """
    from app.core.stage_prompt import MAX_BODY

    db = DraftDb()
    huge = body_for(extra=" x" * MAX_BODY)
    assert len(huge) > MAX_BODY

    with pytest.raises(ValueError) as raised:
        StageDraftStore(db=db).save(huge)

    assert str(MAX_BODY) in str(raised.value)
    assert db.rows == {}, "a refused draft must not be stored at all"


def test_an_empty_draft_is_refused():
    """Not a draft. Everything else about a draft may be unfinished; this is not."""
    db = DraftDb()
    with pytest.raises(ValueError):
        StageDraftStore(db=db).save("   ")
    assert db.rows == {}


def test_problems_are_computed_on_read_not_stored():
    """The rung vocabulary can change under a saved draft.

    A verdict stored at save time would then be a lie -- a draft saved as valid
    before a rung was added would still claim to be publishable.
    """
    assert "problems" not in __import__(
        "app.core.stage_draft", fromlist=["DRAFT_COLUMNS"]
    ).DRAFT_COLUMNS
    row = {"draft_id": 1, "body": "nothing defined here"}
    assert normalise(row)["problems"], "problems must be derived from the body on read"


# --- a workspace, not a history ----------------------------------------------


def test_saving_with_an_id_overwrites_that_draft():
    db = DraftDb()
    store = StageDraftStore(db=db)
    first = store.save(body_for(), author="a", summary="first go")

    again = store.save(
        body_for(extra=" Now with the props rule."),
        author="a", summary="second go", draft_id=first["draft_id"],
    )

    assert again["draft_id"] == first["draft_id"]
    assert list(db.rows) == [1], "a refinement must not leave a second row"
    assert "props rule" in db.rows[1]["body"]
    assert db.rows[1]["summary"] == "second go"


def test_an_overwrite_keeps_the_first_save_time():
    """`created_at` belongs to the first save.

    Overwriting it would make a draft look new every time somebody touched it,
    and the list is ordered by `updated_at` precisely so both facts survive.
    """
    db = DraftDb()
    store = StageDraftStore(db=db)
    first = store.save(body_for(), author="a")
    db.rows[1]["created_at"] = "2026-01-01 09:00:00"

    again = store.save(body_for(extra=" changed"), draft_id=first["draft_id"])

    assert again["created_at"] == "2026-01-01 09:00:00"
    assert again["updated_at"] != "2026-01-01 09:00:00"


def test_saving_over_a_draft_somebody_deleted_creates_a_new_one():
    """The lost-work case: two tabs, one deletes, the other saves.

    A bare UPDATE would silently write nothing and report success, so the second
    tab would believe its work was kept. It falls back to creating a row instead.
    """
    db = DraftDb()
    store = StageDraftStore(db=db)

    saved = store.save(body_for(), author="a", draft_id=99)

    assert saved["draft_id"] == 1, "it must land somewhere, not vanish into an UPDATE"
    assert db.rows[1]["body"]


# --- the race ----------------------------------------------------------------


def test_two_saves_racing_for_one_id_both_survive():
    theirs = {
        "draft_id": 1, "body": "their candidate", "author": "a", "summary": "",
        "notes": "", "based_on": None, "model": "", "cost_usd": None,
        "created_at": None, "updated_at": None,
    }
    db = DraftDb(rows={1: theirs}, stale_reads=1)

    saved = StageDraftStore(db=db).save(body_for(), author="b")

    assert saved["draft_id"] == 2
    assert db.rows[1]["body"] == "their candidate", "the other draft was overwritten"


def test_a_save_that_can_never_find_a_free_id_stores_nothing():
    theirs = {
        "draft_id": 1, "body": "theirs", "author": "a", "summary": "", "notes": "",
        "based_on": None, "model": "", "cost_usd": None,
        "created_at": None, "updated_at": None,
    }
    db = DraftDb(rows={1: theirs}, stale_reads=99)

    with pytest.raises(RecordDatabaseError):
        StageDraftStore(db=db).save(body_for(), author="b")

    assert list(db.rows) == [1]


# --- bounds and metadata -----------------------------------------------------


def test_a_full_workspace_refuses_rather_than_growing_without_limit():
    rows = {
        n: {"draft_id": n, "body": "x", "author": "", "summary": "", "notes": "",
            "based_on": None, "model": "", "cost_usd": None,
            "created_at": None, "updated_at": None}
        for n in range(1, MAX_DRAFTS + 1)
    }
    db = DraftDb(rows=rows)

    with pytest.raises(ValueError) as raised:
        StageDraftStore(db=db).save(body_for())

    assert str(MAX_DRAFTS) in str(raised.value)
    assert len(db.rows) == MAX_DRAFTS


def test_a_hand_written_draft_records_no_model_and_no_cost():
    """The whole point of allowing one: improving the wording must not require
    paying for a generation just to get an editable body."""
    db = DraftDb()
    saved = StageDraftStore(db=db).save(body_for(), author="a")
    assert saved["model"] == ""
    assert saved["cost_usd"] is None


def test_a_generated_draft_keeps_what_it_cost():
    db = DraftDb()
    saved = StageDraftStore(db=db).save(
        body_for(), author="a", model="gemini-2.5-flash", cost_usd=0.005301,
    )
    assert saved["model"] == "gemini-2.5-flash"
    assert saved["cost_usd"] == pytest.approx(0.005301)


def test_the_version_it_was_written_against_is_kept():
    """What makes a stale draft visible: one based on v3 published while v5 is
    live would undo two changes, and only this column can say so."""
    db = DraftDb()
    saved = StageDraftStore(db=db).save(body_for(), based_on=3)
    assert saved["based_on"] == 3
    assert StageDraftStore(db=DraftDb()).save(body_for())["based_on"] is None
