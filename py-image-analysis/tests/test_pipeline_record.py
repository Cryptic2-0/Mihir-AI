"""The cursor: one row per photograph, moved in place, and the clock on it.

`image_pipeline` is the only mutable table in this schema. Every other record
module is an append-only log because each of them is a record of something that
HAPPENED, and the refit scripts read those tables on the assumption that a row
says what it said on the day it was written. This one is not a log, it is a
CURSOR -- where has this photograph got to -- and it is allowed to be mutable for
exactly one reason: **every fact in it is also in an append-only log**, so it can
be dropped and rebuilt (`scripts/backfill_pipeline.py`) without losing anything,
and what it buys is the funnel in one query instead of a four-table outer join
per page load.

That licence comes with one obligation, and it is the test this file exists for:

    mark() into a NEW state refreshes `entered_at`
    mark() into the state it is ALREADY in does NOT

`entered_at` is when the state last CHANGED, not when the row was last touched,
and the difference is the whole value of the column. "How long has this been
stuck" is the question the funnel screen exists to answer; a timestamp that any
idempotent re-mark refreshes answers "how long since something last touched it"
instead, which is a different number and a useless one. A drain that re-marks its
in-flight rows every pass would peg every stuck row at a few seconds old for
ever, and the backlog would be invisible on the one screen built to show it. The
`CASE` in the `ON CONFLICT DO UPDATE` is what keeps the two apart, inside one
statement rather than through a read-then-write, and `test_re_marking_...` below
is the assertion that protects it.

The other three properties worth pinning:

  * **fields not passed are not blanked.** Gate 4 moves a row months after the
    ingest knowing nothing but an `image_id` and a word, and it must not wipe the
    dealer the ingest recorded. That is why the `SET` clause is assembled from the
    keyword arguments rather than being one fixed statement -- and why
    `last_error=''` genuinely clears, because a photograph that failed, was
    retried and got through must not carry yesterday's traceback into `cleared`.
  * **`counts()` covers every state.** It IS the funnel: nine buckets in one
    query, in pipeline order, plus a `total` that is deliberately not their sum.
  * **every write is swallowed.** Further than any other store here: a database
    failure, a blank key and an unrecognised state are all caught, logged at
    warning and forgotten. This row is a bystander to the work -- the vector is
    the thing worth having and the verdict is the thing the caller asked for --
    and a cursor must never be the reason either is lost. What is lost when a
    write fails is a photograph missing from the funnel, which is a screen with a
    gap in it rather than an ingest with a hole in it.
"""
import logging
from pathlib import Path

import pytest

from app.core.pipeline_record import (
    STATE_CLEARED,
    STATE_CORPUS,
    STATE_CLOSED,
    STATE_DESCRIBED,
    STATE_HELD,
    STATE_IN_REVIEW,
    STATE_QUEUED_FRAUD,
    STATE_REJECTED_LOCAL,
    STATE_RELEASED,
    STATE_STAGED,
    STATES,
    TABLE,
    TERMINAL_STATES,
    PipelineStore,
    is_terminal,
    normalise,
    to_row,
)
from app.core.record_db import RecordDatabaseError

A_CHECK = "9" * 64

# An entry stamped by hand. Timestamps here are '%Y-%m-%d %H:%M:%S' -- one-second
# resolution -- so two `datetime.now()` calls inside one test land in the same
# second and "the clock did not move" could not be told from "the clock moved".
# Every assertion in this file about `entered_at` rests on this pin, exactly as
# `tests/test_intake_challenge.py` pins `released_at` for the same reason.
ENTERED_ON = "2026-01-05 09:00:00"


@pytest.fixture()
def pipeline(record_tables):
    """A store bound to the TEST database, emptied before and after each test.

    Given the handle explicitly rather than by patching `get_record_db`, for the
    reason `tests/test_comparison_api.py::wired` gives: the module imports that
    function at import time, so patching it leaves this store's own binding
    pointing at whatever `RECORD_DB_HOST` names.

    **That matters more for this table than for any other in the suite.** It is
    the one MUTABLE table in the schema, so a stray write does not add a row
    somebody can spot and delete later -- it MOVES a real photograph's state and
    resets the clock on how long it has been there. A test that quietly marked a
    production photograph `held` would take it out of the pipeline for good, and
    the funnel would show it as refused at the door with a fresh timestamp saying
    it happened just now. `tests/conftest.py::no_live_clients` blocks
    `get_pipeline_store` on those grounds; this fixture is what that guard asks
    for instead.

    The table is the migrations' (applied to the test schema by tests/conftest.py).
    """
    store = PipelineStore(record_tables)
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


