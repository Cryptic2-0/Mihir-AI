"""The head office queue -- keyed on the PHOTOGRAPH and the FILING it came in on.

Gate 4 of the pipeline: the one place in this service where a person is asked to
rule on a photograph before it is allowed to produce a floor reading. Two
independent things put a photograph here, and the shape of this table follows
from the fact that they are independent:

    the fraud check flagged it            gate 3 said `fraud` or `suspected`
    it was challenged through the door    gate 2 refused it and somebody objected

**Keyed on (image_id, subject), since 2026-10-26.** `image_id` names the bytes
-- the cached analysis is shared by every filing of them -- and `subject` names
the filing: the CRM visit (`dh:<id>`) or the link the job was queued for
(`job_store.visit_subject`). Keyed on the image alone, an approval given to one
visit authorised every later visit that reused the same bytes: a photograph
approved in March cleared April's copy of it on another account with no new
review (docs/audits/2026-10-26-system-review.md, finding 3). Rows from before the
change keep `subject=''` and stay asset-wide history; they never authorise a
scoped filing. `source_url`, `dealer_id`, `dh_id` and `visit_date` say which
filing a row is about, so a screen need not guess from the photograph.

**Why this is not three more columns on `image_approvals`.** That table is keyed
on `comparison_id` and means exactly one thing: a reviewer's tick or cross on one
PAIR of photographs. A photograph arriving here because it was CHALLENGED may
have no comparison at all -- a dealer with no neighbours in the corpus produces no
candidate, so no pair, so nothing for a row there to be keyed on. So the queue is
a table of its own, and `image_approvals` keeps meaning precisely what it always
meant: *was this pair approved*, against this table's *was this filing cleared for
the pipeline*. The second is the one gate 5 needs.

**`reason` is a LIST and not an enum.** A photograph can be challenged through the
door AND then flagged by the fraud check -- two grounds from two gates at two
moments, and a reviewer needs both. So the column is a semicolon-joined list
(`LIST_SEPARATOR`, "; ", because a value can contain a comma), and `open()`
WIDENS it: opening with 'fraud' a row already open for 'challenge' leaves
'challenge; fraud'.

**`decision` is SMALLINT NULL and three-state, and the NULL is the queue.** NULL
is not yet ruled, 1 approved, 0 the flag upheld and the filing closed. Every
open-queue read is `decision IS NULL`, so collapsing the NULL to 0 anywhere -- a
screen, a filter, a DEFAULT -- would empty the queue by declaring every waiting
photograph rejected.

**A decided filing is not put back on the queue by a fresh finding.** `open()` on
a row that carries a decision leaves it alone and hands the row back. The fraud
check re-runs whenever a new neighbour lands, so an `open()` that reopened would
put a ruled-on photograph in front of a reviewer every time the corpus grew.
Undoing a ruling is `reopen()`, which a person asks for by name. A NEW filing of
the same bytes is a new subject, so it is a new row and is reviewed on its own.

**A decision without a sentence is refused.** This row is the only record of why a
flagged photograph was let through, and by the time anything reaches it the
service has spent real money forming an opinion (a judgement is $0.0009 to
$0.0045) that a silent tick would throw away.

**`reviewer` is a name, not an identity.** It is what the console sent: the user
signed in to it. Nothing on the server checks it yet -- a CAS check is to be added
with the CAS team -- so it is worth as much as the console is trusted, and the
required note is what makes a decision traceable. Worth knowing, because a tick
here admits a filing to gate 5.

**A decision and its stage work commit together.** `decide()` and `reopen()` write
the row and a stage-reconciliation job in `pipeline_jobs` in one record-database
transaction, so a ruling cannot land without the job that applies it, nor the job
without the ruling. The stage database is separate and catches up when the job
runs; until then the stage endpoints re-check this table before returning a
reading, so a reversed filing stops showing at once.

**CHAR(64) blank-pads on read.** `comparison_id` and `intake_id` are CHAR(64) with a
'' default so they join back as primary-key lookups, and PostgreSQL hands a
defaulted one back as sixty-four SPACES. `normalise` strips them and every SQL
emptiness test is wrapped in TRIM. Untrimmed, `if row["comparison_id"]:` is True
for every row that has no comparison -- the very case this table exists for.

**No index in `CREATE_TABLE_SQL` may name a column added later.** `db` runs
`ensure_table` first and `ensure_subject_key`'s ALTERs after it. Against an older
table missing a column an index names, `ensure_table` raises and never memoises,
so every later access raises too -- a trap this repo has fallen into once. An
index on `subject`, `dh_id` or any later column belongs after its ALTER in
`ensure_subject_key`, not here.

**Failure is the caller's to swallow, not this module's.** A failed `open()` is a
flagged photograph nobody will be shown -- a missing review, not a missing log
line -- so the store raises and the caller chooses: the verdict step retries, the
head office screen shows the error to the person pressing the button. The one
read that fails quietly is `approved_ids`, and it fails CLOSED.
"""
import logging
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Set

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "LIST_SEPARATOR",
    "REASONS",
    "REASON_CHALLENGE",
    "REASON_FRAUD",
    "REASON_TAMPER",
    "REVIEW_COLUMNS",
    "ReviewStore",
    "TABLE",
    "get_review_store",
    "normalise",
    "reason_tokens",
    "reset_review_store",
    "to_row",
]

TABLE = "image_reviews"

# "; " and not "," -- the same separator every list column in this schema uses,
# for the same reason `intake_record` gives: a value can contain a comma and a
# comma-joined cell cannot be split back. Here the values are short labels that
# will very likely never contain either, which is not an argument for being
# inconsistent about it: `normalise` splits on the stripped separator exactly as
# `intake_record.normalise` does, and a screen that already knows how to read one
# list cell in this service can read this one.
LIST_SEPARATOR = "; "

