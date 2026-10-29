"""The intake log: one row per check, including the ones that passed.

`app/core/intake_gate.py` reaches a verdict and returns it. This is where that
verdict is kept, and the reason it is kept is not audit for its own sake:

  * **The rules have to stay re-fittable.** Three of the five refusals are
    policy -- is a partial view acceptable, is a selfie, is a non-construction
    photograph -- and the only way to ask later whether a threshold was set right
    is to have the answers behind the images that *passed*, not only the ones
    that did not. `docs/quality_gate.md` had to go back to the corpus and re-pay
    for exactly this reason. Every field the model answered is written here on an
    accept as much as on a reupload.
  * **A reupload is a conversation, not an event.** The same visit produces a
    refusal, then a second photograph, then perhaps a third. One row per *check*
    rather than one per image is what makes that sequence readable -- and what
    lets somebody ask how many attempts a site took before a usable photograph
    arrived.

**Append-only.** Nothing here is ever updated in place. A second check of the
same bytes is a second row, because the interesting fact is that it was checked
twice. `intake_id` is a hash of the image, the clock and the link, so re-running
the identical check at the identical instant is the one case that collides, and
that case is a duplicate submission rather than a distinct event.

**The identity columns are nullable and stay nullable.** `dh_id`, `dealer_id`
and `post_user` are what a reupload is addressed to, and the intake check runs
*before* an image is ingested, so nothing in this service can look them up --
they arrive from the caller or not at all. A row without them is still a valid
row: it records that a photograph was refused, just not whom to ask for another.

**Writing is never fatal.** A failed insert is logged and swallowed, the same
rule every other log in this service follows. An intake verdict that reached the
caller is worth more than a row, and a database outage must not turn into a
refused upload.
"""
import hashlib
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.core.record_db import get_record_db

logger = logging.getLogger(__name__)

__all__ = [
    "CREATE_TABLE_SQL",
    "INTAKE_COLUMNS",
    "IntakeRecordStore",
    "TABLE",
    "get_intake_record_store",
    "intake_id",
    "normalise",
    "reset_intake_record_store",
    "to_row",
]

TABLE = "image_intake"

# Semicolon, not comma: the same separator every list column in this service
# uses, because a model value can contain a comma and splitting a re-read row
# on "," would turn one item into two.
LIST_SEPARATOR = "; "

