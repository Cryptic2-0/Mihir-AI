"""The head office queue, and the four rules that keep a ruling a ruling.

`image_reviews` is gate 4: one row per photograph, opened by a machine and
decided by a person, and the last thing standing between a fraud finding or a
released challenge and a permanent floor reading. It is a small table and every
one of its interesting properties is a conflict rule, which is why almost every
test in this file writes twice and asserts about the second write:

  * **opening twice is one row, and the wait does not move.** The queue position
    IS the wait -- `pending()` orders on `opened_at` and nothing else -- so a
    second ground arriving against a photograph that has been sitting here since
    Tuesday must not send it to the back of the line;
  * **a second ground WIDENS the reason rather than replacing it.** This is the
    highest-value test in the file and the reason the column is a semicolon list
    instead of an enum. A photograph refused at the door, argued through by the
    field executive, and afterwards flagged by the fraud check is queued on two
    independent grounds, filed by two different gates at two different moments,
    and a reviewer has to see both -- "the door refused this and somebody argued
    it in, and then it matched last month's visit" is a different case to answer
    than either half alone. An enum would have had the second ground silently
    overwrite the first;
  * **a decided row is not put back on the queue by a fresh finding.** Gate 3
    re-runs every time a new neighbour lands in the corpus, so a photograph head
    office approved in March is flagged again in April, and an `open()` that
    reopened would put a ruled-on photograph in front of a reviewer for ever.
    `reopen()` is the undo, and it is a named method so that the undo is
    something somebody asked for;
  * **`decision` is three-state and the NULL is the queue.** NULL is head office
    not having ruled, 1 is approved, 0 is the flag upheld. Any layer that read
    the column as a boolean would report every waiting photograph as rejected,
    which is the same failure with the same shape everywhere in this schema.

And one departure from the house style, asserted here on purpose so that a later
reader does not "fix" it: **this store RAISES.** The rule that a log write is
never fatal does not extend to this table, because a swallowed `open()` is not a
missing log line -- it is a flagged photograph nobody will ever be shown. The one
read that fails quietly is `approved_ids`, and it fails CLOSED, which is the
opposite direction from every other swallow in this codebase and is tested
alongside.
"""
import pytest

from app.core.record_db import RecordDatabaseError
from app.core.review_record import (
    CREATE_TABLE_SQL,
    LIST_SEPARATOR,
    REASON_CHALLENGE,
    REASON_FRAUD,
    TABLE,
    ReviewStore,
    normalise,
    reason_tokens,
    to_row,
)

# Two identifiers of the right shape, so the CHAR(64) columns are exercised as
# the joins actually use them rather than as short strings the blank padding
# never shows up on.
A_PAIR = "c" * 64
A_CHECK = "1" * 64

# An opening stamped by hand, so that "the wait did not move" is a real assertion
# rather than two `datetime.now()` calls landing in the same second -- which, at
# this table's one-second resolution, they always would. The same device
# `tests/test_intake_challenge.py` uses for `released_at`.
OPENED_ON = "2026-01-05 09:00:00"


@pytest.fixture()
def reviews(record_tables):
    """A store bound to the TEST database, emptied before and after each test.

    Given the handle explicitly rather than by patching `get_record_db`, for the
    reason `tests/test_comparison_api.py::wired` gives at length: the module
    imports that function at import time, so patching it leaves this store's own
    binding pointing at whatever `RECORD_DB_HOST` names -- which is the LIVE
    database on a developer's machine.

    The schema comes up through the store's own `db` property and not through
    `ensure_table` directly, copying `tests/test_intake_challenge.py::challenges`.
    Today the two are the same thing -- `image_reviews` is new, so there is no
    older shape of it anywhere and no `_ensure_columns` to run first -- but the
    day a column is added to this table the property is the only route that runs
    the ALTER before the three `CREATE INDEX` statements at the end of
    `CREATE_TABLE_SQL`, one of which names `decision`. Going through the property
    is the order production uses, and a fixture that reached past it would be
    testing a shape no deployment has.
    """
    store = ReviewStore(record_tables)
    store.db  # noqa: B018 -- the migration, in the order production runs it
    record_tables.execute(f"DELETE FROM {TABLE}")
    yield store
    record_tables.execute(f"DELETE FROM {TABLE}")