# The two grounds that actually put a photograph on this queue today.
#
# They are constants rather than a CHECK constraint, and `open()` does not reject
# a ground it has not heard of: a script filing a batch for review under its own
# label is a reasonable thing to want, and refusing it would mean the photograph
# is simply never looked at. What the vocabulary buys is `counts()`, which
# reports a bucket per known ground in one query, and a shared spelling between
# the two gates that write here and the screen that reads them.
#
# **THE SPELLING IS NOT YET AGREED ACROSS THE CODEBASE AND SOMEBODY HAS TO SETTLE
# IT.** These two words are what the pipeline specification says -- 'challenge'
# and 'fraud', so that a photograph refused at the door and later flagged reads
# 'challenge; fraud'. The comment block above `image_reviews` in
# `scripts/postgres_init.sql` and the field documentation in
# `app/models/schemas.py` instead describe the cell as holding
# `challenge_released` and "the fraud kind", meaning the verdict word itself --
# 'fraud' or 'suspected'. Nothing breaks either way, because `open()` stores
# whatever it is handed and every filter matches whole tokens: what breaks is
# `counts()`, whose per-ground buckets are built FROM THIS TUPLE and would report
# zero against a queue full of rows spelled the other way. Aliases are
# deliberately not added here -- two spellings for one ground would count one
# photograph under both and hide the disagreement rather than force it -- so
# whichever wins, it wins in this tuple and the callers follow.
REASON_CHALLENGE = "challenge"
REASON_FRAUD = "fraud"
# The third ground: the tamper check read the photograph as something other than
# a camera pointed at the scene -- a photo of a screen, a screenshot, an edited
# stamp, an AI picture. Independent of the other two, and like a challenge it has
# no pair: the finding is about one photograph on its own. See
# `app/core/tamper_check.py`.
REASON_TAMPER = "tamper"
REASONS = (REASON_CHALLENGE, REASON_FRAUD, REASON_TAMPER)

# `note` is VARCHAR(1024), the same cap `image_intake_challenges.reason` carries,
# on the same grounds: a reviewer's sentence is a sentence, and a column that
# would hold a pasted email thread invites one.
MAX_NOTE_LENGTH = 1024