def _pin(record_tables, image_id, entered_at=ENTERED_ON):
    """Put one row's `entered_at` at a stated moment, by hand.

    Nothing in the store will do this to an existing row -- `_WRITABLE_COLUMNS`
    excludes the column precisely so that no caller can reset the stuck clock --
    which is why the tests below reach past it with an UPDATE.
    """
    record_tables.execute(
        f"UPDATE {TABLE} SET entered_at = %s WHERE image_id = %s", (entered_at, image_id)
    )


BASELINE_SQL = (Path(__file__).resolve().parents[1] / "migrations" / "record"
                / "0001_baseline.sql").read_text(encoding="utf-8")


class _RefusingDb:
    """A record database that cannot be reached, for the swallowing test.

    Every method raises, so every store method meets it through the one door.
    `RecordDatabaseError` because that is what an unreachable server actually
    raises -- though `mark` catches `Exception`, deliberately and more widely
    than any other write in this package.
    """

    def __getattr__(self, _name):
        def refuse(*_args, **_kwargs):
            raise RecordDatabaseError("no record database in this test")

        return refuse


# --- the vocabulary ------------------------------------------------------------


def test_the_nine_states_are_in_pipeline_order():
    """`STATES` is the order `counts()` reports and the funnel is drawn in.

    Asserted rather than assumed, because a reordering would silently redraw the
    funnel: the screen iterates this tuple, and a `held` bucket appearing after
    `cleared` would show a photograph moving backwards through the gates.
    """
    assert STATES == (
        STATE_REJECTED_LOCAL,
        STATE_DESCRIBED,
        STATE_HELD,
        STATE_RELEASED,
        STATE_QUEUED_FRAUD,
        STATE_IN_REVIEW,
        STATE_CLEARED,
        STATE_CLOSED,
        STATE_STAGED,
    )


def test_only_the_terminal_states_mean_a_still_row_is_not_stuck():
    """The stuck filter's exclusions (rejected locally, closed, staged, corpus), and
    the three absences that matter more.

    `held`, `in_review` and `cleared` are all deliberately NOT terminal, and each
    absence is a real class of stall: a refusal nobody has looked at is a site
    visit whose comparison never happened, head office is a queue of people and
    so the likeliest place in this pipeline for work to sit for a fortnight, and
    a photograph cleared weeks ago with no floor reading is a stage detector that
    has stopped running. Adding any of the three here would hide exactly the work
    the screen exists to surface.
    """
    assert TERMINAL_STATES == (STATE_REJECTED_LOCAL, STATE_CLOSED, STATE_STAGED, STATE_CORPUS)
    assert is_terminal(STATE_STAGED) is True
    assert is_terminal(STATE_HELD) is False
    assert is_terminal(STATE_IN_REVIEW) is False
    assert is_terminal(STATE_CLEARED) is False
    assert is_terminal("Staged") is True, "the state word is matched case-insensitively"
    assert is_terminal("nonsense") is False


def test_an_unrecognised_state_is_refused_rather_than_guessed():
    """There is no safe default here, and that is why `_as_state` has none.

    `ingest_queue._as_state` falls back to `waiting`, where the worst case is one
    repeated claim. Nothing plays that role in this table: `described` would claim
    $0.002828 was spent that may not have been, `held` would refuse a photograph
    nobody refused, and `cleared` would let a flagged one past head office. So an
    unreadable state comes back as '' and `mark` declines to write it.
    """
    assert to_row({"image_id": "x", "state": "HELD"})["state"] == STATE_HELD
    assert to_row({"image_id": "x", "state": "in-review"})["state"] == ""
    assert to_row({"image_id": "x", "state": None})["state"] == ""


def test_nobody_having_objected_is_not_a_refusal_to_release():
    """`released` is three-state and the third state is the useful one.

    1: a field executive objected and the photograph came through on that
    objection, so gate 4 must see it whatever gate 3 says. 0: somebody looked at
    the objection and declined. NULL: nobody ever objected, which is not the same
    fact as either -- and a screen drawing a cross for it would be inventing a
    decision nobody took.
    """
    assert normalise({"image_id": "x", "released": None})["released"] is None
    assert normalise({"image_id": "x", "released": 0})["released"] is False
    assert normalise({"image_id": "x", "released": 1})["released"] is True


