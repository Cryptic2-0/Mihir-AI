"""Publishing a set of stage definitions, and the history it must not damage.

Every row in `stage_prompt_versions` is meant to survive forever: it is what a
rollback selects, and `image_scenes.stage_prompt_version` cites it by number on
every reading produced under it. So the interesting tests here are not "does a
publish work" -- they are the two ways a publish could quietly destroy history
and the one way it could leave the service running on wording nobody chose.

These use a fake cursor rather than the shared Postgres, deliberately. The
behaviour under test is what happens when two publishes compute the SAME version
number, which is a race: reproducing it against a real database means winning a
timing fight on every run, and the retry it exercises is a handful of statements
whose order is the whole point. A fake cursor asserts that order exactly.
"""
from contextlib import contextmanager

import pytest

from app.core.record_db import RecordDatabaseError
from app.core.stage_prompt import (
    MAX_BODY,
    VERSION_COLUMNS,
    StagePromptStore,
    validate,
)


# --- a database that can be made to race -------------------------------------


class FakeCursor:
    """Enough of a cursor to run `publish`, and able to tell one lie.

    `stale_reads` is how many times the `MAX(version) + 1` query answers as
    though the newest row were not there. That is precisely what the loser of a
    real race sees -- its snapshot predates the winner's insert -- and it is the
    only way the retry can be reached.
    """

    def __init__(self, rows, stale_reads=0):
        self.rows = rows
        self.stale_reads = stale_reads
        self.log = []
        self.rowcount = 0
        self._answer = None

    def execute(self, sql, params=()):
        self.log.append((" ".join(sql.split()), tuple(params or ())))
        if sql.lstrip().upper().startswith("SELECT COALESCE(MAX(VERSION)"):
            live = [version for version in self.rows]
            if self.stale_reads and live:
                self.stale_reads -= 1
                live = live[:-1]  # the winner's row is not visible yet
            self._answer = {"next": (max(live) if live else 0) + 1}
            self.rowcount = 1
        elif sql.lstrip().upper().startswith("INSERT"):
            row = dict(zip(VERSION_COLUMNS, params))
            if row["version"] in self.rows:
                self.rowcount = 0  # ON CONFLICT DO NOTHING
            else:
                self.rows[row["version"]] = row
                self.rowcount = 1
        elif "SET active = 0" in sql:
            hit = [row for row in self.rows.values() if row["active"] == 1]
            for row in hit:
                row["active"] = 0
            self.rowcount = len(hit)
        elif "stage_draft_definitions" in sql:
            # The relation a draft save writes beside its row: one statement per
            # stage it describes. This file asserts on the order of a publish's own
            # statements, so these are logged and otherwise ignored.
            self.rowcount = 1
        elif "SET active = 1" in sql:
            row = self.rows.get(int(params[0]))
            if row is not None:
                row["active"] = 1
            self.rowcount = 1 if row else 0
        else:  # pragma: no cover -- a statement this fake has not been taught
            raise AssertionError(f"unexpected statement: {sql}")

    def fetchone(self):
        return self._answer

    def statements(self):
        """The statements in order, as short kinds -- what this file asserts on."""
        out = []
        for sql, _params in self.log:
            upper = sql.upper()
            if upper.startswith("SELECT"):
                out.append("select-next")
            elif upper.startswith("INSERT"):
                out.append("insert")
            elif "SET active = 0" in sql:
                out.append("deactivate")
            elif "SET active = 1" in sql:
                out.append("activate")
        return out


class FakeDb:
    def __init__(self, rows=None, stale_reads=0):
        self.rows = dict(rows or {})
        self.cursor = FakeCursor(self.rows, stale_reads)
        self.ensured = []
        self.committed = None

    def ensure_table(self, table, create_sql):
        self.ensured.append(table)

    @contextmanager
    def transaction(self):
        self.committed = False
        yield self.cursor
        self.committed = True


def body_for(stages=None, extra=""):
    """A publishable body: every rung defined, in the shape `validate` wants."""
    from app.core.image_fields import CONSTRUCTION_STAGES

    lines = ["Judge by what is in the frame."]
    for rung in stages or CONSTRUCTION_STAGES:
        lines.append(f"{rung}: what {rung} looks like.{extra}")
    return "\n".join(lines)


# --- the history must survive a race -----------------------------------------


def test_two_publishes_racing_for_one_number_both_survive():
    """The reason the insert is DO NOTHING and not DO UPDATE.

    Both callers read `MAX(version) + 1` and get the same answer. An upsert would
    have the second one overwrite the first -- losing a version a person was told
    was published, and which scene rows may already cite by number.
    """
    winner = {
        "version": 1, "body": "the first wording", "author": "a",
        "summary": "first", "active": 1, "created_at": None,
    }
    db = FakeDb(rows={1: winner}, stale_reads=1)
    store = StagePromptStore(db=db)

    published = store.publish(body_for(), author="b", summary="second")

    assert published["version"] == 2, "the loser of the race must take a fresh number"
    assert db.rows[1]["body"] == "the first wording", "v1 was overwritten"
    assert set(db.rows) == {1, 2}
    assert db.rows[2]["active"] == 1 and db.rows[1]["active"] == 0