def _pin(record_tables, image_id, opened_at=OPENED_ON):
    """Put one row's `opened_at` at a stated moment, by hand.

    Nothing in the store can do this -- `to_row` stamps now and `_INSERT_SQL`
    deliberately leaves `opened_at` out of the conflict SET -- which is precisely
    why the tests below have to. A wait measured in seconds cannot be asserted on
    at one-second resolution.
    """
    record_tables.execute(
        f"UPDATE {TABLE} SET opened_at = %s WHERE image_id = %s", (opened_at, image_id)
    )


class _RefusingDb:
    """A record database that cannot be reached, for the raising tests.

    `ensure_table` is the first thing `ReviewStore.db` touches, so raising there
    reaches every method in the store through the one door and none of them has
    to be stubbed individually. `RecordDatabaseError` and not some other
    exception, because that is the class `approved_ids` catches and the whole
    point of the two tests at the bottom of this file is which methods catch it
    and which deliberately do not.
    """

    def ensure_table(self, *_args, **_kwargs):
        raise RecordDatabaseError("no record database in this test")


# --- the shape of one row -------------------------------------------------------


def test_the_grounds_are_a_list_however_they_arrive():
    """The cell, a Python list and a bare word all mean the same thing.

    All three reach this module: the column holds the joined cell, an endpoint
    filing two grounds at once passes a list, and both gates pass one word.
    Lowercased and deduped because `_WIDEN_SQL` is a string match, so 'Fraud'
    beside 'fraud' would sit in the list twice and be counted twice by
    `counts()`.
    """
    assert reason_tokens("challenge; fraud") == ["challenge", "fraud"]
    assert reason_tokens([REASON_CHALLENGE, REASON_FRAUD]) == ["challenge", "fraud"]
    assert reason_tokens("FRAUD") == ["fraud"]
    assert reason_tokens(["fraud", "fraud"]) == ["fraud"]
    assert reason_tokens(None) == []


def test_a_row_is_shaped_and_a_decision_carries_its_moment():
    """`decided_at` does NOT default to now, and that is not an oversight.

    The row exists from the moment the photograph joins the queue and is
    undecided for as long as it waits, so a defaulted `decided_at` would say
    every waiting photograph had been ruled on. The one guard is the mirror of
    `intake_challenge.to_row`'s: a record that carries a decision but no
    timestamp gets one stamped now, because a decision with no time against it is
    a hole in the only audit trail this queue has.
    """
    waiting = to_row({"image_id": "img-1", "reason": [REASON_CHALLENGE]})
    assert waiting["opened_at"], "a queue row with no entry time cannot be ordered"
    assert waiting["decision"] is None
    assert waiting["decided_at"] is None

    ruled = to_row({"image_id": "img-1", "reason": "fraud", "decision": True})
    assert ruled["decision"] == 1
    assert ruled["decided_at"], "a decision with no moment is a hole in the trail"


def test_nobody_having_ruled_is_not_a_rejection():
    """Three-state, and here it is the load-bearing one: the NULL is the queue."""
    assert normalise({"image_id": "x", "decision": None})["decision"] is None
    assert normalise({"image_id": "x", "decision": 0})["decision"] is False
    assert normalise({"image_id": "x", "decision": 1})["decision"] is True


def test_the_grounds_come_back_both_ways():
    """`reason` is the cell the column holds; `reasons` is the same fact split.

    The duplication is deliberate. A log line printing the grounds as written
    wants the first; a screen drawing them as chips has to iterate the second.
    `app/api/v1/endpoints/review.py::_item` reads `reasons`, and the response
    model calls it `reason` because the DDL fixed the column's name before the
    value became a list.
    """
    back = normalise({"image_id": "x", "reason": "challenge; fraud"})
    assert back["reason"] == f"challenge{LIST_SEPARATOR}fraud"
    assert back["reasons"] == ["challenge", "fraud"]