def test_a_flag_where_a_dealerhistory_row_belongs_is_not_row_one():
    """`_as_int` guards `isinstance(value, bool)` first, and this is why.

    `int(True)` is 1, so a caller passing a flag where `dh_id` belongs would
    otherwise file the photograph against `dealerhistory` row 1, which exists and
    belongs to somebody else. `workflow_record._as_int` guards it the same way.
    """
    assert to_row({"image_id": "x", "state": STATE_HELD, "dh_id": True})["dh_id"] is None
    assert to_row({"image_id": "x", "state": STATE_HELD, "dh_id": "4218"})["dh_id"] == 4218
    assert to_row({"image_id": "x", "state": STATE_HELD, "dh_id": "rubbish"})["dh_id"] is None


# --- the clock, which is what the mutability is for ----------------------------


def test_marking_into_a_new_state_refreshes_the_clock(pipeline, record_tables):
    """A real move restarts the wait, because the wait is a wait in the new state.

    A photograph that was `described` on Tuesday and `held` on Wednesday has been
    held since Wednesday, and "how long has this been held" is the number the
    screen prints. Keeping the earlier stamp would report the age of the
    photograph rather than the age of the stall.
    """
    key = "img-moved"
    pipeline.mark(key, STATE_DESCRIBED)
    _pin(record_tables, key)

    moved = pipeline.mark(key, STATE_HELD, intake_id=A_CHECK)

    assert moved["state"] == STATE_HELD
    assert moved["entered_at"] != ENTERED_ON, "a real move restarts the clock"
    assert moved["entered_at"] > ENTERED_ON
    assert pipeline.count() == 1, "moved in place -- one row per photograph, for ever"


def test_re_marking_into_the_state_it_is_already_in_does_not(pipeline, record_tables):
    """**The assertion this table's mutability rests on.**

    Without it `entered_at` decays from "when did this get stuck" into "when did
    something last touch it", and those are different numbers with different
    uses. The drain re-marks its in-flight rows on every pass; a worker that
    retries a held photograph re-marks it `held`; the backfill re-derives states
    that have not changed. Every one of those would refresh the stamp under a
    plain `entered_at = EXCLUDED.entered_at`, and the funnel would then report
    every stuck row as seconds old for ever -- a backlog invisible on the one
    screen built to show it, with no error anywhere to say so.

    The `CASE` compares against `image_pipeline.state`, which inside a
    `DO UPDATE` is the row as it stands BEFORE this statement's `SET` list is
    applied, so `state = EXCLUDED.state` sitting first in the clause does not
    spoil the comparison. That is worth an assertion rather than a reading of the
    SQL, because the statement reads as though it might.

    The re-mark carries a field, so this also pins that touching the row for
    another reason does not move the clock either.
    """
    key = "img-stuck"
    pipeline.mark(key, STATE_HELD, intake_id=A_CHECK)
    _pin(record_tables, key)

    again = pipeline.mark(key, STATE_HELD, last_error="still waiting on a retake")

    assert again["entered_at"] == ENTERED_ON, (
        "an idempotent re-mark must not restart the stuck clock"
    )
    assert again["last_error"] == "still waiting on a retake", "but the field did land"
    assert pipeline.get(key)["entered_at"] == ENTERED_ON


def test_a_new_row_may_be_stamped_when_the_photograph_really_arrived(pipeline):
    """For the backfill, whose honest timestamp is the log's and not this run's.

    `to_row` honours an `entered_at` it is handed and it reaches the INSERT, so
    `scripts/backfill_pipeline.py` can create a row saying a photograph was
    refused in June rather than saying the funnel was rebuilt this afternoon --
    which would report eleven thousand photographs as having arrived at once and
    make the stuck filter useless on the whole corpus.

    What no caller can do is move the column on an EXISTING row without changing
    its state: `_WRITABLE_COLUMNS` excludes it, which is the mechanism behind the
    test above.
    """
    key = "img-backfilled"
    made = pipeline.mark(key, STATE_HELD, entered_at="2026-06-01 07:30:00",
                         intake_id=A_CHECK)
    assert made["entered_at"] == "2026-06-01 07:30:00"