INTAKE_COLUMNS = [
    "intake_id",
    "image_id",
    "checked_at",
    "source_url",
    # --- who it belongs to, when the caller knows ---------------------------
    "dh_id",
    "dealer_id",
    "post_user",
    # When the field user actually logged the visit, off `dealerhistory`. NOT
    # `checked_at`, which is when this service looked at the photograph -- a
    # backfilled row was checked months after it was uploaded, and a screen that
    # showed only the second would date every one of them to the day the batch
    # ran. Kept as the text the CRM stores it as, like `visit_date` everywhere
    # else in this codebase.
    "visit_date",
    # --- the verdict ---------------------------------------------------------
    "status",
    "verdict",
    "reupload_required",
    "stage",
    "primary_reason",
    "reasons",
    # --- what the model answered, verbatim -----------------------------------
    "legibility",
    "frame_has_content",
    "shows_construction",
    "selfie_framing",
    "building_framing",
    # How much of the WORK is in frame, asked separately from whether any
    # building is whole. A site at foundation level has no building to frame at
    # all, and a field photograph of one that does is usually taken close in --
    # so `building_framing` alone could not tell a photograph of the whole job
    # from a photograph of one brick, and refused both.
    "work_framing",
    "confidence",
    "intake_note",
    # --- what the free local look measured, on passes too --------------------
    "quality_status",
    "quality_reason",
    "quality_blur",
    "quality_brightness",
    "quality_dark_fraction",
    "quality_bright_fraction",
    "quality_pixels",
    # --- provenance and what it cost -----------------------------------------
    "intake_model",
    "answer_temperature",
    "truncated",
    "schema_problems",
    "vision_input_tokens",
    "vision_output_tokens",
    "vision_thought_tokens",
    "total_tokens",
    "cost_usd",
    "message",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two and
# fails when they drift.
#
# Booleans are SMALLINT NULL and not BOOLEAN, matching every other table here:
# NULL means the question was never reached, which is a different fact from
# false and one a BOOLEAN NOT NULL cannot hold.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  intake_id               CHAR(64)         NOT NULL,
  image_id                VARCHAR(128)     NOT NULL DEFAULT '',
  checked_at              TIMESTAMP        NULL,
  source_url              TEXT             NOT NULL DEFAULT '',
  dh_id                   BIGINT           NULL,
  dealer_id               TEXT             NOT NULL DEFAULT '',
  post_user               TEXT             NOT NULL DEFAULT '',
  visit_date              TEXT             NOT NULL DEFAULT '',
  status                  TEXT             NOT NULL DEFAULT '',
  verdict                 TEXT             NOT NULL DEFAULT '',
  reupload_required       SMALLINT         NULL,
  stage                   TEXT             NOT NULL DEFAULT '',
  primary_reason          TEXT             NOT NULL DEFAULT '',
  reasons                 TEXT             NOT NULL DEFAULT '',
  legibility              TEXT             NOT NULL DEFAULT '',
  frame_has_content       SMALLINT         NULL,
  shows_construction      SMALLINT         NULL,
  selfie_framing          TEXT             NOT NULL DEFAULT '',
  building_framing        TEXT             NOT NULL DEFAULT '',
  work_framing            TEXT             NOT NULL DEFAULT '',
  confidence              DOUBLE PRECISION NULL,
  intake_note             TEXT             NOT NULL DEFAULT '',
  quality_status          TEXT             NOT NULL DEFAULT '',
  quality_reason          TEXT             NOT NULL DEFAULT '',
  quality_blur            DOUBLE PRECISION NULL,
  quality_brightness      DOUBLE PRECISION NULL,
  quality_dark_fraction   DOUBLE PRECISION NULL,
  quality_bright_fraction DOUBLE PRECISION NULL,
  quality_pixels          TEXT             NOT NULL DEFAULT '',
  intake_model            TEXT             NOT NULL DEFAULT '',
  answer_temperature      DOUBLE PRECISION NULL,
  truncated               SMALLINT         NULL,
  schema_problems         TEXT             NOT NULL DEFAULT '',
  vision_input_tokens     BIGINT           NULL,
  vision_output_tokens    BIGINT           NULL,
  vision_thought_tokens   BIGINT           NULL,
  total_tokens            BIGINT           NULL,
  cost_usd                DOUBLE PRECISION NULL,
  message                 TEXT             NOT NULL DEFAULT '',
  PRIMARY KEY (intake_id)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image_id ON {TABLE} (image_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_checked_at ON {TABLE} (checked_at);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_verdict ON {TABLE} (verdict);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_primary_reason ON {TABLE} (primary_reason);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_dh_id ON {TABLE} (dh_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer_id ON {TABLE} (dealer_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_post_user ON {TABLE} (post_user);"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(INTAKE_COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(INTAKE_COLUMNS))}) "
    # A collision is the identical check at the identical instant -- a duplicate
    # submission, not a new event. Dropping it keeps the log append-only without
    # letting a double-click write the same row twice.
    f"ON CONFLICT (intake_id) DO NOTHING"
)


def intake_id(image_id: str, checked_at: Any, source_url: str = "") -> str:
    """The key for one check: what was checked, when, and where it came from.

    Hashed rather than sequential for the reason `comparison_id` is: no table in
    this schema owns a sequence, and a key computed from its own inputs can be
    recomputed by anything holding them -- including a caller that wants to know
    whether the check it just asked for was already recorded.
    """
    parts = [str(image_id or ""), _as_timestamp(checked_at) or "", str(source_url or "")]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _flatten(value: str) -> str:
    return " ".join(str(value).split())


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = _flatten(str(value)).strip()
    if limit is not None and len(out) > limit:
        out = out[:limit]
    return out


def _as_smallint(value: Any) -> Optional[int]:
    if value is None:
        return None
    return 1 if bool(value) else 0


def _as_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(microsecond=0).isoformat(sep=" ")
    return _text(value, 32) or None


# The three-state booleans, stored SMALLINT NULL. NULL means the question was
# never reached, which is a different fact from false -- see the DDL above.
_BOOL_COLUMNS = (
    "reupload_required", "frame_has_content", "shows_construction", "truncated",
)
_INT_COLUMNS = (
    "dh_id", "vision_input_tokens", "vision_output_tokens", "vision_thought_tokens",
    "total_tokens",
)
_FLOAT_COLUMNS = (
    "confidence", "answer_temperature", "cost_usd", "quality_blur", "quality_brightness",
    "quality_dark_fraction", "quality_bright_fraction",
)
_ENUM_COLUMNS = (
    "verdict", "status", "stage", "primary_reason", "legibility", "selfie_framing",
    "building_framing", "work_framing", "quality_status", "intake_model",
)


def normalise(row: Dict[str, Any]) -> Dict[str, Any]:
    """One stored check in the shape the API hands out.

    `reasons` and `schema_problems` come back as lists rather than as the
    semicolon-joined cell they are stored in, and the three-state booleans come
    back as `True`/`False`/`None` rather than as 1/0/NULL -- a caller filtering
    on `shows_construction` should not have to know how it is stored.

    An enum stored as '' was never answered, and is handed back as null for the
    reason `comparison_record.normalise` gives: a screen drawing an em dash for
    one and a blank cell for the other shows two different things for one state.
    """
    out: Dict[str, Any] = {column: row.get(column) for column in INTAKE_COLUMNS}
    for column in _INT_COLUMNS:
        out[column] = _as_int(out.get(column))
    for column in _FLOAT_COLUMNS:
        out[column] = _as_number(out.get(column))
    for column in _BOOL_COLUMNS:
        value = _as_smallint(out.get(column))
        out[column] = None if value is None else bool(value)
    for column in ("reasons", "schema_problems"):
        text = str(out.get(column) or "").strip()
        out[column] = [
            part.strip() for part in text.split(LIST_SEPARATOR.strip()) if part.strip()
        ]
    out["checked_at"] = _as_timestamp(out.get("checked_at"))
    for column in _ENUM_COLUMNS:
        out[column] = (str(out.get(column) or "").strip() or None)
    return out


def to_row(result, *, image_id: str = "", source_url: str = "",
           identity: Optional[Dict[str, Any]] = None,
           checked_at: Optional[datetime] = None,
           settings=None) -> Dict[str, Any]:
    """One `IntakeResult` as a row of this table.

    Takes the result object rather than a dict so there is one place that knows
    how a verdict becomes a row, and the endpoint holds no copy of the mapping.
    """
    identity = identity or {}
    checked_at = checked_at or datetime.now()
    fields = result.fields or {}
    quality = result.quality or {}
    usage = result.usage

    return {
        "intake_id": intake_id(image_id, checked_at, source_url),
        "image_id": _text(image_id, 128),
        "checked_at": _as_timestamp(checked_at),
        "source_url": _text(source_url, 2048),
        "dh_id": _as_int(identity.get("dh_id")),
        "dealer_id": _text(identity.get("dealer_id"), 64),
        "post_user": _text(identity.get("post_user"), 64),
        "visit_date": _text(identity.get("visit_date"), 32),
        "status": _text(result.status, 32),
        "verdict": _text(result.verdict, 32),
        "reupload_required": _as_smallint(result.reupload_required),
        "stage": _text(result.stage, 32),
        "primary_reason": _text(result.primary_reason, 64),
        # The rule NAMES, not the messages. The wording is written for a person
        # and may be reworded; the names are what anything counting refusals has
        # to be able to group by.
        "reasons": LIST_SEPARATOR.join(reason["rule"] for reason in result.reasons),
        "legibility": _text(fields.get("legibility"), 32),
        "frame_has_content": _as_smallint(fields.get("frame_has_content"))
        if "frame_has_content" in fields else None,
        "shows_construction": _as_smallint(fields.get("shows_construction"))
        if "shows_construction" in fields else None,
        "selfie_framing": _text(fields.get("selfie_framing"), 32),
        "building_framing": _text(fields.get("building_framing"), 32),
        "work_framing": _text(fields.get("work_framing"), 32),
        "confidence": _as_number(fields.get("confidence")),
        "intake_note": _text(fields.get("intake_note"), 200),
        "quality_status": _text(quality.get("quality_status"), 32),
        "quality_reason": _text(quality.get("quality_reason"), 200),
        "quality_blur": _as_number(quality.get("quality_blur")),
        "quality_brightness": _as_number(quality.get("quality_brightness")),
        "quality_dark_fraction": _as_number(quality.get("quality_dark_fraction")),
        "quality_bright_fraction": _as_number(quality.get("quality_bright_fraction")),
        "quality_pixels": _text(quality.get("quality_pixels"), 32),
        "intake_model": _text(result.model, 64),
        "answer_temperature": _as_number(result.answer_temperature),
        "truncated": _as_smallint(result.truncated),
        "schema_problems": _text(LIST_SEPARATOR.join(result.schema_problems), 1000),
        "vision_input_tokens": usage.vision_input_tokens,
        "vision_output_tokens": usage.vision_output_tokens,
        "vision_thought_tokens": usage.vision_thought_tokens,
        "total_tokens": usage.total_tokens,
        "cost_usd": usage.cost_usd(settings),
        "message": _text(result.message, 500),
    }


class IntakeRecordStore:
    """The `image_intake` table. Append-only, one row per check."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        self._ensure_columns(self._db)
        return self._db

    # Columns added to this table after it first shipped, oldest first. A new
    # one goes on the end rather than into `CREATE_TABLE_SQL` alone, because a
    # deployment that already has the table never re-runs the CREATE.
    _ADDED_COLUMNS = (
        ("visit_date", "TEXT NOT NULL DEFAULT ''"),
        ("work_framing", "TEXT NOT NULL DEFAULT ''"),
    )

    @staticmethod
    def _ensure_columns(db) -> None:
        """Add the later columns to a table that predates them.

        `ensure_table` only creates a table that is missing; it does not reshape
        one already there. One pass per process, each probe a `LIMIT 0` -- the
        same shape `intake_photo._ensure_columns` uses.

        **A failure here is quiet and the consequence is not.** If the ALTER
        cannot run -- the login is not a member of the owning role, which is the
        `uzi_app` / `uzi_image_ana` split -- this logs a warning and carries on,
        and then every INSERT fails on the unknown column and is swallowed by
        `put()`. The log simply stops recording. After deploying a new column,
        check it is really on the table before trusting what the table says.
        """
        if getattr(db, "_intake_columns_ensured", False):
            return
        from app.core.record_db import RecordDatabaseError

        try:
            db.select(f"SELECT 1 FROM {TABLE} LIMIT 0")
        except RecordDatabaseError:
            # No table yet. Not memoised: `ensure_table` creates it with every
            # column and a later caller must find them.
            return
        for column, kind in IntakeRecordStore._ADDED_COLUMNS:
            try:
                db.select(f"SELECT {column} FROM {TABLE} LIMIT 0")
            except RecordDatabaseError:
                try:
                    db.execute(f"ALTER TABLE {TABLE} ADD COLUMN {column} {kind}")
                    logger.info("Added %s.%s to an older table", TABLE, column)
                except RecordDatabaseError as exc:
                    logger.warning("Could not add %s.%s: %s", TABLE, column, exc)
        # Set only after the whole loop: a run that died halfway must probe again.
        db._intake_columns_ensured = True

    # --- writing --------------------------------------------------------------

    def put(self, row: Dict[str, Any]) -> Optional[str]:
        """Write one check. Returns the id, or None if the write failed.

        Never raises. A log that can fail an intake check is worse than no log:
        the caller already has its verdict, and losing the row loses a fact about
        the past, not the answer to the request.
        """
        try:
            self.db.execute(_INSERT_SQL, [row[column] for column in INTAKE_COLUMNS])
            return row["intake_id"]
        except Exception as exc:
            logger.warning("Could not write the intake record: %s", exc)
            return None

    def clear(self) -> int:
        removed = self.count()
        self.db.execute(f"DELETE FROM {TABLE}")
        return removed

    # --- reading ----------------------------------------------------------

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        return self.db.select_one(f"SELECT * FROM {TABLE} WHERE intake_id = %s", (key,))

    def history(self, image_id: str) -> List[Dict[str, Any]]:
        """Every check of one photograph, oldest first."""
        if not image_id:
            return []
        return self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id = %s ORDER BY checked_at", (image_id,)
        )

    def recent(self, limit: int = 50, verdict: Optional[str] = None) -> List[Dict[str, Any]]:
        if verdict:
            return self.db.select(
                f"SELECT * FROM {TABLE} WHERE verdict = %s ORDER BY checked_at DESC LIMIT %s",
                (verdict, int(limit)),
            )
        return self.db.select(
            f"SELECT * FROM {TABLE} ORDER BY checked_at DESC LIMIT %s", (int(limit),)
        )

    def count(self, verdict: Optional[str] = None) -> int:
        if verdict is None:
            return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        return int(
            self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE verdict = %s", (verdict,), 0)
        )

    # --- the worklist -------------------------------------------------------
    #
    # `recent` above answers "the last few"; these answer "a page of the ones
    # matching this", which is what a screen paging through refusals needs. Held
    # apart rather than folded together because `recent` has callers that pass a
    # bare limit and mean it.

    @staticmethod
    def _where(
        verdict: Optional[str] = None,
        status: Optional[str] = None,
        reason: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        source_url: Optional[str] = None,
        image_id: Optional[str] = None,
        pipeline_state: Optional[str] = None,
        dh_id: Optional[int] = None,
        post_user: Optional[str] = None,
        challenged: Optional[bool] = None,
    ):
        """The filter shared by `all` and `matching`, so the two cannot disagree.

        `reason` matches the PRIMARY reason only. A check can trip several rules
        and `reasons` carries them all, but the primary is the one the screen
        groups by -- filtering on the full list would count one refusal under
        four headings and make the mix add up to more than the total.
        """
        clauses: List[str] = []
        params: List[Any] = []
        if pipeline_state:
            clauses.append("image_id IN (SELECT image_id FROM image_pipeline WHERE state = %s)")
            params.append(pipeline_state)
        # One link, which is how a screen following a single upload asks what the
        # front door made of it. Matched on the stored link rather than on
        # `url_key`: the caller has the link, not its hash, and the column is what
        # the row was written with.
        # **The image, which is what a check is actually about.** A photograph
        # filed twice has two links and ONE check: the front door runs as an image
        # is ingested, and an image the corpus already holds is not ingested
        # again. Measured: the same construction photo carries checks under
        # `decoy://900000012` and no others, though it has been filed as
        # 900000013 through 900000023 since. Looking it up by the CURRENT link
        # finds nothing and reads as "never checked", which is wrong -- it was
        # checked, and accepted, the first time it arrived.
        if image_id:
            clauses.append("image_id = %s")
            params.append(str(image_id).strip())
        if source_url:
            clauses.append("source_url = %s")
            params.append(str(source_url).strip())
        # One CRM visit, and one field officer's checks: what the Retail CRM app
        # asks with after filing a visit.
        if dh_id is not None:
            clauses.append("dh_id = %s")
            params.append(int(dh_id))
        if post_user:
            clauses.append("post_user = %s")
            params.append(str(post_user).strip())
        # The refusals somebody objected to, whatever head office made of it:
        # the console's Challenged view.
        if challenged is not None:
            objected = "intake_id IN (SELECT intake_id FROM image_intake_challenges WHERE challenged = 1)"
            clauses.append(objected if challenged else f"NOT ({objected})")
        if verdict:
            clauses.append("LOWER(verdict) = %s")
            params.append(str(verdict).strip().lower())
        if status:
            clauses.append("LOWER(status) = %s")
            params.append(str(status).strip().lower())
        if reason:
            clauses.append("primary_reason = %s")
            params.append(str(reason).strip())
        if dealer_ids is not None:
            # See `comparison_record._where`: a name search resolves against the
            # CRM's master and arrives here as a set of numbers. An empty set
            # means the name matched nothing and must narrow to nothing.
            ids = [str(one).strip() for one in dealer_ids if str(one or "").strip()]
            if not ids:
                clauses.append("1 = 0")
            else:
                clauses.append("dealer_id = ANY(%s)")
                params.append(ids)
        elif dealer_id:
            clauses.append("dealer_id LIKE %s")
            params.append(str(dealer_id).strip().replace("%", "") + "%")
        if since:
            clauses.append("checked_at >= %s")
            params.append(str(since).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def all(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        verdict: Optional[str] = None,
        status: Optional[str] = None,
        reason: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        source_url: Optional[str] = None,
        image_id: Optional[str] = None,
        pipeline_state: Optional[str] = None,
        dh_id: Optional[int] = None,
        post_user: Optional[str] = None,
        challenged: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """A page of checks, newest first.

        Newest first because this is a worklist: the row anybody wants is the
        one that just came back. `intake_id` breaks the tie so two checks in one
        second still come back in the order they happened.
        """
        if pipeline_state:
            from app.core.pipeline_record import PipelineStore
            PipelineStore(self.db).db
        if challenged is not None:
            from app.core.intake_challenge import IntakeChallengeStore
            IntakeChallengeStore(self.db).db
        where, params = self._where(
            verdict, status, reason, dealer_id, since, dealer_ids, source_url, image_id, pipeline_state,
            dh_id, post_user, challenged,
        )
        sql = (
            f"SELECT * FROM {TABLE} {where} "
            f"ORDER BY checked_at IS NULL, checked_at DESC, intake_id DESC"
        )
        if limit is not None:
            sql += " LIMIT %s OFFSET %s"
            params += [int(limit), int(offset)]
        elif offset:
            sql += " LIMIT ALL OFFSET %s"
            params.append(int(offset))
        return [normalise(row) for row in self.db.select(sql, params)]

    def matching(
        self,
        verdict: Optional[str] = None,
        status: Optional[str] = None,
        reason: Optional[str] = None,
        dealer_id: Optional[str] = None,
        since: Optional[str] = None,
        dealer_ids: Optional[List[str]] = None,
        source_url: Optional[str] = None,
        image_id: Optional[str] = None,
        pipeline_state: Optional[str] = None,
        dh_id: Optional[int] = None,
        post_user: Optional[str] = None,
        challenged: Optional[bool] = None,
    ) -> int:
        """How many rows the same filter matches, for the pager."""
        if pipeline_state:
            from app.core.pipeline_record import PipelineStore
            PipelineStore(self.db).db
        if challenged is not None:
            from app.core.intake_challenge import IntakeChallengeStore
            IntakeChallengeStore(self.db).db
        where, params = self._where(
            verdict, status, reason, dealer_id, since, dealer_ids, source_url, image_id, pipeline_state,
            dh_id, post_user, challenged,
        )
        return int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} {where}", params, 0))

    def dealer_ids(self) -> List[str]:
        """Every dealer number that appears on a check, once each.

        The universe a state filter can narrow: the states worth offering are the
        ones these accounts are in. Distinct rather than one per row, because the
        CRM lookup that follows is keyed by account and asking about the same
        account four hundred times would be four hundred times the `IN (...)`.
        """
        rows = self.db.select(
            f"SELECT DISTINCT dealer_id FROM {TABLE} "
            f"WHERE dealer_id IS NOT NULL AND TRIM(dealer_id) <> ''"
        )
        return [str(row["dealer_id"]).strip() for row in rows]

    def recent_dealers(self, limit: int = 10) -> List[str]:
        """The dealers checked most recently, newest first, once each.

        What the search box offers before anything is typed. Grouped by account
        and ordered by each one's own newest check, so ten slots are ten
        accounts -- a screen where one dealer filed forty photographs in a
        morning would otherwise fill the whole list with that dealer.
        """
        rows = self.db.select(
            f"SELECT dealer_id, MAX(checked_at) AS newest FROM {TABLE} "
            f"WHERE dealer_id IS NOT NULL AND TRIM(dealer_id) <> '' "
            f"GROUP BY dealer_id ORDER BY newest DESC NULLS LAST LIMIT %s",
            [int(limit)],
        )
        return [str(row["dealer_id"]).strip() for row in rows]

    def verdict_mix(self, since: Optional[str] = None) -> List[Dict[str, Any]]:
        """How many checks reached each verdict, commonest first.

        A check whose `verdict` is blank did not reach one -- the call failed, or
        was blocked -- and groups under `error`, which is the honest word for it:
        the photograph was neither accepted nor refused, and reading it as either
        would be wrong.
        """
        where, params = self._where(since=since)
        expression = "COALESCE(NULLIF(TRIM(verdict), ''), 'error')"
        rows = self.db.select(
            f"SELECT {expression} AS verdict, COUNT(*) AS checks FROM {TABLE} {where} "
            f"GROUP BY {expression} ORDER BY COUNT(*) DESC, {expression} ASC",
            params,
        )
        return [
            {"verdict": row["verdict"], "checks": int(row["checks"] or 0)} for row in rows
        ]

    def reason_mix(self, since: Optional[str] = None) -> List[Dict[str, Any]]:
        """`reason_counts` as a list, scoped by time and shaped for the API."""
        where, params = self._where(since=since)
        joiner = "AND" if where else "WHERE"
        rows = self.db.select(
            f"SELECT primary_reason, COUNT(*) AS checks FROM {TABLE} {where} "
            f"{joiner} primary_reason <> '' "
            f"GROUP BY primary_reason ORDER BY COUNT(*) DESC, primary_reason ASC",
            params,
        )
        return [
            {"reason": row["primary_reason"], "checks": int(row["checks"] or 0)} for row in rows
        ]

    def reason_counts(self) -> Dict[str, int]:
        """How often each rule was the primary reason. The number that says
        whether a policy rule is set right."""
        rows = self.db.select(
            f"SELECT primary_reason, COUNT(*) AS n FROM {TABLE} "
            f"WHERE primary_reason <> '' GROUP BY primary_reason ORDER BY n DESC"
        )
        return {row["primary_reason"]: int(row["n"]) for row in rows}


_intake_records: Optional[IntakeRecordStore] = None


def get_intake_record_store() -> IntakeRecordStore:
    global _intake_records
    if _intake_records is None:
        _intake_records = IntakeRecordStore()
    return _intake_records


def reset_intake_record_store() -> None:
    """Drop the cached store. Used by tests and on config change."""
    global _intake_records
    _intake_records = None