def test_a_queue_row_naming_no_photograph_is_refused():
    """The key IS the photograph, so a row without one is a row no reviewer can
    ever act on. `ValueError` and not a swallowed warning: see the module
    docstring on why this store raises."""
    with pytest.raises(ValueError, match="image_id"):
        ReviewStore(None).open({"reason": REASON_FRAUD})


# --- against the database -------------------------------------------------------


def test_one_review_round_trips(reviews):
    key = "img-round-trip"
    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
    back = reviews.get(key)
    assert back["reasons"] == [REASON_FRAUD]
    assert back["comparison_id"] == A_PAIR
    assert back["decision"] is None, "a fresh row is waiting, not rejected"
    assert back["intake_id"] == "", (
        "CHAR(64) blank-pads on read, so an absent check must arrive as '' and "
        "not as sixty-four spaces -- `if row['intake_id']` has to mean what it says"
    )


def test_opening_twice_is_one_row_and_the_wait_does_not_move(reviews, record_tables):
    """The queue's fairness, in one assertion.

    `opened_at` is deliberately absent from `_INSERT_SQL`'s conflict SET. A
    second finding against a photograph that has been waiting since Tuesday must
    not send it to the back of the line, because the row has been waiting for an
    answer since the first ground was filed and the wait is the only thing
    `pending()` orders on. Only `reopen()` moves this column.
    """
    key = "img-twice"
    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
    _pin(record_tables, key)

    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})

    assert reviews.count() == 1, "one row per photograph, for ever"
    assert reviews.get(key)["opened_at"] == OPENED_ON, "the wait is the queue position"
    assert reviews.get(key)["reasons"] == [REASON_FRAUD], (
        "and a ground already in the cell is not appended a second time"
    )


def test_a_second_ground_widens_the_reason_rather_than_replacing_it(reviews,
                                                                   record_tables):
    """**The highest-value test in this file, and the reason `reason` is a list.**

    Two gates put a photograph here and they are independent. Gate 2 refused this
    one and a field executive objected their way past the refusal, which files
    `challenge` and carries an `intake_id` and no pair at all. Gate 3 then matched
    it against a neighbour and flagged it, which files `fraud` and carries a
    `comparison_id` and knows nothing about any front-door check. A reviewer has
    to see both grounds: the case to answer is "the door refused this, somebody
    argued it in, and then the fraud check matched it", which is not either half.

    An enum column would have had the second ground overwrite the first, or forced
    an invented `both` value that stops working the moment a third ground exists.
    So `open()` widens, and the two identifiers are filled IN rather than written
    over -- whichever gate arrives second must not blank what the first recorded,
    which is what the CASE-on-blank in `_INSERT_SQL` is for.

    The wait does not move for a second ground either, asserted here as well as
    above because this is the case it actually matters in.
    """
    key = "img-both-grounds"
    reviews.open({"image_id": key, "reason": REASON_CHALLENGE, "intake_id": A_CHECK})
    _pin(record_tables, key)

    widened = reviews.open({"image_id": key, "reason": REASON_FRAUD,
                            "comparison_id": A_PAIR})

    assert widened["reasons"] == [REASON_CHALLENGE, REASON_FRAUD], (
        "both grounds, in the order they arrived -- refused at the door, then flagged"
    )
    assert widened["reason"] == f"{REASON_CHALLENGE}{LIST_SEPARATOR}{REASON_FRAUD}"
    assert widened["intake_id"] == A_CHECK, "the challenge's check was not blanked"
    assert widened["comparison_id"] == A_PAIR, "and the finding's pair was filled in"
    assert widened["opened_at"] == OPENED_ON, "a second ground is not a new wait"
    assert reviews.count() == 1

    # And the row is now on the queue under EITHER ground, which is what the
    # per-ground filter on the head office screen reads.
    assert [one["image_id"] for one in reviews.pending(reason=REASON_CHALLENGE)] == [key]
    assert [one["image_id"] for one in reviews.pending(reason=REASON_FRAUD)] == [key]


