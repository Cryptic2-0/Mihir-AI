"""The intake check, paid for once per photograph and read back ever after.

`intake_gate.check_intake` judges bytes. `intake_record` keeps what it decided.
This module is the third piece those two imply and neither owns: the rule that a
photograph is judged ONCE, and that every later arrival of the same bytes is
answered out of the row rather than out of the model.

**Why that is safe.** The verdict is a property of the bytes and of nothing else.
The gate reads one photograph -- is there detail in the frame, is this
construction, is the building whole, is it a selfie -- and asks nothing about the
link it arrived under, the dealer who filed it, or the visit it was attached to.
`image_id` is `content_id(bytes)`, a SHA-256 of the file, so the same photograph
filed under a second link resolves to the same id, and in this corpus that is not
an edge case: it is the thing the whole service exists to find. Re-checking it
would spend $0.000776 to be told what the table already says, in a request the
caller is waiting on.

**Where it is not safe, and what the age limit is for.** The questionnaire is not
a constant. The framing re-fit added `work_framing` and three clauses, which
moved the measured check from $0.000582 to $0.000776 and moved the gate's
break-even refusal rate from about 21% to about 27% -- and, more to the point
here, changed what the model is asked. A verdict reached before that change was
reached by a different questionnaire, so reusing it means answering today's
question with yesterday's answer. `INTAKE_REUSE_MAX_AGE_DAYS` is the seam for
that: set it to the age of the current questionnaire and every row older than the
re-fit is re-bought once, at the price of one call per photograph that comes
back. Left at 0 nothing expires, which is the right default while the
questionnaire is still the one that wrote the rows.

**A stored error is not a verdict.** `image_intake` records failed checks --
`status="error"`, blank `verdict`, no answers -- because "the check did not run"
is the honest third answer and the gate's docstring argues at length for keeping
it. What must not happen is reusing one. The table is append-only and nothing
supersedes a row, so treating an error as an answer would freeze one transient
503 into a permanent non-verdict for that photograph, for good. So an error row
means "not answered yet" here and the caller pays for a fresh check.

**Nothing here raises.** Every read is wrapped and answered with None on failure.
A record database that cannot be read is a lost fact about the past; turning it
into a refused photograph, or into a 500 on an upload, would be trading the
answer for the log, which is the wrong way round everywhere in this service.

**And nothing here writes.** The row is written by whoever called the gate --
`to_row` then `IntakeRecordStore.put` -- because the identity columns (`dh_id`,
`dealer_id`, `post_user`, `visit_date`) arrive from the caller and this module
has none of them. A reused verdict deliberately writes no second row: the second
arrival is not a second check, and `image_intake` counts checks.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.costing import Usage
from app.core.image_id import content_id
from app.core.intake_challenge import TABLE as CHALLENGE_TABLE
from app.core.intake_challenge import get_intake_challenge_store
from app.core.intake_gate import IntakeResult, check_intake
from app.core.intake_model import REUPLOAD_RULES
from app.core.intake_record import TABLE as INTAKE_TABLE
from app.core.intake_record import get_intake_record_store

logger = logging.getLogger(__name__)

__all__ = [
    "STAGE_REUSED",
    "check_intake_once",
    "last_check",
    "released_for",
    "stored_result",
]

# What `stage` says when the verdict was not bought again. Deliberately a fourth
# value beside `local`, `model` and `disabled`: those three say WHERE a check was
# decided, and this one says it was not decided now at all. A screen or a cost
# report that treated a reused verdict as `model` would be counting a call that
# never went out, which is the whole thing this path exists to avoid.
#
# It reaches the vector too. `IntakeResult.to_metadata()` stamps `intake_stage`
# from `self.stage` on an accept, so a photograph accepted off a reused row
# writes `intake_verdict="accept", intake_stage="reused"` where the first arrival
# wrote `intake_stage="model"`. That is a widening of the metadata vocabulary and
# it is deliberate: the alternative is a vector claiming a model call was made
# about it when none was, and a metadata filter for `intake_stage="model"` that
# quietly means "arrived first" rather than "was judged".
STAGE_REUSED = "reused"

# `intake_record.LIST_SEPARATOR` is "; " and `normalise` splits on its stripped
# form. Stripped here for the same reason: a row written by hand, or by an older
# build, may have joined on a bare ";" and the reader must not care which.
_LIST_SEPARATOR = ";"

# The catalogue is the only definition of a refusal message -- see
# `intake_model.REUPLOAD_RULES`. The stored column holds rule NAMES on purpose,
# because the wording is written for a person and gets reworded; rebuilding the
# message from the live table is what makes a reused verdict say today's sentence
# rather than a copy of the one that was current when the photograph arrived.
#
# Built once at import. The catalogue is a module-level list of `Rule` objects
# that nothing mutates at runtime, so rebuilding this dict inside every call
# would be re-deriving a constant on the hot path of every reused verdict.
_RULE_MESSAGES: Dict[str, str] = {rule.name: rule.message for rule in REUPLOAD_RULES}

# The model's answers, split by how they read back. The enums and the free-text
# note are '' when the question was never reached; the two flags are SMALLINT
# NULL for the same reason and must not collapse to False.
_ANSWER_TEXT = (
    "legibility", "selfie_framing", "building_framing", "work_framing", "intake_note",
)
_ANSWER_FLAGS = ("frame_has_content", "shows_construction")

# The free local look, whose column names are already exactly the keys
# `QualityCheck.to_metadata` produces -- which is why `to_row` could copy them
# across one for one, and why this can copy them back the same way.
_QUALITY_TEXT = ("quality_status", "quality_reason", "quality_pixels")
_QUALITY_NUMBERS = (
    "quality_blur", "quality_brightness", "quality_dark_fraction", "quality_bright_fraction",
)

# The one `status` a stored row may be reused from. `image_intake.status` carries
# `IntakeResult.status` verbatim, so the three other values that can appear there
# are `error` (the call failed -- see the module docstring on why that must be
# re-bought), `disabled` (the gate was switched off, so the row records that
# nothing was asked) and '' on a row written before the column existed. None of
# those three is a verdict.
_REUSABLE_STATUS = "ok"

# Defaults for the three settings this module reads, used only when the running
# `Settings` object does not carry them. They are read through `getattr` on
# purpose: `app/config.py` belongs to the same change as this file but not to the
# same author, and a module that imported a field which had not landed yet would
# fail at request time rather than fall back. Where the field exists it wins;
# these are what the behaviour is in its absence, stated rather than implied.
#
#   reuse on            -- the whole point of the module, and an upload waiting
#                          on a call that has already been made is the cost
#   never expire        -- an expiry nobody asked for silently re-buys the corpus
#   releases honoured   -- `released_for` only READS a release somebody recorded,
#                          and suppressing a recorded release because a switch is
#                          missing would leave a challenged photograph outside
#                          the door with a row saying it had been let in
_DEFAULT_REUSE_CHECKS = True
_DEFAULT_REUSE_MAX_AGE_DAYS = 0.0
_DEFAULT_CHALLENGE_RELEASES = True


def _text(value: Any) -> str:
    """A stored `TEXT NOT NULL DEFAULT ''` column as the string it holds, or ''.

    Whitespace-collapsed, because `intake_record._text` collapsed it on the way
    in and a reader that did not would report a difference the column cannot
    hold. It also strips the blank padding Postgres adds to a CHAR column, which
    is what makes `intake_id` come back as 64 hex characters and not as 64 hex
    characters on a good day.
    """
    if value is None:
        return ""
    return " ".join(str(value).split()).strip()


def _tri(value: Any) -> Optional[bool]:
    """A SMALLINT NULL boolean as True / False / None.

    None where the column is NULL, and NULL means the question was never
    reached -- a different fact from `false`, and load-bearing here: a row
    written by a check that errored has `frame_has_content` NULL because no
    answer ever arrived, and reading that as "there was nothing in the frame"
    would turn an outage into a finding about the photograph.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return bool(value)