# --- what a mark writes, and what it leaves alone ------------------------------


def test_fields_not_passed_are_not_blanked(pipeline):
    """Gate 4 knows an `image_id` and a word, months after the ingest.

    It must not wipe the dealer, the link or the visit date the ingest route
    recorded -- and it cannot be asked to carry them, because it has never seen
    them. This is why the `SET` clause is assembled per call from the keyword
    arguments instead of being one fixed statement: `COALESCE(EXCLUDED.x,
    table.x)` cannot tell "the caller said nothing" from "the caller said blank"
    on a `TEXT NOT NULL DEFAULT ''` column.
    """
    key = "img-keeps-its-dealer"
    pipeline.mark(
        key,
        STATE_DESCRIBED,
        source_url="https://example.invalid/visit.jpg",
        dh_id=4218,
        dealer_id="D-9001",
        post_user="ravi.k",
        visit_date="2026-06-01",
    )

    moved = pipeline.mark(key, STATE_CLEARED)

    assert moved["dealer_id"] == "D-9001"
    assert moved["post_user"] == "ravi.k"
    assert moved["visit_date"] == "2026-06-01"
    assert moved["dh_id"] == 4218
    assert moved["source_url"] == "https://example.invalid/visit.jpg"


def test_a_failure_can_be_cleared_and_the_two_nullables_cannot(pipeline):
    """The one asymmetry in the SET clause, and both halves of it are deliberate.

    `last_error` MUST be clearable. A photograph that failed, was retried and
    succeeded, still showing yesterday's traceback beside a `cleared` state, is a
    screen that lies -- so an explicit '' writes through.

    `dh_id` and `released` go through a COALESCE instead, so naming either with
    None leaves it alone. For those two NULL is the column's own "never said":
    there is no `dealerhistory` row, nobody ever objected. The way back to NULL is
    never to have left it, not a write that un-records a decision -- which is the
    reading `intake_challenge._COALESCE_ON_CONFLICT` settled on for `released`,
    the same column carried across.
    """
    key = "img-retried"
    pipeline.mark(key, STATE_QUEUED_FRAUD, dh_id=4218, released=True,
                  last_error="the judge did not answer")
    assert pipeline.get(key)["last_error"] == "the judge did not answer"

    cleared = pipeline.mark(key, STATE_CLEARED, last_error="", dh_id=None, released=None)

    assert cleared["last_error"] == "", "yesterday's traceback is gone"
    assert cleared["dh_id"] == 4218, "and silence did not un-say the dealerhistory row"
    assert cleared["released"] is True, "nor un-record the objection that let it through"


def test_a_released_photograph_carries_that_fact_past_the_fraud_check(pipeline):
    """`released` is a column as well as a state, and they say different things.

    The state is where the photograph is NOW. The column is the fact that it got
    past the door on a field executive's objection rather than on the gate's own
    say-so, and that fact has to survive the photograph moving on, because gate 4
    must see every challenged photograph whatever gate 3 concluded about it. A row
    reading `state = 'cleared', released = 1` is not a contradiction; it is a
    photograph on its way to head office.
    """
    key = "img-released"
    pipeline.mark(key, STATE_RELEASED, released=True, intake_id=A_CHECK)
    onwards = pipeline.mark(key, STATE_CLEARED)

    assert onwards["state"] == STATE_CLEARED
    assert onwards["released"] is True, "the objection is still the reason it is here"
    assert onwards["intake_id"] == A_CHECK, (
        "CHAR(64) blank-pads on read; the check must come back as the key it is"
    )


def test_an_absent_check_comes_back_empty_and_not_as_sixty_four_spaces(pipeline):
    """The blank-padding trap, asserted against a real PostgreSQL.

    `intake_id` is CHAR(64) with a '' default, so a row with no intake check
    behind it comes back as sixty-four SPACES rather than as ''. Untrimmed,
    `if row["intake_id"]:` is True for every such row and the caller goes looking
    in `image_intake` for a check filed under a key of whitespace.
    `app/core/ingest_queue.py` hit exactly this.
    """
    key = "img-no-check"
    pipeline.mark(key, STATE_DESCRIBED)
    assert pipeline.get(key)["intake_id"] == ""