def test_a_decided_row_is_not_silently_reopened_by_a_fresh_open(reviews, record_tables):
    """Gate 3 re-runs for ever, so `open()` must not undo a ruling.

    A new neighbour landing in the corpus re-checks every photograph near it, so
    one head office approved in March is flagged again in April and again in May.
    An `open()` that reopened would put a ruled-on photograph back in front of a
    reviewer every time the corpus grew, which is a queue nobody could ever
    finish. The new finding is not lost -- it is in `image_comparisons` where gate
    3 wrote it -- and `reopen()` is how a person gets it looked at again.

    The existing row is handed BACK rather than a fresh one being invented, so a
    caller composing a response shows what is really there.
    """
    key = "img-already-ruled"
    reviews.open({"image_id": key, "reason": REASON_CHALLENGE, "intake_id": A_CHECK})
    _pin(record_tables, key)
    reviews.decide(key, approved=True, reviewer="ho.desk",
                   note="The plot really is the whole of the site; the door was wrong.")

    again = reviews.open({"image_id": key, "reason": REASON_FRAUD,
                          "comparison_id": A_PAIR})

    assert again["decision"] is True, "the ruling stands"
    assert again["reasons"] == [REASON_CHALLENGE], "and the new ground did not widen it"
    assert again["comparison_id"] == "", "nor did the pair land on a decided row"
    assert again["opened_at"] == OPENED_ON
    assert reviews.count() == 1


def test_a_decision_needs_a_sentence_and_a_side(reviews):
    """Both guards raise, and both are about the same thing.

    This row is the only record anywhere of why a flagged photograph was let
    through: there is no history table beside it, and `image_approvals` holds a
    different fact about a different key. A tick with no words cannot tell the
    next reviewer, or the next re-fit of the intake rules, anything at all -- and
    on a queue with no authentication in front of it, where the name against a
    decision is whatever the caller typed, the sentence is the only thing that
    makes the decision auditable.

    Silence about the side is refused for a different reason: a NULL in that
    column IS the queue, so writing one would mean "decided to leave it
    undecided", which is indistinguishable from never having been touched.
    """
    key = "img-needs-words"
    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})

    with pytest.raises(ValueError, match="note"):
        reviews.decide(key, approved=True, note="   ")
    with pytest.raises(ValueError, match="tick or a cross"):
        reviews.decide(key, approved=None, note="cannot tell")

    assert reviews.get(key)["decision"] is None, "neither refusal wrote anything"


def test_deciding_something_that_is_not_open_is_none_and_creates_nothing(reviews):
    """None covers two cases and both read the same way: never queued, or already
    ruled on. The second is why deciding twice does not overwrite -- reversing a
    ruling is `reopen()` and then `decide()` again, so that the reversal is
    something somebody asked for rather than something that happened because a
    button was pressed twice."""
    assert reviews.decide("img-never-queued", approved=True, note="nothing here") is None
    assert reviews.count() == 0, "a decision cannot exist without something to decide"

    key = "img-decided-once"
    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
    first = reviews.decide(key, approved=False, reviewer="ho.desk",
                           note="Same building, same scaffolding, three weeks apart.")
    assert first["decision"] is False

    assert reviews.decide(key, approved=True, note="second thoughts") is None
    assert reviews.get(key)["decision"] is False, "the first ruling stands"
    assert reviews.get(key)["note"].startswith("Same building")


def test_the_queue_is_the_nulls_and_a_cross_is_not_one_of_them(reviews):
    """The three-state column, read the three ways a screen reads it.

    `pending()` is `decision IS NULL` and nothing else. A filter that read this
    column as a boolean would return the photographs head office has already
    closed, which is the exact opposite of a worklist.
    """
    reviews.open({"image_id": "img-open", "reason": REASON_FRAUD})
    reviews.open({"image_id": "img-yes", "reason": REASON_FRAUD})
    reviews.open({"image_id": "img-no", "reason": REASON_FRAUD})
    reviews.decide("img-yes", approved=True, note="A different site, months apart.")
    reviews.decide("img-no", approved=False, note="The same photograph twice.")

    assert [one["image_id"] for one in reviews.pending()] == ["img-open"]
    assert reviews.depth() == 1, "one photograph is waiting on a person"
    assert reviews.count() == 3, "and three rows are on the table"
    assert reviews.count(decided=True) == 2
    assert reviews.count(decided=False) == 1

    counted = reviews.counts()
    assert counted["open"] == 1
    assert counted["approved"] == 1
    assert counted["rejected"] == 1
    assert counted["total"] == 3
    assert counted["reasons"][REASON_FRAUD]["total"] == 3
    assert counted["reasons"][REASON_FRAUD]["open"] == 1