def _number(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _list(value: Any) -> List[str]:
    """A semicolon-joined list column back as a list.

    Takes either shape, because the two doors onto this table hand rows back
    differently: `IntakeRecordStore.get` and `.history` return the raw row with
    the joined string still in it, while `.all` runs every row through
    `normalise`, which has already split it. A function that understood only one
    of them would work through one door and quietly return no reasons through
    the other.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [_text(part) for part in value if _text(part)]
    return [part.strip() for part in str(value).split(_LIST_SEPARATOR) if part.strip()]


def _timestamp(value: Any) -> Optional[str]:
    """A stored TIMESTAMP as the local-time string this service writes.

    Copied from `intake_challenge._as_timestamp` rather than from
    `intake_record._as_timestamp`, and the two are not the same function: the
    intake record renders `isoformat(sep=" ")` and the challenge table renders
    `strftime('%Y-%m-%d %H:%M:%S')`. They agree on every value either of them
    writes, but they are separate literals in separate modules and the rule in
    this repo is to follow the module whose rows you are reading. Everything
    this helper reads back is a challenge row.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = _text(value)
    if not text:
        return None
    return text.replace("T", " ")[:19]


def _as_datetime(value: Any) -> Optional[datetime]:
    """A stored `checked_at` as a datetime, whatever shape the driver handed back.

    psycopg returns a real `datetime` for a TIMESTAMP column, so the string
    branch is not the normal path -- it is there for a row read back through a
    layer that stringified it (`normalise` does exactly that, and so does any
    row that went out through the API and came back), and for a hand-written
    row. Returns None rather than guessing at anything it cannot parse, and None
    is read by `_too_old` as "no date, so do not trust it".
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = _text(value)
    if not text:
        return None
    text = text.replace("T", " ")[:19]
    for shape in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, shape)
        except ValueError:
            continue
    return None


def stored_result(row: Optional[Dict[str, Any]], settings=None) -> Optional[IntakeResult]:
    """One stored `image_intake` row as the `IntakeResult` it was written from.

    The inverse of `intake_record.to_row`, and it exists for one reason: the
    intake check is paid for once per photograph, ever. The same bytes arriving
    under a second link resolve to the same `image_id` -- which in this corpus is
    not an edge case but the thing the service exists to find -- and the front
    door has to answer that second arrival with the verdict it already reached
    rather than spending $0.000776 to be told the same thing again. A full ingest
    is $0.002828, so the money saved here is the small half; the large half is
    the latency, because a second arrival now waits on the door and nothing else.

    **The verdict is rebuilt, never recomputed.** Nothing here re-runs
    `reasons_for` over the stored answers. Three of the refusal rules are policy
    with a settings switch behind them, so re-deriving the verdict would mean a
    photograph refused last month comes back accepted today because somebody
    turned `INTAKE_REQUIRE_WHOLE_BUILDING` off -- silently, with no row anywhere
    recording that it had happened. The stored `verdict` column is the decision
    that was made and it is copied out as it stands. `settings` is accepted so
    this reads like `to_row` and `check_intake` beside it, and so a caller
    holding one need not know it is unused; it deliberately changes nothing about
    the answer, and that is the point rather than an oversight.

    **The messages come from the catalogue.** `reasons` is stored as rule NAMES
    and not as sentences, so the wording is read back out of `REUPLOAD_RULES` --
    today's wording, for a rule reworded since. A name no longer in the catalogue
    comes back with an empty message rather than being dropped: that the rule
    fired is what a re-fit counts, and losing the reason in order to keep the
    sentence tidy would be the wrong way round.

    A layer-0 refusal needs no special case here, which is worth knowing rather
    than discovering: `intake_gate.LOCAL_MESSAGE` is byte-identical to the
    `unreadable` rule's message in the catalogue, so a row written at
    `stage="local"` rebuilds with the right sentence out of the catalogue like
    any other. It is an identity between two string literals in two modules
    though, so editing one of them makes this function report the other.

    **`stage` is `reused` and `usage` is a genuine zero.** Not the stage the
    original check ran at, because this call ran no stage at all, and not an
    omitted usage but `Usage(estimated=False)`: nothing was spent, and that is a
    measured nothing rather than a missing measurement. Callers add
    `result.usage` to a bill and to a budget reservation, so a reused row that
    reported the original's 1,872 input tokens would be double-counting money
    nobody spent -- and, worse, would release a reservation against a call that
    never went out.

    Returns None rather than raising, for any row this cannot make a verdict out
    of -- no row at all, or one carrying neither a status nor a verdict. None is
    the answer the caller needs ("there is nothing stored to reuse, pay for the
    check"), and a reader of a log that could raise would let one malformed row
    from an older build fail an upload.
    """
    try:
        if not row:
            return None
        status = _text(row.get("status"))
        verdict = _text(row.get("verdict"))
        if not status and not verdict:
            # Not a check this can speak for. Rows from older builds exist, and
            # so do hand-written ones; the caller pays for a fresh check rather
            # than this guessing on its behalf.
            return None

        names = _list(row.get("reasons"))
        primary = _text(row.get("primary_reason"))
        if primary and primary not in names:
            # `to_row` writes the primary as the first of `reasons`, so this only
            # fires on a row whose list column was lost or truncated. The primary
            # is the one sentence a person is actually shown, so it is kept
            # either way.
            names = [primary] + names
        elif primary and names and names[0] != primary:
            names = [primary] + [name for name in names if name != primary]
        reasons = [{"rule": name, "message": _RULE_MESSAGES.get(name, "")} for name in names]

        fields: Dict[str, Any] = {}
        for column in _ANSWER_TEXT:
            answer = _text(row.get(column))
            if answer:
                # An enum stored '' was never answered, and an absent key is how
                # `IntakeResult.fields` says so -- `to_row` used `in fields` for
                # exactly this distinction on the two flags below.
                fields[column] = answer
        for column in _ANSWER_FLAGS:
            flag = _tri(row.get(column))
            if flag is not None:
                fields[column] = flag
        confidence = _number(row.get("confidence"))
        if confidence is not None:
            fields["confidence"] = confidence

        quality: Dict[str, Any] = {}
        for column in _QUALITY_TEXT:
            measured = _text(row.get(column))
            if measured:
                quality[column] = measured
        for column in _QUALITY_NUMBERS:
            value = _number(row.get(column))
            if value is not None:
                quality[column] = value

        return IntakeResult(
            status=status or "ok",
            verdict=verdict or None,
            reasons=reasons,
            stage=STAGE_REUSED,
            fields=fields,
            quality=quality,
            model=_text(row.get("intake_model")),
            message=_text(row.get("message")) or None,
            answer_temperature=_number(row.get("answer_temperature")) or 0.0,
            # NULL, not False, where the check never got far enough to know --
            # see `_tri`. The dataclass annotates this `bool`; the third state is
            # the honest reading of a SMALLINT NULL column, and the annotation is
            # the thing that is approximate here, not this. `to_row` writes 0 and
            # never NULL for any real result, so NULL only ever appears on a row
            # that predates the column.
            truncated=_tri(row.get("truncated")),
            schema_problems=_list(row.get("schema_problems")),
            # A reused verdict spent nothing, and `estimated=False` says that is
            # a measurement and not a blank.
            usage=Usage(estimated=False),
        )
    except Exception as exc:  # noqa: BLE001 -- a malformed row must not fail a request
        logger.warning("Could not read the stored intake verdict back: %s", exc)
        return None


def last_check(image_id: str, store=None) -> Optional[Dict[str, Any]]:
    """The newest `image_intake` row for one photograph, RAW.

    Raw and not normalised, deliberately: `stored_result` reads either shape, and
    the raw row is the one that still carries the SMALLINT booleans and the
    semicolon-joined lists as the table holds them. `IntakeRecordStore.history`
    already asks this question and no new SQL belongs here -- the store owns its
    table's queries.

    **`history` is `ORDER BY checked_at`, and Postgres sorts NULLs LAST on an
    ASC.** So the final element of that list is the newest row only while every
    row has a timestamp; a row whose `checked_at` write was lost sorts after all
    of them and would be picked as "newest" instead. Hence the two passes: the
    last row that actually carries a date wins, and a dateless row is taken only
    when there is nothing else -- where `check_intake_once` reads its missing date
    as "too old to trust" and buys a fresh check, which is the safe end of that
    mistake rather than the cheap one.

    Never raises. A `RecordDatabaseError` -- no `RECORD_DB_HOST`, a connection
    refused, the table not there yet -- is logged at warning and answered as
    None, because a log that cannot be read must not turn into a refused
    photograph. None means only "nothing stored to reuse", and the caller's
    answer to that is to pay for the check it was going to pay for anyway.
    """
    if not image_id:
        return None
    try:
        rows = (store or get_intake_record_store()).history(image_id)
    except Exception as exc:  # noqa: BLE001 -- never fatal, see the docstring
        logger.warning("Could not read the intake history for %s: %s", image_id, exc)
        return None
    if not rows:
        return None
    for row in reversed(rows):
        if _as_datetime(row.get("checked_at")) is not None:
            return row
    return rows[-1]


def _too_old(row: Dict[str, Any], max_age_days: float) -> bool:
    """Whether a stored check is too old to answer for the photograph today.

    Zero or less means never expire, which is the default and the right one
    while the questionnaire that wrote the rows is still the questionnaire being
    asked. The limit exists for the other case -- see the module docstring on the
    framing re-fit -- and setting it to the age of the current question set is
    what re-buys the rows that predate it, once each.

    Measured against `datetime.now()` and not `utcnow()`, because `checked_at`
    was written from `datetime.now()`: comparing a local timestamp against a UTC
    one would silently add or subtract this machine's offset, which for IST is
    five and a half hours of imaginary age.

    A row with no readable `checked_at` is too old. That is the conservative
    reading and it costs one call: the alternative is trusting a verdict that
    cannot say when it was reached, against a question set that has already
    changed once.
    """
    if max_age_days is None or max_age_days <= 0:
        return False
    checked_at = _as_datetime(row.get("checked_at"))
    if checked_at is None:
        return True
    return (datetime.now() - checked_at).total_seconds() > max_age_days * 86400.0


async def check_intake_once(
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    settings=None,
    image_id: Optional[str] = None,
    store=None,
) -> Tuple[IntakeResult, bool]:
    """The front door's check, bought once per photograph and reused thereafter.

    Returns `(result, reused)`. `reused` is the fact the caller needs and cannot
    infer safely from anything else: it decides whether a second row goes into
    `image_intake` (it must not -- that table counts checks, and this was not
    one), whether the answer is added to a run's bill (it must not -- see
    `stored_result` on the zero Usage), and what a screen says about where the
    verdict came from. `result.stage == "reused"` says the same thing and is what
    survives into the vector's metadata; the flag is what the caller branches on.

    The order of the guards is the economy, exactly as in `check_intake`:

      1. the id, which is a hash of the bytes and therefore the only key under
         which a photograph can be recognised across two links
      2. the switch off, or the gate disabled, and nothing is looked up at all
      3. the stored row, if there is one, if it reached a verdict, and if it is
         young enough to still be an answer to the current question set
      4. otherwise the call, at $0.000776

    **A disabled gate is not reused either.** With `INTAKE_ENABLED` false,
    `check_intake` returns `status="disabled"` and no verdict -- and that is what
    comes back from here too, rather than a stored `reupload` from when the gate
    was on. Handing back a refusal decided by a gate that is now switched off
    would refuse a photograph nothing is currently judging, which is the one
    behaviour a switch marked off must not have.

    **An error row is not a verdict.** A stored `status="error"` is passed over
    and a fresh call is made -- see the module docstring on why reusing one would
    freeze a transient failure into a permanent non-answer for that photograph.

    Never raises on the reuse path: every read inside `last_check` and
    `stored_result` answers None on failure, and None falls through to the call.
    The call raises nothing either -- `check_intake` turns a `GeminiAPIError`
    into `status="error"`, which is the caller's third answer and not an
    exception.
    """
    settings = settings or get_settings()
    resolved_id = image_id or content_id(image_bytes)

    reuse = bool(getattr(settings, "intake_reuse_checks", _DEFAULT_REUSE_CHECKS))
    if not reuse or not settings.intake_enabled:
        return await check_intake(image_bytes, mime_type, settings), False

    row = await run_in_threadpool(last_check, resolved_id, store=store)
    if row is not None and _text(row.get("status")) == _REUSABLE_STATUS:
        max_age = _number(
            getattr(settings, "intake_reuse_max_age_days", _DEFAULT_REUSE_MAX_AGE_DAYS)
        )
        if max_age is None:
            max_age = _DEFAULT_REUSE_MAX_AGE_DAYS
        if not _too_old(row, max_age):
            reused = stored_result(row, settings)
            # A row whose `verdict` is blank reached no decision even though its
            # status says the check ran -- one of the shapes an older build could
            # write. `stored_result` rebuilds it faithfully, because being a
            # faithful inverse is its whole job; deciding that it is not reusable
            # is this function's job and is done here rather than there.
            if reused is not None and reused.verdict:
                logger.debug(
                    "Reused the stored intake verdict for %s: %s", resolved_id, reused.verdict
                )
                return reused, True

    return await check_intake(image_bytes, mime_type, settings), False


def released_for(image_id: str, settings=None) -> Optional[Dict[str, Any]]:
    """The challenge, if any, that has released this photograph past the door.

    A refused photograph is not queued for embedding -- it waits. What it waits
    for is a field executive saying the machine is wrong, and that objection is
    the one thing in this pipeline a person decides. `image_intake_challenges`
    carries it, and `released = 1` is the column saying the objection was acted
    on rather than merely filed.

    **The refusal itself is never touched, and that is the whole design.** The
    verdict in `image_intake` stays exactly as the gate wrote it, because it is
    the evidence a re-fit reads: 61% of current refusals are one policy rule, and
    the list of refusals somebody at the site disputes is the only list that rule
    can be corrected against. Editing the finding to match the objection would
    turn the log into a record of what people wanted rather than of what
    happened. So the release is a separate pair of columns on a separate table,
    and this function is the join between them.

    Keyed by `image_id` and not by `intake_id`, deliberately. `intake_id` is a
    hash of (image_id, checked_at, source_url), so it differs for every arrival
    of the same photograph and a caller holding bytes has none; `image_id` is the
    hash of the bytes and is the only thing that identifies a photograph across
    the links it was filed under. Hence the join: a challenge is filed against a
    check, and the question asked here is about a photograph.

    Read through `get_intake_challenge_store().db` rather than through
    `get_record_db()` directly, and that is not indirection for its own sake --
    the `released` column is added to a live table by that store's
    `_ensure_columns` migration, and a query reaching the table before the
    migration ran would raise on an unknown column. The store owns whether its
    own columns exist.

    Never raises, and answers None for every kind of nothing: the switch off, no
    such photograph, a challenge filed but not released, or a database that could
    not be read. A caller cannot tell those four apart from the return value and
    does not need to -- all of them mean "this photograph is not through the
    door".
    """
    if not image_id:
        return None
    if not bool(getattr(settings or get_settings(), "intake_challenge_releases",
                        _DEFAULT_CHALLENGE_RELEASES)):
        return None
    try:
        db = get_intake_challenge_store().db
        row = db.select_one(
            f"SELECT c.* FROM {CHALLENGE_TABLE} c "
            f"JOIN {INTAKE_TABLE} i ON i.intake_id = c.intake_id "
            f"WHERE i.image_id = %s AND c.released = 1 "
            f"ORDER BY c.released_at DESC NULLS LAST LIMIT 1",
            (image_id,),
        )
    except Exception as exc:  # noqa: BLE001 -- never fatal, see the docstring
        logger.warning("Could not read the intake release for %s: %s", image_id, exc)
        return None
    if not row:
        return None

    # Every column the row happens to carry, rather than a fixed field list.
    # `intake_challenge.normalise` is the obvious thing to call here and is
    # deliberately not called: its field list lives in that module and does not
    # yet know about `released` and `released_at`, so borrowing it would drop the
    # two columns this function exists to report, and widening it is that
    # module's change and not this one's. Copying whatever is there means this
    # cannot be broken by either version of it.
    #
    # `intake_id` is CHAR(64) and Postgres blank-pads CHAR on read, so it is
    # stripped: a 64-hex hash is unaffected, but the same care one column over is
    # what stops `if row["intake_id"]:` being true for sixty-four spaces.
    out: Dict[str, Any] = dict(row)
    out["intake_id"] = _text(row.get("intake_id"))
    out["image_id"] = _text(image_id)
    for column in ("challenged", "released"):
        if column in out:
            out[column] = _tri(row.get(column))
    for column in ("decided_at", "released_at"):
        if column in out:
            out[column] = _timestamp(row.get(column))
    return out