# --- the funnel ----------------------------------------------------------------


def test_counts_covers_every_state(pipeline):
    """It IS the funnel: nine buckets and a total, in one query.

    Every state, not the ones a test happened to think of -- a bucket missing
    from `counts()` is a column of photographs missing from the screen, with
    nothing anywhere reporting it. The `total` is deliberately not the sum: `mark`
    refuses a state it does not recognise, so a row holding something else should
    be impossible, but a hand-written INSERT could leave one and buckets that
    quietly did not add up would be the only sign of it.
    """
    for index, state in enumerate(STATES):
        pipeline.mark(f"img-{index}-{state}", state)

    counted = pipeline.counts()
    assert set(counted) == set(STATES) | {"total", STATE_CORPUS}
    for state in STATES:
        assert counted[state] == 1, f"{state} is not counted"
    assert counted["total"] == len(STATES)
    assert sum(counted[state] for state in STATES) == counted["total"]


def test_corpus_is_counted_outside_the_funnel(pipeline):
    """The backfill's photographs are reported as `corpus` and are not in the funnel.

    They are not in `STATES`, not in `total`, not on an unfiltered page, and never
    stuck -- but a state filter of `corpus` finds them.
    """
    pipeline.mark("img-visit", STATE_STAGED)
    pipeline.mark("img-fill-1", STATE_CORPUS, source_url="https://example.test/1.jpg")
    pipeline.mark("img-fill-2", STATE_CORPUS)

    counted = pipeline.counts()
    assert counted["corpus"] == 2
    assert counted[STATE_STAGED] == 1
    assert counted["total"] == 1, "the funnel total leaves the corpus out"
    assert STATE_CORPUS not in STATES
    assert [row["image_id"] for row in pipeline.all()] == ["img-visit"]
    assert len(pipeline.all(state=STATE_CORPUS)) == 2
    assert pipeline.all(stuck_for_s=0, state=STATE_CORPUS) == []
    assert pipeline.count(STATE_CORPUS) == 2


def test_one_state_can_be_counted_and_dated_on_its_own(pipeline, record_tables):
    """`oldest_in` is the other half of `counts()`, and the more useful half.

    Two hundred rows `in_review` is fine if the oldest of them arrived ninety
    seconds ago and is a broken process if it arrived on Tuesday. A count alone
    cannot tell those apart, and it is the second reading that says whether
    anybody is working the queue at all.

    An unrecognised state counts zero and dates None rather than counting
    everything, for the reason `all()` returns nothing for one: a filter the
    database cannot honour must narrow, never widen.
    """
    pipeline.mark("img-old", STATE_IN_REVIEW)
    _pin(record_tables, "img-old", "2026-01-05 09:00:00")
    pipeline.mark("img-new", STATE_IN_REVIEW)
    _pin(record_tables, "img-new", "2026-02-05 09:00:00")

    assert pipeline.count(STATE_IN_REVIEW) == 2
    assert pipeline.count(STATE_HELD) == 0
    assert pipeline.count() == 2
    assert pipeline.oldest_in(STATE_IN_REVIEW) == "2026-01-05 09:00:00"
    assert pipeline.oldest_in(STATE_HELD) is None
    assert pipeline.count("nonsense") == 0
    assert pipeline.oldest_in("nonsense") is None


def test_the_stuck_list_is_a_worklist_and_leaves_the_finished_alone(pipeline,
                                                                   record_tables):
    """Oldest first, and only the states a person can still do something about.

    A `staged` row that has been `staged` since Tuesday is not stuck, it is
    finished -- and a stuck list sorted newest first buries the longest-waiting
    row under this morning's arrivals, which is precisely backwards for the person
    working through it.

    A state that cannot exist narrows to nothing rather than being ignored and
    returning the whole table as though the filter had been honoured. That version
    of the bug is one of the four failures `app/core/workflow_build.py` was
    written about.
    """
    for key, state in (("img-held", STATE_HELD),
                       ("img-review", STATE_IN_REVIEW),
                       ("img-staged", STATE_STAGED),
                       ("img-closed", STATE_CLOSED)):
        pipeline.mark(key, state)
        _pin(record_tables, key)
    pipeline.mark("img-fresh", STATE_HELD)  # entered just now, so not yet stuck

    stuck = [row["image_id"] for row in pipeline.all(stuck_for_s=60)]
    assert stuck == ["img-held", "img-review"], (
        "held and in_review are chaseable; staged and closed are finished"
    )
    assert pipeline.all(state="nonsense") == []
    assert [row["image_id"] for row in pipeline.all(state=STATE_HELD, stuck_for_s=60)] == [
        "img-held"
    ]