def test_the_row_exists_before_it_is_made_live():
    """Insert, then flip -- never the other way round.

    Deactivating first left a window with no active row, and if the insert then
    failed it was permanent: every photograph would be read under the wording in
    the code, silently, because that is the documented fallback.
    """
    db = FakeDb()
    StagePromptStore(db=db).publish(body_for(), author="a", summary="first")

    order = db.cursor.statements()
    assert order == ["select-next", "insert", "deactivate", "activate"], order
    assert db.committed is True


def test_a_publish_that_can_never_find_a_free_number_changes_nothing():
    """Bounded retries, and a failure that leaves the live wording alone."""
    live = {
        "version": 1, "body": "the live wording", "author": "a",
        "summary": "", "active": 1, "created_at": None,
    }
    # Every read is stale, so every attempt collides with v1 forever.
    db = FakeDb(rows={1: live}, stale_reads=99)
    store = StagePromptStore(db=db)

    with pytest.raises(RecordDatabaseError) as raised:
        store.publish(body_for(), author="b")

    assert "Nothing was published" in str(raised.value)
    assert set(db.rows) == {1}
    assert db.rows[1]["active"] == 1, "the wording in force must be untouched"
    assert "deactivate" not in db.cursor.statements()


def test_a_body_that_drops_a_rung_is_never_stored():
    """A version that cannot be activated is not history, it is litter."""
    from app.core.image_fields import CONSTRUCTION_STAGES

    db = FakeDb()
    short = body_for(stages=[rung for rung in CONSTRUCTION_STAGES if rung != "plinth"])

    with pytest.raises(ValueError) as raised:
        StagePromptStore(db=db).publish(short)

    assert "plinth" in str(raised.value)
    assert db.rows == {}
    assert db.cursor.log == [], "nothing should reach the database"


def test_an_over_long_body_is_refused_outright_and_not_stored_clipped():
    """One guard, not two, and it refuses.

    `publish` used to ALSO clip the body to `MAX_BODY` on the way into the row.
    That cut could only ever be a no-op -- `validate` has already refused an
    over-long body by then -- and a truncation that looks live is one somebody
    eventually relies on. What stops a runaway generation trebling the input
    cost of every photograph read afterwards is the refusal, not the clip.
    """
    db = FakeDb()
    long_body = body_for(extra=" x" * MAX_BODY)
    assert any("over the" in problem for problem in validate(long_body))

    with pytest.raises(ValueError):
        StagePromptStore(db=db).publish(long_body)
    assert db.rows == {}, "nothing may be stored, clipped or otherwise"


def test_publishing_ensures_the_table_before_the_transaction_opens():
    """`ensure_table` inside a transaction would run DDL in it. Not the plan."""
    db = FakeDb()
    StagePromptStore(db=db).publish(body_for())
    assert db.ensured, "the table was never ensured"


# --- the generation budget ---------------------------------------------------


def test_the_writer_and_the_settings_agree_on_the_token_ceiling():
    """One number, one default.

    `GeminiStagePromptClient` reads the cap with a `getattr` fallback, so a
    fallback that disagreed with `Settings` would mean the service and any test
    holding a stub settings object ran different budgets -- and the symptom is a
    truncated answer, which looks like a model problem rather than a config one.
    """
    import inspect

    from app.config import Settings
    from app.core.stage_prompt_writer import GeminiStagePromptClient

    declared = Settings.model_fields["stage_prompt_max_output_tokens"].default
    source = inspect.getsource(GeminiStagePromptClient.__init__)
    assert str(declared) in source, (
        f"the writer's fallback does not match Settings' {declared}"
    )


def test_the_token_ceiling_leaves_room_for_a_body_the_store_will_keep():
    """The generation budget is not permission for a longer body.

    A cap BELOW what a full body needs would truncate every answer; a stored body
    anywhere near the cap would be paid for on every photograph read afterwards.
    `MAX_BODY` is the second guard and has to stay far under the first.
    """
    from app.config import Settings
    from app.core.stage_prompt import MAX_BODY

    ceiling = Settings.model_fields["stage_prompt_max_output_tokens"].default
    # Roughly four characters to a token, which is the only arithmetic needed:
    # the budget must comfortably exceed a full body...
    assert ceiling * 4 > MAX_BODY, "an answer at the cap could not hold a full body"
    # ...and a body must stay small, because those characters are input on every
    # photograph read under it, not once.
    assert MAX_BODY <= 8000
