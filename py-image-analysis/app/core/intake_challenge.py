"""A field executive's objection to an intake refusal -- and the release it now buys.

`image_intake` holds what the *front door* concluded: the verdict, the rules
tripped, the model's seven answers and the free local measurements. Nothing in
that row was decided by a person. The intake gate is the one decision in this
service with no human anywhere in it -- a photograph is refused in about six
hundred microseconds of arithmetic and a third of a cent of model time
($0.000776 an image, measured), and the only party who was actually at the site
never gets a say.

This table is that say. One row per refusal a field executive disputes, carrying
the sentence they wrote about why the machine is wrong.

**It now lets the photograph through, and the verdict still stands.** This is a
reversal of the policy this module used to argue for at length, so it is worth
saying plainly rather than leaving to be inferred from the columns. The original
rule was that a challenge recorded a disagreement beside the verdict and did
nothing else: the refusal held, and what the objection bought was a queue to
re-fit the rules from. The refusal holding turned out to be the wrong half to
keep absolute. A photograph refused at the door is a site visit that never got
compared to anything, so a gate that is wrong about it does not merely annoy
somebody -- it silently drops the one comparison that visit existed to produce,
and the person best placed to know the gate was wrong is the one standing at the
plot. So an objection now releases the photograph into `image_ingest_queue`,
where the single sequential worker embeds and probes it off the back of the
ingest request instead of inside it.

**What has not changed is the verdict.** It is never overwritten. It stays
exactly as the gate reached it, in `image_intake`, because that row is the
evidence `scripts/refit_intake_framing.py` reads and a log of what people wanted
is worth nothing. Editing the finding to match the objection would destroy the
only record that the rules got this case wrong, which is the whole reason
anybody wanted the objection written down in the first place.

**So the release is a second fact recorded beside the first -- two columns, not
an edit.** `released` and `released_at` answer a different question from
`challenged` and `reason`. The pair reads: *somebody says this was wrong*, and
*it went through regardless*. Keeping them separable is deliberate. A withdrawn
objection has to stop releasing without rewriting history, and a release folded
into the verdict could not be undone at all. It also lets the two disagree
honestly: an objection with `released` NULL is one nobody has acted on yet, and
`released = 0` is one somebody looked at and declined to put through, which is a
third state and a different fact again.

**A release spends money the front door had declined to spend.** A full ingest is
$0.002828 an image against the intake check's $0.000776, and the gate only pays
for itself above about 27% refusal -- so every release hands back roughly a third
of a cent of the gate's saving. That is a fine trade for a comparison that would
otherwise never happen at all, and it is a reason the release is a recorded
decision with a name against it rather than something that happens implicitly
whenever anybody complains.

**The release does not re-run the gate.** The worker draining the queue calls
`ingest_image(..., with_intake=False)`, and it has to: the photograph is still
new to the corpus at that point, so a second pass through the door would refuse
the very image the field executive just won an argument about, and then mark the
queue row done with nothing embedded. The refusal in `image_intake` is the reason
the flag has to be carried through, not a thing to be re-litigated.

**The asymmetry with `image_approvals` is the point.** An approval is head office
clearing a flag raised about somebody else's photograph. A challenge is the field
executive objecting to a refusal of their own. `verdict_model.FLAG_RULES` already
encodes that asymmetry -- the reference photograph is never on trial, and a
person cannot clear a flag about themselves -- so the two decisions are two
tables and never one with a `role` column. The release sharpens the asymmetry
rather than softening it: the objector's own word is now enough to spend the
ingest, and the audit trail is the only thing that keeps that safe.

**Keyed on `intake_id`**, the same hash `intake_record.intake_id` computes, so the
join back is a primary-key lookup. One check, one challenge; a second objection to
the same check replaces the first rather than stacking.

`challenged` is nullable and three-state for the reason every decision column
here is: NULL means nobody has said anything, which is not `False`. A row exists
only once somebody objects -- "unchallenged" is the absence of a row. `released`
is three-state for the same reason and reads the same way.

**`challenger` is a name, not an identity.** This service has no authentication
and does not pretend to: the field is whatever the caller sent, exactly like
`reviewer` on an approval. It is a record of who said they did this, useful only
as far as the caller is trusted. That was a small point when an objection only
wrote a sentence into a queue; now that it also spends $0.002828 and puts a
refused photograph into the corpus, it is worth knowing that the name against
the spend is unverified.
"""
import logging
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CHALLENGE_COLUMNS",
    "CREATE_TABLE_SQL",
    "IntakeChallengeStore",
    "TABLE",
    "get_intake_challenge_store",
    "reset_intake_challenge_store",
]

TABLE = "image_intake_challenges"