def test_a_page_of_photographs_is_read_in_one_query(pipeline):
    """One query for a whole page, and an id with no row is ABSENT.

    The honest answer -- there is no row, rather than a row saying nothing -- and
    the shape every log screen needs so it can join the cursor onto the page it
    already holds without a round trip per row.
    """
    pipeline.mark("img-p", STATE_HELD)
    pipeline.mark("img-q", STATE_CLEARED)

    found = pipeline.for_ids(["img-p", "img-q", "img-never-seen"])
    assert set(found) == {"img-p", "img-q"}
    assert found["img-p"]["state"] == STATE_HELD
    assert pipeline.for_ids([]) == {}


def test_a_photograph_this_table_never_heard_of_is_none(pipeline):
    """None is a real answer, and reading it as "never refused" is the laundering
    bug in a new place.

    With the probe ahead of the door a REFUSED photograph HAS a vector, so
    presence in the vector store is no longer proof of an accept and the pipeline
    state is what the reuse shortcut reads instead. A photograph ingested before
    this table existed has no row here, and so does one whose `mark` was
    swallowed -- so a caller deciding whether to let bytes past the door must
    read None as "nothing recorded, go and ask the logs", never as "nothing ever
    refused this". `EmbeddingService._standing_refusal` answers UNDETERMINED for
    exactly this case and spends an intake check rather than guessing.
    """
    assert pipeline.get("img-never-ingested") is None
    assert pipeline.get("") is None


# --- never fatal, further than anywhere else in this package -------------------


def test_a_failed_write_is_swallowed_rather_than_raised(pipeline):
    """The cursor must never be the reason a verdict is lost.

    A queue row IS the work, so `IngestQueueStore.enqueue` raises when it cannot
    be written. This row is a note about work that is happening anyway: the
    vector is stored, the verdict has reached the requester, and a database that
    could not be reached must not turn either into a 500. So the failure is
    caught, logged at warning, and the row the store MEANT to write is handed
    back -- honestly what was intended rather than what is stored, so a caller
    composing a response is never handed None.
    """
    broken = PipelineStore(_RefusingDb())
    meant = broken.mark("img-unwritable", STATE_HELD, dealer_id="D-9001")
    assert meant["image_id"] == "img-unwritable"
    assert meant["state"] == STATE_HELD
    assert meant["dealer_id"] == "D-9001"


def test_a_blank_key_and_an_unknown_state_are_warned_about_and_not_written(
    pipeline, caplog
):
    """Two more swallows, and each is a caller's mistake rather than the server's.

    A row keyed on nothing could never be matched back to a photograph by any
    later reader, so there is nothing to gain by writing it. An unrecognised state
    is refused rather than corrected, because there is no safe guess -- see
    `test_an_unrecognised_state_is_refused_rather_than_guessed`. Both come back as
    the row that was meant, with '' where the refused value was, and the warning
    in the log is the only record that anything went wrong: that is the price of a
    write nothing may depend on, and it is why the log line is asserted here.
    """
    with caplog.at_level(logging.WARNING):
        no_key = pipeline.mark("", STATE_HELD)
        no_state = pipeline.mark("img-bad-state", "in-review")

    assert no_key["image_id"] == ""
    assert no_state["state"] == "", "the refused word is not stored as a tenth state"
    assert pipeline.count() == 0, "and neither wrote a row"
    assert "no image_id" in caplog.text
    assert "in-review" in caplog.text


def test_a_keyword_with_no_column_is_dropped_with_a_warning(pipeline, caplog):
    """`mark(image_id, state, dealer='X')` is a typo somebody needs telling about.

    Dropped rather than raised, because this write is never fatal -- but named in
    the log, because a silently ignored field is a value the caller believes is on
    the row. The mark itself still succeeds: one bad keyword must not cost the
    state change it came with.
    """
    with caplog.at_level(logging.WARNING):
        marked = pipeline.mark("img-typo", STATE_HELD, dealer="D-9001")

    assert marked["state"] == STATE_HELD, "the state change still landed"
    assert marked["dealer_id"] == "", "and the misspelled field went nowhere"
    assert "dealer" in caplog.text