def test_the_queue_answers_oldest_first(reviews, record_tables):
    """Somebody is waiting, and has been waiting longest for the row at the top.

    The opposite order from the verdict log and the intake log, both read newest
    first, and the difference is the difference between a log and a worklist.
    """
    for index, key in enumerate(("img-tuesday", "img-wednesday", "img-thursday")):
        reviews.open({"image_id": key, "reason": REASON_FRAUD})
        _pin(record_tables, key, f"2026-01-0{index + 5} 09:00:00")

    assert [one["image_id"] for one in reviews.pending()] == [
        "img-tuesday", "img-wednesday", "img-thursday"
    ]
    assert reviews.oldest() == "2026-01-05 09:00:00"


def test_approved_ids_is_exactly_what_stage_detection_will_admit(reviews):
    """The set on gate 5's admission path, and the only thing that lifts the veto.

    `app/core/floor_stage_source.py` reads this to admit a photograph to a stage
    reading -- its rule is "nothing said fraud OR a reviewer approved it" -- so
    what is in here is what a person has cleared and nothing else. An open row is
    not in it, because head office has not finished; a cross is not in it,
    because head office said no.
    """
    reviews.open({"image_id": "img-waiting", "reason": REASON_FRAUD})
    reviews.open({"image_id": "img-cleared", "reason": REASON_FRAUD})
    reviews.open({"image_id": "img-closed", "reason": REASON_FRAUD})
    reviews.decide("img-cleared", approved=True,
                   note="Two genuine visits by one executive; the face drove the score.")
    reviews.decide("img-closed", approved=False, note="Last month's photograph, refiled.")

    assert reviews.approved_ids() == {"img-cleared"}


def test_reopening_undoes_the_decision_and_keeps_the_evidence_of_it(reviews,
                                                                   record_tables):
    """The explicit undo, and what it deliberately does NOT tidy away.

    `opened_at` moves to now, because the earlier wait ended when head office
    ruled and a reopening starts a new one -- keeping the original would leave a
    photograph decided in March and reopened in September permanently at the head
    of a queue ordered by how long people have been waiting, in front of
    photographs still waiting for a first answer.

    `reviewer`, `note` and `decided_at` are left exactly where they were. They are
    the only record anywhere that a ruling ever happened, and clearing them to
    tidy the row would destroy the evidence of the very thing being reversed. A
    row with a NULL `decision` and a populated `decided_at` reads correctly:
    somebody ruled at that moment, and the ruling has since been taken off.
    `intake_challenge.release` keeps `released_at` through a withdrawal on exactly
    this argument.
    """
    key = "img-reopened"
    reviews.open({"image_id": key, "reason": REASON_FRAUD, "comparison_id": A_PAIR})
    reviews.decide(key, approved=True, reviewer="ho.desk",
                   note="Cleared on the strength of the second photograph.")
    _pin(record_tables, key)

    reopened = reviews.reopen(key, reason="a later visit turned up")

    assert reopened["decision"] is None, "back on the queue"
    assert reopened["opened_at"] != OPENED_ON, "and waiting again from now"
    assert reopened["decided_at"], "the moment somebody ruled is not unsaid"
    assert reopened["reviewer"] == "ho.desk", "nor who they were"
    assert reopened["note"].startswith("Cleared on the strength")
    assert reopened["reasons"] == [REASON_FRAUD, "a later visit turned up"], (
        "the new ground is widened in, not written over what it was queued for"
    )
    assert reviews.approved_ids() == set(), "and gate 5 stops admitting it"