REVIEW_COLUMNS = [
    "image_id",
    "subject",
    "source_url",
    "dealer_id",
    "dh_id",
    "visit_date",
    # The grounds, semicolon-joined and widened rather than replaced. See the
    # module docstring -- this is the column the design turns on.
    "reason",
    # The pair the fraud check flagged, when there was one. CHAR(64) to match
    # `image_comparisons.comparison_id`, blank-padded on read, and EMPTY for
    # every photograph that arrived here by challenge -- which is the entire
    # reason this table is not a column on `image_approvals`.
    "comparison_id",
    # The front-door check behind a challenge, when there was one. CHAR(64) to
    # match `image_intake.intake_id`, and blank-padded the same way.
    "intake_id",
    # The place in the line, and the only thing `pending()` orders on.
    "opened_at",
    # NULL is STILL OPEN. Not 0. See the module docstring.
    "decision",
    "reviewer",
    "note",
    "decided_at",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two as
# exact whitespace-normalised strings, so an alignment change here is a failing
# test there and not a cosmetic edit.
#
# The three indexes are the three ways this table is read: `(decision, opened_at)`
# is the open queue in its wait order and also `approved_ids`, `(opened_at)` is
# the log read newest-first, and `(comparison_id)` is the join back from a
# verdict screen that has a pair and wants to know whether the photograph in it
# is under review.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  image_id       VARCHAR(128)   NOT NULL,
  subject        TEXT           NOT NULL DEFAULT '',
  source_url     TEXT           NOT NULL DEFAULT '',
  dealer_id      TEXT           NOT NULL DEFAULT '',
  dh_id          BIGINT         NULL,
  visit_date     TEXT           NOT NULL DEFAULT '',
  reason         TEXT           NOT NULL DEFAULT '',
  comparison_id  CHAR(64)       NOT NULL DEFAULT '',
  intake_id      CHAR(64)       NOT NULL DEFAULT '',
  opened_at      TIMESTAMP      NULL,
  decision       SMALLINT       NULL,
  reviewer       VARCHAR(64)    NOT NULL DEFAULT '',
  note           VARCHAR(1024)  NOT NULL DEFAULT '',
  decided_at     TIMESTAMP      NULL,
  PRIMARY KEY (image_id, subject)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_decision ON {TABLE} (decision, opened_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_opened_at ON {TABLE} (opened_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_comparison ON {TABLE} (comparison_id);"""

# The wait order, and the only order in which this queue is fair.
#
# `opened_at IS NULL` first is the house guard, the shape `IngestQueueStore` uses
# on `queued_at` and for the same reason: PostgreSQL already sorts NULLs last
# under a bare ASC, and writing the guard makes that a property of the statement
# rather than of the planner. `to_row` defaults `opened_at` to now, so a NULL
# should not exist -- but a NULL in this column would strand a photograph nobody
# can see is waiting, and that is worth two words of SQL.
#
# `image_id ASC` is the tiebreaker and it is not decoration. Timestamps here are
# '%Y-%m-%d %H:%M:%S' -- one-second resolution -- and a drain that opens a review
# on a run of flagged photographs puts several rows in the same second. Without a
# second key the order within that second differs between two reads of the same
# queue, and a reviewer working down a list that reshuffles under them loses
# their place.
_ORDER_OLDEST = "ORDER BY opened_at IS NULL, opened_at ASC, image_id ASC"

# Newest first, for every view that is not the queue. See `all()`.
_ORDER_RECENT = "ORDER BY opened_at IS NULL, opened_at DESC, image_id ASC"

# Putting a photograph on the queue, as one statement.
#
# **`reason` is deliberately NOT in the conflict SET.** The widening cannot be
# written as an `EXCLUDED`-based CASE that stays correct when the incoming reason
# is itself a list, so it is a separate idempotent UPDATE per ground -- see
# `_WIDEN_SQL` and `ReviewStore.open`. What this statement does on a conflict is
# fill in the two identifiers, and only fill them IN: a challenge open knows the
# `intake_id` and nothing about any pair, a fraud open knows the `comparison_id`
# and nothing about any front-door check, and whichever arrives second must not
# blank what the first recorded. That is the same CASE-on-blank shape
# `ingest_queue._INSERT_SQL` uses, with TRIM because both columns are CHAR(64)
# and a defaulted one arrives as sixty-four spaces rather than as ''.
#
# **`opened_at` is not in the SET either, and that is the queue's fairness.** A
# second ground arriving against a photograph that has been waiting since Tuesday
# must not send it to the back of the line: the wait IS the queue position, and
# the row has been waiting for an answer since the first ground was filed. Only
# `reopen()` moves this column, and it has its own argument for doing so.
#
# `WHERE ... decision IS NULL` is what protects a ruling. A conflict against a
# decided row updates nothing and returns nothing, and `open()` then reads the row
# back to hand the caller what is really there -- the same bargain
# `IngestQueueStore.enqueue` makes with a `running` row, and for the same reason:
# read-then-decide-then-write loses the race in the worst direction, by resetting
# a row somebody else is holding.
_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(REVIEW_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(REVIEW_COLUMNS))}) "
    "ON CONFLICT (image_id, subject) DO UPDATE SET "
    f"comparison_id = CASE WHEN TRIM(EXCLUDED.comparison_id) <> '' "
    f"THEN EXCLUDED.comparison_id ELSE {TABLE}.comparison_id END, "
    f"intake_id = CASE WHEN TRIM(EXCLUDED.intake_id) <> '' "
    f"THEN EXCLUDED.intake_id ELSE {TABLE}.intake_id END, "
    f"source_url = CASE WHEN EXCLUDED.source_url <> '' THEN EXCLUDED.source_url ELSE {TABLE}.source_url END, "
    f"dealer_id = CASE WHEN EXCLUDED.dealer_id <> '' THEN EXCLUDED.dealer_id ELSE {TABLE}.dealer_id END, "
    f"dh_id = COALESCE(EXCLUDED.dh_id, {TABLE}.dh_id), "
    f"visit_date = CASE WHEN EXCLUDED.visit_date <> '' THEN EXCLUDED.visit_date ELSE {TABLE}.visit_date END "
    f"WHERE {TABLE}.decision IS NULL "
    "RETURNING *"
)

# One ground folded into the list, idempotently.
#
# The membership test wraps both sides in the separator -- '; challenge; fraud; '
# against '%; fraud; %' -- so a ground already present matches as a whole token
# and is not appended twice, and 'fraud' does not match inside some future
# 'fraud_repeat'. The pattern is built in Python and passed as a parameter rather
# than written into the SQL, because psycopg does %-interpolation on the
# statement and a literal % in it would have to be doubled; a parameter has no
# such trap and reads better besides.
#
# Guarded on `decision IS NULL`: a ground arriving for a photograph head office
# has already ruled on changes nothing, exactly as `_INSERT_SQL` refuses to
# reopen it. The new finding is not lost -- it is in `image_comparisons` where
# gate 3 wrote it -- and `reopen()` is how it gets in front of a person.
_WIDEN_SQL = (
    f"UPDATE {TABLE} SET reason = CASE "
    f"WHEN {TABLE}.reason = '' THEN %s "
    f"WHEN ('{LIST_SEPARATOR}' || {TABLE}.reason || '{LIST_SEPARATOR}') LIKE %s "
    f"THEN {TABLE}.reason "
    f"ELSE {TABLE}.reason || '{LIST_SEPARATOR}' || %s END "
    "WHERE image_id = %s AND subject = %s AND decision IS NULL"
)

# The same whole-token membership test, for a WHERE rather than a SET.
_REASON_MATCH_SQL = (
    f"('{LIST_SEPARATOR}' || {TABLE}.reason || '{LIST_SEPARATOR}') LIKE %s"
)


def _text(value: Any, limit: Optional[int] = None) -> str:
    """A column's text as one whitespace-normalised string, never None.

    The strip is not cosmetic. `comparison_id` and `intake_id` are CHAR(64) and
    PostgreSQL blank-pads CHAR on read, so a row with no pair behind it comes
    back as sixty-four spaces rather than as ''. Untrimmed,
    `if row["comparison_id"]:` is True for every challenged photograph -- the
    exact case this table exists for -- and the caller goes looking in
    `image_comparisons` for a pair filed under a key of whitespace.
    `ingest_queue._text` carries the same note about `intake_id`.
    """
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    """A three-state decision as 1, 0 or None.

    None where nobody has ruled, which is a different fact from 0 -- head office
    upholding the flag -- and is the whole open queue. An empty string is treated
    as "did not say" for the reason `ingest_queue._as_smallint` gives: the two
    spellings of silence arrive from different callers, a JSON null from an API
    body and a '' from a form, and neither of them means rejected.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    text = str(value).strip().lower()
    if not text:
        return None
    return 1 if text in ("1", "true", "yes", "t") else 0


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d 00:00:00")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _now() -> str:
    """Local time, in the one rendering every timestamp this service writes.

    `datetime.now()` and never `utcnow()`: every other column in this schema
    holds local time, and one UTC column among them would make a review look as
    though it had been decided five and a half hours before the photograph it
    rules on was ever flagged.
    """
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def reason_tokens(value: Any) -> List[str]:
    """One reason cell, or whatever a caller passed, as a list of clean grounds.

    Accepts the joined cell, a list, or a bare string, because all three reach
    this module: the column holds the first, an endpoint filing two grounds at
    once passes the second, and both gates pass the third.

    Lowercased, because the dedup in `_WIDEN_SQL` is a string match and 'Fraud'
    beside 'fraud' would sit in the list twice and be counted twice by
    `counts()`. Semicolons are stripped out of each token rather than escaped:
    the separator cannot survive inside a value, and a ground carrying one would
    split into two grounds nobody filed. Order is the order the grounds arrived
    in, with duplicates dropped -- 'challenge; fraud' then reads as the history it
    is, refused at the door and afterwards flagged.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        raw: List[str] = []
        for one in value:
            raw.extend(reason_tokens(one))
    else:
        raw = str(value).split(LIST_SEPARATOR.strip())
    out: List[str] = []
    for part in raw:
        token = _text(part).replace(";", "").strip().lower()
        if token and token not in out:
            out.append(token)
    return out


def _reason_cell(value: Any) -> str:
    """The grounds as the column stores them: cleaned, deduped, '; '-joined."""
    return LIST_SEPARATOR.join(reason_tokens(value))


def _reason_pattern(token: str) -> str:
    """The whole-token LIKE pattern for one ground. See `_WIDEN_SQL`."""
    return f"%{LIST_SEPARATOR}{token}{LIST_SEPARATOR}%"


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    """One review in the shape the columns want.

    `opened_at` defaults to now, for the reason `ingest_queue.to_row` defaults
    `queued_at`: a queue row with no entry time cannot be ordered, so it cannot
    be fairly worked, so it is worse than a row carrying an approximate one.

    `decided_at` does NOT default to now, and that is the difference between this
    table and `image_approvals`. There, a row exists only because somebody
    pressed a button, so stamping the decision time on write is right. Here the
    row exists from the moment the photograph joins the queue and is undecided
    for as long as it waits, so a defaulted `decided_at` would say every waiting
    photograph had been ruled on. The one guard is the mirror of
    `intake_challenge.to_row`'s: a record that carries a decision but no
    timestamp gets one stamped now, because a decision with no time against it is
    a hole in the only audit trail this queue has.
    """
    decision = _as_smallint(record.get("decision"))
    decided_at = _as_timestamp(record.get("decided_at"))
    if decision is not None and not decided_at:
        decided_at = _now()
    return {
        "image_id": _text(record.get("image_id"), 128),
        "subject": _text(record.get("subject")),
        "source_url": _text(record.get("source_url")),
        "dealer_id": _text(record.get("dealer_id")),
        "dh_id": record.get("dh_id") or None,
        "visit_date": _text(record.get("visit_date")),
        "reason": _reason_cell(record.get("reason")),
        "comparison_id": _text(record.get("comparison_id"), 64),
        "intake_id": _text(record.get("intake_id"), 64),
        "opened_at": _as_timestamp(record.get("opened_at")) or _now(),
        "decision": decision,
        # Unverified, like `challenger` on a challenge. See the module docstring.
        "reviewer": _text(record.get("reviewer"), 64),
        "note": _text(record.get("note"), MAX_NOTE_LENGTH),
        "decided_at": decided_at,
    }


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored review in the shape the API hands out.

    `reason` comes back BOTH ways on purpose, and the duplication is deliberate
    rather than sloppy. The DDL column is singular and holds the joined cell, so
    `reason` keeps that name and that value -- a screen or a log line wanting to
    print the grounds as written has them. `reasons` is the same fact split,
    because the grounds are a list and a screen showing them as chips has to
    iterate. `intake_record.normalise` hands its list column back split for the
    same reason; the only difference here is that the column's own name was fixed
    by the DDL before the value became a list.

    `decision` comes back True / False / None rather than 1 / 0 / NULL, and the
    None must survive: a caller filtering the queue asks for `decision is None`,
    and any layer that coerced it to False would report every waiting photograph
    as rejected by head office.

    `comparison_id` and `intake_id` are stripped, because both are CHAR(64) and
    Postgres blank-pads them; an empty one is handed back as '' and not as
    sixty-four spaces, so `if not review["comparison_id"]` means what it says.
    """
    decision = _as_smallint(row.get("decision"))
    cell = _reason_cell(row.get("reason"))
    return {
        "image_id": _text(row.get("image_id"), 128),
        "subject": _text(row.get("subject")),
        "source_url": _text(row.get("source_url")),
        "dealer_id": _text(row.get("dealer_id")),
        "dh_id": row.get("dh_id") or None,
        "visit_date": _text(row.get("visit_date")),
        "reason": cell,
        "reasons": reason_tokens(cell),
        "comparison_id": _text(row.get("comparison_id"), 64),
        "intake_id": _text(row.get("intake_id"), 64),
        "opened_at": _as_timestamp(row.get("opened_at")),
        "decision": None if decision is None else bool(decision),
        "reviewer": _text(row.get("reviewer"), 64) or None,
        "note": _text(row.get("note"), MAX_NOTE_LENGTH) or None,
        "decided_at": _as_timestamp(row.get("decided_at")),
    }


class ReviewStore:
    """Gate 4 queue, keyed by photograph and filing subject."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        # Existing asset-wide rows migrate to the empty subject without deletion.
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        from app.core.submission_verdict import ensure_subject_key
        ensure_subject_key(self._db, TABLE, (
            ("source_url", "TEXT NOT NULL DEFAULT ''"),
            ("dealer_id", "TEXT NOT NULL DEFAULT ''"),
            ("dh_id", "BIGINT NULL"),
            ("visit_date", "TEXT NOT NULL DEFAULT ''"),
        ))
        return self._db

    # --- writing --------------------------------------------------------------

    def open(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Put a filing on the head office queue. One row per photograph and subject.

        Opening twice is one row, and the two conflict rules are the interesting
        part of this module:

        **Already open** -- `opened_at` stays exactly where it is and the reason
        is WIDENED. The queue position is the wait, and a second ground arriving
        against a photograph that has been sitting here since Tuesday must not
        send it to the back of the line. Opening with 'fraud' a row already open
        for 'challenge' leaves 'challenge; fraud'; opening with a ground already
        in the cell changes nothing at all.

        **Already decided** -- nothing is written, the decision stands, and the
        existing row comes back. A fresh fraud finding does not reopen a
        photograph head office has ruled on: gate 3 re-runs every time a new
        neighbour lands in the corpus, so an `open()` that reopened would put an
        approved photograph back in front of a reviewer for ever. `reopen()` is
        the explicit undo, and it is explicit on purpose.

        Three statements in the ordinary one-ground case -- the insert, one
        idempotent widen, and the read-back -- rather than one clever one. The
        insert cannot carry the widening in its `ON CONFLICT` clause and stay
        correct for a caller filing two grounds at once, and a race between two
        opens can at worst be observed mid-widening, with one ground recorded and
        the second a moment behind. That is a partial fact and not a wrong one;
        an overwritten ground would have been a wrong one.

        The widen is a no-op on a freshly inserted row, because the VALUES
        already carried the whole joined cell and every token then matches the
        membership test. It is run unconditionally rather than only on the
        conflict path because the two cases are indistinguishable from a
        `RETURNING *` without resorting to the `xmax = 0` trick, and an extra
        idempotent UPDATE is a better price than a clever one.

        Raises `ValueError` without an `image_id`, because the key IS the
        photograph and a queue row naming none is a row no reviewer can ever act
        on. A blank reason is allowed and is NOT an error: a photograph in front
        of head office with no stated ground is a poor row, and no row at all is
        a flagged photograph nobody will ever look at.
        """
        row = to_row(record)
        if not row["image_id"]:
            raise ValueError("A review needs an image_id")
        # A fresh row starts undecided whatever the caller passed. Filing a
        # decision is `decide`, which requires a note; letting `open` carry one
        # in would be a way to tick a photograph through with no sentence against
        # it, which is the one thing this queue is here to prevent.
        row["decision"] = None
        row["decided_at"] = None
        row["reviewer"] = ""
        row["note"] = ""
        inserted = self.db.select(
            _INSERT_SQL, [row[column] for column in REVIEW_COLUMNS]
        )
        if not inserted:
            # The conflict target was a decided row, so `WHERE decision IS NULL`
            # matched nothing. Hand back what is really there rather than what
            # was asked for.
            existing = self.get(row["image_id"], row["subject"])
            if existing is not None:
                return existing
            # Should be unreachable: the insert either inserted or conflicted with
            # a row that is still there. If it happens the row was deleted between
            # the two statements, and saying so beats returning a fabricated one.
            logger.warning(
                "Review row for %s vanished between the insert and the read-back",
                row["image_id"],
            )
            return normalise(row)
        for token in reason_tokens(row["reason"]):
            self.db.execute(
                _WIDEN_SQL, (token, _reason_pattern(token), token, row["image_id"], row["subject"])
            )
        found = self.get(row["image_id"], row["subject"])
        return found if found is not None else normalise(row)

    def decide(
        self,
        image_id: str,
        *,
        approved: Any,
        subject: str = "",
        reviewer: str = "",
        note: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Head office rules on a waiting photograph. Approved, or the flag upheld.

        **Returns None when there is no OPEN row**, and creates nothing. A
        decision cannot exist without something to decide: a row written straight
        into a decision would be a photograph cleared for gate 5 with no record of
        what it was ever accused of, which is the fact the queue row carries. None
        therefore covers two cases and both read the same way to a caller -- the
        photograph was never queued, or it has already been ruled on -- and the
        second is why deciding twice does not overwrite. Reversing a ruling is
        `reopen()` and then `decide()` again, so that the reversal is something
        somebody asked for.

        **A blank `note` is a ValueError.** This row is the only record anywhere of
        why a flagged photograph was let through -- there is no history table
        beside it, and `image_approvals` holds a different fact about a different
        key -- and a tick with no sentence cannot tell the next reviewer, or the
        next re-fit of the intake rules, anything at all. It is also the only
        control on an unauthenticated queue: the name against a decision is
        whatever the caller sent, so the sentence is what makes the decision
        auditable.

        **`approved` must be a tick or a cross.** Silence is a ValueError rather
        than a NULL, because a NULL in this column is the queue itself: writing
        one here would mean "decided to leave it undecided", which is not a thing
        and would be indistinguishable from never having been touched.

        `decided_at` is stamped from this process's local clock, like every other
        timestamp this service writes.
        """
        key = _text(image_id, 128)
        if not key:
            return None
        sentence = _text(note, MAX_NOTE_LENGTH)
        if not sentence:
            raise ValueError(
                "A head office decision needs a note saying why; see ReviewStore.decide"
            )
        flag = _as_smallint(approved)
        if flag is None:
            raise ValueError("A head office decision is a tick or a cross, not silence")
        database = self.db
        self._ensure_stage_jobs(database)
        with database.transaction() as cursor:
            cursor.execute(
                f"UPDATE {TABLE} SET decision = %s, reviewer = %s, note = %s, decided_at = %s "
                "WHERE image_id = %s AND subject = %s AND decision IS NULL RETURNING *",
                (flag, _text(reviewer, 64), sentence, _now(), key, _text(subject)),
            )
            decided = cursor.fetchone()
            if not decided:
                return None
            self._queue_stage(cursor, decided)
        return normalise(decided)

    def reopen(self, image_id: str, *, reason: Any = "", subject: str = "") -> Optional[Dict[str, Any]]:
        """Take a decision off and put the photograph back on the queue.

        The explicit undo `open()` refuses to perform. For the cases a person asks
        for by hand: a tick pressed on the wrong row, a photograph approved before
        a later visit turned up that changes what the first one looked like, an
        upheld flag somebody wants a second opinion on.

        **Returns None when there is no DECIDED row.** No row at all, or a row
        that is already open -- and the second is not an oversight. A photograph
        already waiting is already where a reopen would put it, and touching it
        would reset `opened_at` and send a row queued since Tuesday to the back of
        the line for nothing. None reads as "there is no decision here to undo",
        which is true in both cases.

        **`opened_at` MOVES to now, and this is the one method that moves it.** The
        earlier wait ended when head office ruled; a reopen starts a new one.
        Keeping the original would leave a photograph decided in March and
        reopened in September sitting permanently at the head of a queue ordered
        by how long somebody has been waiting for an answer they have in fact
        already had, in front of photographs still waiting for a first one. That
        is the opposite trade from `IngestQueueStore.release_stale`, which keeps
        `queued_at` precisely because its row never got an answer at all.

        **`reviewer`, `note` and `decided_at` are deliberately LEFT ALONE.** Only
        `decision` is undone, because only the decision is what a reopen undoes.
        The sentence somebody wrote and the moment they wrote it are the sole
        record that a ruling ever happened here, and this table has no history
        beside it, so clearing them to tidy the row would destroy the only
        evidence of the thing being reversed. A row with a NULL `decision` and a
        populated `decided_at` reads correctly: somebody ruled at that moment and
        the ruling has since been taken off. `intake_challenge.release` keeps
        `released_at` through a withdrawal on exactly this argument.

        A `reason` may be passed and is widened into the existing grounds the same
        way `open()` widens them, so "a second visit turned up" can be filed as
        its own ground rather than replacing what the photograph was queued for in
        the first place.
        """
        key = _text(image_id, 128)
        if not key:
            return None
        database = self.db
        self._ensure_stage_jobs(database)
        with database.transaction() as cursor:
            cursor.execute(
                f"UPDATE {TABLE} SET decision = NULL, opened_at = %s "
                "WHERE image_id = %s AND subject = %s AND decision IS NOT NULL RETURNING *",
                (_now(), key, _text(subject)),
            )
            reopened = cursor.fetchone()
            if not reopened:
                return None
            for token in reason_tokens(reason):
                cursor.execute(_WIDEN_SQL, (token, _reason_pattern(token), token, key, _text(subject)))
            self._queue_stage(cursor, reopened)
        return self.get(key, subject)

    @staticmethod
    def _ensure_stage_jobs(database):
        from app.core.job_store import JobStore
        JobStore(database).db

    @staticmethod
    def _queue_stage(cursor, review):
        # Each decision/reversal owns a distinct event. A running older stage
        # job cannot suppress the new reconciliation through pending uniqueness.
        import json
        from uuid import uuid4
        cursor.execute(
            "INSERT INTO pipeline_jobs (step, subject, image_id, dh_id, source_url, dealer_id, meta, queued_at) "
            "VALUES ('stage', %s, %s, %s, %s, %s, %s, %s)",
            ("review:" + uuid4().hex, review["image_id"], review.get("dh_id"),
             review.get("source_url") or "", review.get("dealer_id") or "",
             json.dumps({"released_by": "review", "review_subject": review.get("subject") or "",
                         "visit_date": review.get("visit_date") or ""}), _now()),
        )

    def clear(self) -> int:
        """Empty the queue entirely, decided rows and all. Tests and resets.

        Counted first so the caller learns how much was thrown away. The count and
        the delete are two statements and a row opened between them is deleted
        without being counted; the number is a report and not a guarantee, the
        same bargain `IngestQueueStore.clear` makes.
        """
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ----------------------------------------------------------

    def get(self, image_id: str, subject: str = "") -> Optional[Dict[str, Any]]:
        key = _text(image_id, 128)
        if not key:
            return None
        row = self.db.select_one(f"SELECT * FROM {TABLE} WHERE image_id = %s AND subject = %s", (key, _text(subject)))
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many photographs at once -- one query, not one per row.

        What every joined screen needs: a page of uploads, each carrying whatever
        the head office queue currently says about it, without a round trip per
        row. Keyed by `image_id` on the way out so the caller can join it back to
        the page it already has, and a photograph with no review row is simply
        absent -- the honest answer, there being no row rather than a row saying
        nothing.

        `app/core/workflow_build.py` exists because a screen doing this kind of
        join in the browser kept mixing rows from different photographs into one
        plausible run; this is the shape that lets the join happen server-side
        against a page the caller already holds.
        """
        wanted = [key for key in {_text(one, 128) for one in image_ids} if key]
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE subject = '' AND image_id IN ({placeholders})", wanted
        )
        return {_text(row.get("image_id"), 128): normalise(row) for row in rows}

    def for_filings(self, image_ids: Iterable[str]) -> List[Dict[str, Any]]:
        """All scoped reviews for a batch; callers must resolve filing provenance."""
        wanted = sorted({_text(key, 128) for key in image_ids if _text(key, 128)})
        if not wanted:
            return []
        slots = ", ".join(["%s"] * len(wanted))
        return [normalise(row) for row in self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({slots})", wanted)]

    def pending(
        self,
        limit: Optional[int] = 50,
        offset: int = 0,
        reason: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """The queue this table exists for: undecided rows, OLDEST FIRST.

        Oldest first because somebody is waiting, and has been waiting longest for
        the row at the top. This is the opposite order from almost every other
        listing in this service -- a verdict log is read newest-first because the
        row anybody wants is the one that just happened -- and the difference is
        the difference between a log and a worklist. `IngestQueueStore.all`
        settles the same disagreement the same way.

        `decision IS NULL` and not `decision = 0`: the open queue is the NULLs,
        and a filter that read the three-state column as a boolean would return
        the photographs head office has already closed.

        The `reason` filter is applied in the database, matching one whole ground
        inside the joined cell -- see `_WIDEN_SQL` for why the pattern is wrapped
        in separators. Filtering in the caller instead would be the bug
        `ComparisonRecordStore.all` records: a page of fifty rows with three
        challenge-grounded ones in it is not a page of three, and paging over the
        difference silently skips work.
        """
        clauses = ["decision IS NULL"]
        params: List[Any] = []
        self._add_reason(clauses, params, reason)
        sql = f"SELECT * FROM {TABLE} WHERE {' AND '.join(clauses)} {_ORDER_OLDEST}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [max(0, int(limit)), max(0, int(offset))]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(max(0, int(offset)))
        return [normalise(row) for row in self.db.select(sql, params)]

    def all(
        self,
        limit: Optional[int] = 50,
        offset: int = 0,
        reason: Optional[str] = None,
        decided: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """A page of the queue, decided rows included.

        **The order depends on what was asked for, deliberately.** Asked for the
        undecided rows (`decided=False`) this returns the wait order, oldest
        first, exactly what `pending()` returns and in the sequence a reviewer
        will work them -- a screen showing the queue shows the queue rather than a
        differently sorted list of the same rows. Asked for anything else, or for
        everything, it returns newest first, because a decided row is a log entry
        and the log entry anybody is looking for is the one that just happened.
        `IngestQueueStore.all` splits on the same argument.

        **`decided` asks whether a decision EXISTS, not what it was.** True is
        `decision IS NOT NULL` and False is `decision IS NULL`, so it separates
        the queue from the log and does not silently pick a side between approved
        and rejected. A screen wanting only the ticks reads `decision` off the
        page it already has, or asks `counts()` for the totals; a two-valued
        filter over a three-state column would have had to guess which of "not
        approved" and "not decided" the caller meant, and those are the two facts
        this whole column exists to keep apart.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if decided is not None:
            clauses.append("decision IS NOT NULL" if decided else "decision IS NULL")
        self._add_reason(clauses, params, reason)
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        order = _ORDER_OLDEST if decided is False else _ORDER_RECENT
        sql = f"SELECT * FROM {TABLE} {where}{order}"
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [max(0, int(limit)), max(0, int(offset))]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(max(0, int(offset)))
        return [normalise(row) for row in self.db.select(sql, params)]

    @staticmethod
    def _add_reason(
        clauses: List[str], params: List[Any], reason: Optional[str]
    ) -> None:
        """The ground filter shared by `pending` and `all`, so the two cannot disagree.

        Matches ONE whole ground inside the joined cell, and every ground given if
        several are: a caller asking for 'challenge; fraud' wants the photographs
        carrying both, which is the case a reviewer most wants to see first.

        A reason that leaves nothing at all after `reason_tokens` narrows to
        nothing rather than being dropped -- a filter the database could not
        honour must return an empty page and not the whole table as though it had
        been honoured, which is the rule `IngestQueueStore.all` applies to a state
        that cannot exist.
        """
        if reason is None:
            return
        tokens = reason_tokens(reason)
        if not tokens:
            clauses.append("1 = 0")
            return
        for token in tokens:
            clauses.append(_REASON_MATCH_SQL)
            params.append(_reason_pattern(token))

    def counts(self) -> Dict[str, Any]:
        """Every number the head office header wants, in ONE query.

        `open` / `approved` / `rejected` plus the total, and a per-ground bucket
        for each known reason carrying both its open count and its total. One
        statement with `COUNT(*) FILTER` rather than eight `SELECT COUNT(*)`s,
        because this is a header and it is asked for on every page load -- the
        same argument `ComparisonRecordStore.verdict_mix` and
        `IngestQueueStore.counts` both make for grouping in the database rather
        than tallying in Python.

        `total` is not the sum of the first three and is carried for that reason:
        a `decision` holding something other than NULL, 1 or 0 should be
        impossible -- `_as_smallint` corrects on the way in -- but a hand-written
        UPDATE could leave one, and buckets that quietly did not add up to the
        table would be the only sign of it.

        The per-ground buckets do NOT add up to the totals either, and that is the
        point of the list column: a photograph refused at the door, argued in, and
        then flagged carries both grounds and is counted under both. No
        `total_reasons` is reported for exactly that reason -- it would be a
        number with no meaning.

        The aliases are indexed rather than named after the grounds so that a
        ground carrying a character SQL would not accept as an identifier cannot
        break the statement. `REASONS` is a fixed vocabulary today, but `open()`
        accepts a label it has never heard of and somebody will one day add one
        here.
        """
        selects = [
            "COUNT(*) AS n_total",
            "COUNT(*) FILTER (WHERE decision IS NULL) AS n_open",
            "COUNT(*) FILTER (WHERE decision = 1) AS n_approved",
            "COUNT(*) FILTER (WHERE decision = 0) AS n_rejected",
        ]
        params: List[Any] = []
        for index, ground in enumerate(REASONS):
            selects.append(
                f"COUNT(*) FILTER (WHERE {_REASON_MATCH_SQL}) AS r{index}_total"
            )
            params.append(_reason_pattern(ground))
            selects.append(
                f"COUNT(*) FILTER (WHERE decision IS NULL AND {_REASON_MATCH_SQL}) "
                f"AS r{index}_open"
            )
            params.append(_reason_pattern(ground))
        row = (
            self.db.select_one("SELECT " + ", ".join(selects) + f" FROM {TABLE}", params)
            or {}
        )

        def _count(key: str) -> int:
            try:
                return max(0, int(row.get(key) or 0))
            except (TypeError, ValueError):
                return 0

        counted: Dict[str, Any] = {
            "open": _count("n_open"),
            "approved": _count("n_approved"),
            "rejected": _count("n_rejected"),
            "total": _count("n_total"),
        }
        counted["reasons"] = {
            ground: {
                "open": _count(f"r{index}_open"),
                "total": _count(f"r{index}_total"),
            }
            for index, ground in enumerate(REASONS)
        }
        return counted

    def depth(self) -> int:
        """How many photographs are waiting on a person. The number a health check wants.

        Not "how many rows": decided rows accumulate for ever and a queue reported
        by its row count would look permanently backed up. A depth that climbs and
        does not fall is the shape of a queue nobody is working, which is the thing
        this number exists to make visible -- and unlike the ingest queue, the
        worker here is a human being and there is no `release_stale` that can
        unwedge it.
        """
        return int(
            self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE decision IS NULL", (), 0)
        )

    def oldest(self) -> Optional[str]:
        """When the longest-waiting photograph was queued, or None if none is.

        The other half of `depth()`, and the more useful half: a depth of forty is
        fine if the oldest of them arrived this morning and is a broken process if
        it arrived in July. Read with `select_one` rather than `scalar` on purpose,
        the reason `IngestQueueStore.oldest` gives -- `scalar` returns its default
        for a NULL, so it could not tell an empty queue from one whose oldest row
        has no timestamp, and those are different faults.
        """
        row = self.db.select_one(
            f"SELECT opened_at FROM {TABLE} WHERE decision IS NULL "
            f"{_ORDER_OLDEST} LIMIT 1"
        )
        if row is None:
            return None
        return _as_timestamp(row.get("opened_at"))

    def approved_ids(self, limit: Optional[int] = None) -> Set[str]:
        """Every photograph head office has approved.

        **This is on the gate 5 admission path.** `app/core/floor_stage_source.py`
        reads it to admit a photograph to a stage reading -- its rule is "nothing
        said fraud OR a reviewer approved it" -- so it is called once per run and
        has to stay cheap. It is one indexed scan of `image_reviews_idx_decision`
        returning nothing but the keys, and the answer is small: a tick is the
        exception and this is the set of them.

        A set and not a list, because that is how the caller uses it -- membership
        of every candidate, not a page to show anybody.

        **It fails CLOSED, and that is the opposite of the fraud and disapproval
        reads beside it in `floor_stage_source`.** This set only ever LIFTS a
        veto, so an unreadable table returning empty leaves the veto standing and
        a flagged photograph stays out of the readings. Failing open here would
        admit exactly the photographs a person has not yet cleared, which is the
        one outcome nobody could see in the output. `_approved_images` carries the
        same argument for the same reason.

        `limit` is a safety valve for a caller that wants to bound the read, and is
        None by default: the whole point of the set is that it is complete, and a
        truncated one silently stops admitting somebody's approval. If it is ever
        passed on the gate 5 path, the order is newest approval first, so what
        gets dropped is the oldest -- which is still wrong, just wrong
        predictably.
        """
        from app.core.record_db import RecordDatabaseError

        sql = f"SELECT image_id FROM {TABLE} WHERE decision = 1 AND subject = ''"
        params: List[Any] = []
        if limit is not None:
            sql += " ORDER BY decided_at IS NULL, decided_at DESC, image_id ASC LIMIT %s"
            params.append(max(0, int(limit)))
        try:
            rows = self.db.select(sql, params)
        except RecordDatabaseError as exc:
            logger.warning(
                "Head office approvals could not be read, so none are admitted to "
                "stage detection: %s",
                exc,
            )
            return set()
        found = {_text(row.get("image_id"), 128) for row in rows}
        return {image_id for image_id in found if image_id}

    def count(self, decided: Optional[bool] = None) -> int:
        """Rows in the table, or rows on one side of the decision.

        The shape every store here has. `decided` asks whether a decision exists
        and not what it was, exactly as it does on `all()`; the per-outcome
        numbers come from `counts()`, which gets all of them in one statement
        rather than three.
        """
        if decided is None:
            return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        clause = "decision IS NOT NULL" if decided else "decision IS NULL"
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE {clause}", (), 0))


_reviews: Optional[ReviewStore] = None


def get_review_store() -> ReviewStore:
    global _reviews
    if _reviews is None:
        _reviews = ReviewStore()
    return _reviews


def reset_review_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _reviews
    _reviews = None