def test_clearing_reports_what_it_threw_away(pipeline):
    """Safe here in a way it is not on any other table, and for the reason this
    one is mutable at all: every row is derived from an append-only log, so a
    cleared table is a funnel to be rebuilt rather than a fact destroyed. The
    count is a report and not a guarantee -- it and the DELETE are two statements
    -- which is the same bargain `ComparisonRecordStore.clear` makes."""
    pipeline.mark("img-x", STATE_HELD)
    pipeline.mark("img-y", STATE_STAGED)

    assert pipeline.clear() == 2
    assert pipeline.count() == 0


# --- the schema is written down twice -------------------------------------------


def test_the_table_declares_the_three_ways_it_is_read():
    """State-and-clock, dealer, and the plain log order.

    `tests/test_record_db.py` compares the baseline migration against
    `scripts/postgres_init.sql` and catches the two copies drifting apart; this
    catches them being changed together in a way that drops the index the funnel
    and the stuck filter are both answered from.
    """
    assert f"{TABLE}_idx_state ON {TABLE} (state, entered_at)" in BASELINE_SQL
    assert f"{TABLE}_idx_dealer ON {TABLE} (dealer_id)" in BASELINE_SQL
    assert f"{TABLE}_idx_entered_at ON {TABLE} (entered_at)" in BASELINE_SQL
    assert "released     SMALLINT      NULL" in BASELINE_SQL, (
        "SMALLINT NULL and never BOOLEAN: nobody having objected is its own fact"
    )


def test_a_second_visit_with_the_same_photo_leaves_the_first_visits_row(pipeline):
    """The same bytes filed on a second visit (a copy) must not move the row of
    the visit that filed them first: rejecting the copy closed the genuine visit
    on stage on 2026-10-30. The copy's own progress is in its review and verdict."""
    pipeline.mark("img-shared", "staged", dh_id=1, dealer_id="A")
    out = pipeline.mark("img-shared", "closed", dh_id=2, dealer_id="B")
    row = pipeline.get("img-shared")
    assert (row["state"], row["dh_id"], row["dealer_id"]) == ("staged", 1, "A")
    assert out["state"] == "staged" and out["dh_id"] == 1


def test_the_same_visit_still_moves_its_row(pipeline):
    pipeline.mark("img-own", "in_review", dh_id=1)
    pipeline.mark("img-own", "closed", dh_id=1)
    assert pipeline.get("img-own")["state"] == "closed"


def test_a_row_with_no_visit_is_claimed_by_the_first_that_names_one(pipeline):
    pipeline.mark("img-free", "described")
    pipeline.mark("img-free", "queued_fraud", dh_id=5)
    row = pipeline.get("img-free")
    assert (row["state"], row["dh_id"]) == ("queued_fraud", 5)


def test_counts_by_user_is_the_funnel_per_employee(pipeline):
    """Each employee asked about gets the funnel over their own photographs.

    Corpus rows are outside it, as in `counts()`; an employee with no rows is
    present with zeroes rather than absent, and nobody else is counted.
    """
    pipeline.mark("img-a1", STATE_HELD, post_user="7")
    pipeline.mark("img-a2", STATE_CLOSED, post_user="7")
    pipeline.mark("img-a3", STATE_CLEARED, post_user="7")
    pipeline.mark("img-a4", STATE_CORPUS, post_user="7")
    pipeline.mark("img-b1", STATE_IN_REVIEW, post_user="8")
    pipeline.mark("img-c1", STATE_HELD, post_user="9")

    counted = pipeline.counts_by_user(["7", "8", "10"])
    assert set(counted) == {"7", "8", "10"}
    assert counted["7"]["total"] == 3
    assert (counted["7"][STATE_HELD], counted["7"][STATE_CLOSED], counted["7"][STATE_CLEARED]) == (1, 1, 1)
    assert counted["7"][STATE_CORPUS] == 1
    assert counted["8"][STATE_IN_REVIEW] == 1 and counted["8"]["total"] == 1
    assert counted["10"]["total"] == 0 and counted["10"][STATE_HELD] == 0
    assert pipeline.counts_by_user([]) == {}