def test_there_is_nothing_to_reopen_on_a_row_already_waiting(reviews, record_tables):
    """None for both "no row" and "already open", and the second is not an
    oversight: a photograph already waiting is already where a reopen would put
    it, and touching it would reset `opened_at` and send a row queued since
    Tuesday to the back of the line for nothing."""
    assert reviews.reopen("img-nothing-here") is None

    key = "img-still-waiting"
    reviews.open({"image_id": key, "reason": REASON_FRAUD})
    _pin(record_tables, key)
    assert reviews.reopen(key) is None
    assert reviews.get(key)["opened_at"] == OPENED_ON, "and the wait was left alone"


def test_a_page_of_photographs_is_read_in_one_query(reviews):
    """What every joined screen needs: a page of uploads each carrying whatever
    the queue currently says about it, without a round trip per row. A photograph
    with no review row is ABSENT rather than present with nulls -- the honest
    answer, there being no row rather than a row saying nothing, and the ordinary
    case for almost everything in the corpus."""
    for key in ("img-a", "img-b"):
        reviews.open({"image_id": key, "reason": REASON_FRAUD})

    found = reviews.for_ids(["img-a", "img-b", "img-never-queued"])
    assert set(found) == {"img-a", "img-b"}
    assert reviews.for_ids([]) == {}


# --- the deliberate departure from the house rule -------------------------------


def test_this_store_raises_rather_than_swallowing(reviews):
    """**Asserted because it is a departure, and a later reader will otherwise
    "fix" it.**

    Every log write in this service is caught, logged at warning and forgotten,
    on the grounds that the answer which reached the caller is worth more than
    the row. That argument does not hold here. A failed `open()` is not a missing
    log line -- it is a flagged photograph that nobody will ever be shown, held
    out of gate 5 by nothing and queued for nobody. So the store raises and the
    CALLER chooses: `ingest_worker._open_review` catches it, reports it in the
    queue row and holds the photograph at `in_review` anyway, and the head office
    screen's own POST lets it reach the person pressing the button, who would
    otherwise believe they had filed a decision.

    Both a write and two reads are asserted, because the reads matter for the
    same reason in the other direction: a screen that cannot reach the database
    has to say so, and an empty queue looks exactly like a service with no work
    in it.
    """
    broken = ReviewStore(_RefusingDb())
    with pytest.raises(RecordDatabaseError):
        broken.open({"image_id": "img-lost", "reason": REASON_FRAUD})
    with pytest.raises(RecordDatabaseError):
        broken.pending()
    with pytest.raises(RecordDatabaseError):
        broken.counts()


def test_the_one_read_that_swallows_fails_closed(reviews):
    """`approved_ids` is the exception, and it fails in the safe direction.

    It is on the gate 5 admission path and only ever LIFTS a veto, so an
    unreadable table returning the empty set leaves the veto standing and a
    flagged photograph stays out of the readings. Failing open here would admit
    exactly the photographs a person has not yet cleared -- the one outcome
    nobody could see in the output, because the reading would look like every
    other reading.
    """
    assert ReviewStore(_RefusingDb()).approved_ids() == set()


# --- the schema is written down twice -------------------------------------------


def test_the_table_declares_the_three_ways_it_is_read():
    """The indexes are the queue, the log and the join back from a verdict screen.

    Asserted here as well as in `tests/test_record_db.py`, which compares this
    string against `scripts/postgres_init.sql`: that test catches the two copies
    drifting apart, and this one catches them being changed together in a way
    that drops the index the open queue is ordered by.
    """
    assert f"{TABLE}_idx_decision ON {TABLE} (decision, opened_at)" in CREATE_TABLE_SQL
    assert f"{TABLE}_idx_opened_at ON {TABLE} (opened_at)" in CREATE_TABLE_SQL
    assert f"{TABLE}_idx_comparison ON {TABLE} (comparison_id)" in CREATE_TABLE_SQL
    assert "decision       SMALLINT       NULL" in CREATE_TABLE_SQL, (
        "SMALLINT NULL and never BOOLEAN NOT NULL: the NULL is the queue"
    )