# `released` and `released_at` sit between `reason` and `decided_at` rather than
# on the end, so this list matches the column order in the DDL below and in
# `scripts/postgres_init.sql`, which tests/test_record_db.py compares as exact
# whitespace-normalised strings. The physical order on an already-deployed table
# is different -- ALTER appends -- and that matters to nothing here, because
# every statement in this module names its columns.
CHALLENGE_COLUMNS = [
    "intake_id", "challenged", "challenger", "reason", "released", "released_at", "decided_at",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  intake_id   CHAR(64)       NOT NULL,
  challenged  SMALLINT       NULL,
  challenger  VARCHAR(64)    NOT NULL DEFAULT '',
  reason      VARCHAR(1024)  NOT NULL DEFAULT '',
  released    SMALLINT       NULL,
  released_at TIMESTAMP      NULL,
  decided_at  TIMESTAMP      NULL,
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_challenged ON {TABLE} (challenged);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_released ON {TABLE} (released);"""

# The two columns a repeat objection must not be allowed to blank.
#
# `CHALLENGE_COLUMNS[1:]` drives the `ON CONFLICT DO UPDATE SET` clause, so
# widening the column list widened the update with it -- and `put()` is the
# OBJECTION door, which takes no view at all on the release. A field executive
# rewording their sentence hands `to_row` a record with no `released` key in it,
# `to_row` faithfully turns that into NULL, and a plain
# `released = EXCLUDED.released` would then quietly un-record a release that has
# already happened: the queue row exists, the worker has very likely already
# embedded the photograph, and the table would be left saying nobody ever let it
# through.
#
# So these two update through a COALESCE and the rest do not. Silence keeps
# whatever is stored; an explicit value still wins, which is what makes
# `put({"released": False})` work for a caller that really means it. The one
# thing this shape cannot do is put a release back to NULL, and that is the right
# way round: "nobody ever decided" is not a state you get back to once somebody
# has, and withdrawing the objection with `delete` is how a row returns to
# saying nothing at all.
_COALESCE_ON_CONFLICT = ("released", "released_at")


def _update_clause(column: str) -> str:
    if column in _COALESCE_ON_CONFLICT:
        return f"{column} = COALESCE(EXCLUDED.{column}, {TABLE}.{column})"
    return f"{column} = EXCLUDED.{column}"


_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(CHALLENGE_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(CHALLENGE_COLUMNS))}) "
    f"ON CONFLICT (intake_id) DO UPDATE SET "
    + ", ".join(_update_clause(column) for column in CHALLENGE_COLUMNS[1:])
)


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = " ".join(str(value).split()).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    """Objected, withdrawn, or nobody having said anything."""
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


def to_row(record: Dict[str, Any]) -> Dict[str, Any]:
    released = _as_smallint(record.get("released"))
    released_at = _as_timestamp(record.get("released_at"))
    if released == 1 and not released_at:
        # A row saying the photograph went through but not when is a hole in the
        # audit trail, and the only honest moment to stamp is now. The ordinary
        # path never reaches this -- `release()` stamps its own -- so it is here
        # for a caller handing `put` a whole record in one go.
        released_at = _as_timestamp(datetime.now())
    return {
        "intake_id": _text(record.get("intake_id"), 64),
        "challenged": _as_smallint(record.get("challenged")),
        "challenger": _text(record.get("challenger"), 64),
        # The whole value of the row. A challenge with no sentence is a button
        # press, and a button press cannot correct a rule.
        "reason": _text(record.get("reason"), 1024),
        # NULL here means "this objection has released nothing", which is not the
        # same fact as `0` -- somebody having looked and declined to put the
        # photograph through. `put` is silent about the release by default, and
        # the INSERT's COALESCE is what turns that silence into "leave it alone"
        # rather than "clear it".
        "released": released,
        "released_at": released_at,
        # Local time, like every other timestamp this service writes.
        "decided_at": _as_timestamp(record.get("decided_at")) or _as_timestamp(datetime.now()),
    }


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    challenged = row.get("challenged")
    released = row.get("released")
    return {
        # CHAR(64): PostgreSQL pads a shorter id with spaces on the way out.
        "intake_id": str(row.get("intake_id") or "").strip(),
        "challenged": None if challenged is None else bool(_as_smallint(challenged)),
        "challenger": row.get("challenger") or None,
        "reason": row.get("reason") or None,
        # Three-state, exactly like `challenged` above it: None is "nobody has
        # released this one", False is "somebody declined to". A screen drawing a
        # cross for the first would be inventing a decision nobody took.
        "released": None if released is None else bool(_as_smallint(released)),
        "released_at": _as_timestamp(row.get("released_at")),
        "decided_at": _as_timestamp(row.get("decided_at")),
    }


class IntakeChallengeStore:
    """The `image_intake_challenges` table, keyed by `intake_id`."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        # **`_ensure_columns` runs BEFORE `ensure_table` here, which is the
        # reverse of the order in `IntakeRecordStore.db`, and the reversal is
        # load-bearing.** `CREATE_TABLE_SQL` now ends in a
        # `CREATE INDEX ... (released)`; `ensure_table` runs every statement in
        # it and only memoises the table once they have all succeeded. On the
        # live database the table already exists WITHOUT a `released` column, so
        # that index would be built against a column that is not there, raise,
        # and leave the table un-memoised -- and then every access to this store
        # would raise again, for good. Adding the columns first is what makes the
        # index creatable.
        #
        # The fresh-install case still works: `_ensure_columns` probes with a
        # `SELECT 1 ... LIMIT 0`, finds no table, and returns without memoising,
        # and `ensure_table` then creates it with both new columns and both
        # indexes in one pass.
        self._ensure_columns(self._db)
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # Columns added to this table after it first shipped, oldest first. A new
    # one goes on the end rather than into `CREATE_TABLE_SQL` alone, because a
    # deployment that already has the table never re-runs the CREATE.
    _ADDED_COLUMNS = (
        ("released", "SMALLINT NULL"),
        ("released_at", "TIMESTAMP NULL"),
    )

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add the later columns to a table that predates them.

        `ensure_table` only creates a table that is missing; it does not reshape
        one already there. One pass per process, each probe a `LIMIT 0` -- the
        same shape `intake_record._ensure_columns` uses.

        **A failure here is quiet and the consequence is not.** If the ALTER
        cannot run -- the login is not a member of the owning role, which is the
        `uzi_app` / `uzi_image_ana` split -- this logs a warning and carries on.
        On this table that is worse than it is on `image_intake`: the
        `CREATE INDEX ... (released)` in `CREATE_TABLE_SQL` then keeps failing
        inside `ensure_table`, so the store raises on every access rather than
        merely stopping recording. After deploying these two columns, check they
        are really on the table before trusting anything this store says.

        The memo attribute carries this table's own name on purpose.
        `IntakeRecordStore` sets `db._intake_columns_ensured` on the same
        `RecordDatabase` object, and a shared flag would mean whichever store ran
        first silently skipped the other's ALTERs.
        """
        if getattr(db, "_intake_challenge_columns_ensured", False):
            return
        from app.core.record_db import RecordDatabaseError

        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Not memoised: `ensure_table` creates it with every
            # column and a later caller must find them.
            return
        for column, kind in IntakeChallengeStore._ADDED_COLUMNS:
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} {kind}")
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        # Set only after the whole loop: a run that died halfway must probe again.
        db._intake_challenge_columns_ensured = True

    # --- writing --------------------------------------------------------------

    def put(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Record one objection. Replaces an earlier one on the same check.

        Says nothing about the release unless the caller explicitly does: a
        record with no `released` key leaves whatever is stored exactly as it
        stands -- see `_COALESCE_ON_CONFLICT`. Rewording an objection must not
        un-record the fact that its photograph has already gone through.
        """
        row = to_row(record)
        if not row["intake_id"]:
            raise ValueError("A challenge needs an intake_id")
        self.db.execute(_INSERT_SQL, [row[column] for column in CHALLENGE_COLUMNS])
        return normalise(row)

    def release(self, intake_id: str, released: bool = True) -> Optional[Dict[str, Any]]:
        """Record that this objection let its photograph through -- or stop it doing so.

        The second of the two facts this table keeps, and a separate method
        rather than a field on `put` because it is a separate decision, taken
        after the objection and spending $0.002828 of ingest the front door had
        declined to spend. The caller enqueues into `image_ingest_queue` with
        `released_by='challenge'`; this only writes down that it did.

        **Returns None when there is no challenge to release**, and does not
        create one. A release is a property of an objection and cannot exist
        without it: a bare `released = 1` row with no sentence against it would be
        a refused photograph pushed into the corpus with nobody's name and no
        stated reason, which is precisely what the objection is there to supply.
        File the objection first, and read None as "there is nothing here to
        release".

        `released_at` is stamped only on a real release, and is deliberately left
        alone when `released` goes to 0 or back to NULL: the photograph *was* put
        through at that moment and the worker embedded it, so unsaying the
        timestamp would be rewriting history to match a later opinion. `released
        = 0` beside a populated `released_at` reads correctly -- it went through
        then, and it should not go through again.

        The verdict in `image_intake` is untouched here, as everywhere in this
        module.
        """
        if not intake_id:
            return None
        flag = _as_smallint(released)
        if flag == 1:
            changed = self.db.execute(
                f"UPDATE {TABLE} SET released = 1, released_at = %s WHERE intake_id = %s",
                (_as_timestamp(datetime.now()), intake_id),
            )
        else:
            # Withdrawing the release, or putting it back to undecided. The
            # timestamp stays -- see the docstring.
            changed = self.db.execute(
                f"UPDATE {TABLE} SET released = %s WHERE intake_id = %s",
                (flag, intake_id),
            )
        if not changed:
            return None
        return self.get(intake_id)

    def delete(self, intake_id: str) -> bool:
        """Withdraw it, back to unchallenged. Not the same as agreeing with the gate.

        Takes the release with it, because the release was the objection's
        consequence: with nobody objecting there is nothing left that released
        the photograph. What it cannot take back is the ingest -- if the worker
        has already drained the queue row, the photograph is in the corpus and
        stays there. Withdrawing is a statement about the objection, not an undo.
        """
        if not intake_id:
            return False
        return bool(
            self.db.execute(f"DELETE FROM {TABLE} WHERE intake_id = %s", (intake_id,))
        )

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ----------------------------------------------------------

    def get(self, intake_id: str) -> Optional[Dict[str, Any]]:
        if not intake_id:
            return None
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE intake_id = %s", (intake_id,)
        )
        return normalise(row) if row is not None else None

    def for_ids(self, intake_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        """The same lookup for many checks at once -- one query, not one per row.

        What the Turned away screen needs: a page of refusals, each carrying
        whatever objection was filed against it, without a round trip per row.

        Keyed on the stripped id: the column is CHAR(64), so a shorter id comes
        back blank-padded and would match no caller's key.
        """
        wanted = sorted({str(intake_id or "").strip() for intake_id in intake_ids} - {""})
        if not wanted:
            return {}
        placeholders = ", ".join(["%s"] * len(wanted))
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE intake_id IN ({placeholders})", wanted
        )
        found = [normalise(row) for row in rows]
        return {row["intake_id"]: row for row in found}

    def open_challenges(self, limit: int = 50) -> List[Dict[str, Any]]:
        """The queue this table exists for: objections, and whether each one let
        its photograph through.

        Newest first, because a field executive waiting on an answer is waiting
        now. Every row carries both facts -- the sentence somebody wrote, and the
        `released` / `released_at` pair saying whether the photograph went into
        `image_ingest_queue` anyway -- so this one list answers the screen's two
        questions without a second query. A NULL `released` is an objection
        nobody has acted on yet, and that is the thing to look at first.

        It is also still the list the intake rules should be re-fitted against --
        see `scripts/refit_intake_framing.py`, which reads the photographs but not
        yet the objections to them. Released or not makes no difference to a
        re-fit: the refusal stands in `image_intake` either way, which is exactly
        why the release was never allowed to overwrite it.
        """
        rows = self.db.select(
            f"SELECT * FROM {TABLE} WHERE challenged = 1 "
            f"ORDER BY decided_at DESC LIMIT %s",
            (int(limit),),
        )
        return [normalise(row) for row in rows]

    def released_ids(self, limit: int = 200) -> List[str]:
        """The checks whose photographs an objection actually put through.

        Newest release first, matching `open_challenges`. This is not the drain
        order and must not be mistaken for it: `image_ingest_queue` is worked in
        `queued_at` order by one sequential worker, and this is the audit view --
        what a person released, and therefore how much of the gate's saving that
        spent.

        Only `released = 1`. A NULL is nobody having decided and a 0 is somebody
        deciding against, and neither belongs in a list of photographs that went
        through. `intake_id` is stripped on the way out because the column is
        `CHAR(64)` and Postgres blank-pads it on read.
        """
        rows = self.db.select(
            f"SELECT intake_id FROM {TABLE} WHERE released = 1 "
            f"ORDER BY released_at IS NULL, released_at DESC LIMIT %s",
            (int(limit),),
        )
        found = [_text(row.get("intake_id")) for row in rows]
        return [intake_id for intake_id in found if intake_id]

    def count(
        self,
        challenged: Optional[bool] = None,
        released: Optional[bool] = None,
    ) -> int:
        """How many rows, optionally narrowed on either decision.

        Both filters are two-valued against a three-state column, on purpose:
        `released=False` counts the rows somebody explicitly declined to put
        through and NOT the ones nobody has looked at, because those are
        different facts and a total that mixed them would be the wrong number on
        either reading. `None` means "do not filter at all", so the NULL rows are
        counted by a bare `count()` and by nothing narrower.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if challenged is not None:
            clauses.append("challenged = %s")
            params.append(1 if challenged else 0)
        if released is not None:
            clauses.append("released = %s")
            params.append(1 if released else 0)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}{where}", tuple(params), 0))


_intake_challenges: Optional[IntakeChallengeStore] = None


def get_intake_challenge_store() -> IntakeChallengeStore:
    global _intake_challenges
    if _intake_challenges is None:
        _intake_challenges = IntakeChallengeStore()
    return _intake_challenges


def reset_intake_challenge_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _intake_challenges
    _intake_challenges = None
