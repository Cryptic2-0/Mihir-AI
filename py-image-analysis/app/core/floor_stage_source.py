"""What is allowed into stage detection, and the run that produces a reading.

**Only an upload that was compared, that nothing found fraudulent, and that head
office is not still looking at.** That is the whole gate, and it is the reason
this module exists rather than stage detection reading `image_scenes` directly:

    it has a comparison row                       it went through the pipeline
    AND no comparison of it says fraud/suspected  per PHOTOGRAPH, not per pair
    AND no reviewer has crossed it                a person outranks the model
    AND no review of it is open or refused        gate 4 has to finish first

It once tested `judged = 1` as well, and that was a real bug rather than a
stricter rule -- see the note above `GATE_SQL`. Layer three writes its answer onto
the one comparison it names, and its ordinary outcome is to name none, so the
uploads the judge examined and cleared were exactly the ones excluded.

`fraud` in `('fraud', 'suspected')` is excluded because reading a construction
stage off a photograph we believe was reused would put a fabricated timeline on a
real site: the floor would be somebody else's floor and the date would be this
visit's. That is worse than no reading, which is why the gate is a filter and not
a warning flag on the output.

`indeterminate` is admitted, deliberately. It means the judge could not say, which
is missing evidence about fraud and not a finding against the photograph. Treating
it as fraud would throw away every upload with a thin dossier.

**`no_evidence` is not a clean bill and nothing here may word it as one.** It means
nothing on that row said otherwise. The gate exists to keep known-bad photographs
out, not to certify the rest, and the reading it produces carries no implication
about the visit's honesty.

**The fourth line is gate 4, and it is new.** Until this pass a photograph either
carried a fraud finding, in which case the veto above kept it out, or it did not,
in which case nothing further was asked about it. That was complete for exactly
as long as the only way to reach a reviewer was to be flagged. It stopped being
complete when a REFUSED photograph could be argued past the intake gate: a
challenge releases the photograph with its refusal untouched, and gate 3 may then
find nothing whatever wrong with it -- a reused photograph of the right building
at the right site is not the kind of thing the intake rules refuse, so a clean
fraud verdict on a released photograph is an ordinary outcome rather than a
reassuring one. With only the fraud veto in front of it, such a photograph walked
into a permanent floor reading on the strength of one unauthenticated sentence
typed by the party being checked. `REVIEW_REQUIRED_FOR_CHALLENGE` in
`app/config.py` says it must not, and this module is where that saying is
enforced -- the release itself happens in `app/api/v1/endpoints/intake.py`, which
opens the review row, and nothing there can hold a photograph back once it has
been ingested.

So an OPEN review -- `image_reviews.decision IS NULL`, which is the queue itself
-- keeps a photograph out until somebody rules on it, and a REFUSED one
(`decision = 0`, head office upholding the flag) keeps it out for good. Both are
one `NOT EXISTS`, because they are one question: has a person finished with this
photograph and said yes. `REVIEW_VETO_SQL` below is that clause.

An APPROVED review lets a photograph on whatever the fraud verdict said, which is
the same "a person outranks the model" rule the `image_approvals` tick has always
carried, now spelled against two tables because the two tables are keyed
differently and neither can answer for the other. `image_approvals` is keyed on
`comparison_id` and `image_reviews` on `image_id`, and that is structural rather
than untidy: a photograph that reaches head office BECAUSE IT WAS CHALLENGED may
have no comparison at all -- a dealer with no neighbours in the corpus produces
no pair, and so no id to approve -- while a fraud finding is by construction a
statement about a pair. Both are read here, both lift the fraud veto, and neither
replaces the other.

**A photograph with no review row at all is admitted, and that is not an
oversight.** Nothing opens a review for an ordinary clean upload, so absence is
the overwhelmingly normal case and reading it as "not reviewed yet" would stop
the entire corpus dead. Absence means nobody was ever asked, which is a different
fact from a review that is waiting -- the same three-state reading every SMALLINT
NULL in this schema is built on, and the reason the veto tests `decision IS NULL`
on a row that EXISTS rather than testing for the row's absence.

**This module only ever READS the record database.** The readings it produces are
written to the separate stage database by `app/core/floor_stage_record.py`. Three
databases are touched in one run and each has exactly one direction:

    record DB    read   the verdicts, and the stored questionnaires
    CRM MySQL    read   the floor estimate captured at IHB creation
    stage DB     write  the reading
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "GATE_SQL",
    "PASSED_FRAUD",
    "REVIEW_VETO_SQL",
    "Candidate",
    "RunReport",
    "candidates",
    "queue_missing",
    "reconcile",
    "refresh_for_image",
    "run",
]

# The photographs a reconcile has already tried and could not read, so a screen
# that reconciles on every load does not re-try them on every load. Process-local
# and deliberately not persisted -- see `reconcile`, which explains why this is a
# memo and not a column.
_UNREADABLE: set = set()

# The photographs the hourly safety net (`queue_missing`) has put on the stage
# queue in this process. Same reasoning as `_UNREADABLE`: one that passes the gate
# and never yields a reading is queued once, not every hour, and a restart gives
# it another chance.
_QUEUED: set = set()

# The fraud calls that let a row through. Named rather than inlined so the SQL,
# the report and any test read the same tuple -- a gate defined twice is a gate
# that will disagree with itself.
PASSED_FRAUD = ("no_evidence", "indeterminate")

# The upload side of a passed verdict. Two ways in, and a person outranks the
# model in both directions:
#
#   a.approved = 1                a reviewer ticked it. Admitted whatever the
#                                 model said -- a human overrule is the point of
#                                 the tick, so a `suspected` row a reviewer
#                                 cleared comes through here.
#   compared, and nothing         the photograph was put through the pipeline and
#   said fraud                    no comparison of it carries a fraud finding.
#
# **`judged = 1` is NOT the test, and requiring it was a real bug.** Layer three
# makes ONE call per upload and writes its answer onto the ONE comparison it
# named -- see `auto_watch`'s "write every pair, judge the one that was judged".
# Its documented ordinary outcome is to name NO candidate: the prompt says "If
# none of them says anything, name no candidate, answer `different` and
# `no_evidence`." An upload the judge examined and cleared therefore has zero
# rows with `judged = 1`, and the old gate excluded exactly the clean uploads it
# was supposed to admit. Measured on the live table: 35 rows carry `judged = 1`
# against 461 that do not, and a photograph filed through the Workflow screen
# produced 13 clean comparisons and no reading at all.
#
# So the test is "compared, and nothing said fraud". `EXISTS` rather than a join,
# because one upload has many comparisons and a join would return it once per
# comparison; the fraud veto is applied per PHOTOGRAPH in `_fraudulent_images`,
# for the same reason the disapproval veto is.
_GATE_BASE_SQL = (
    "SELECT c.comparison_id, c.compared_at, c.left_image_id, c.left_url, c.left_dealer_id, "
    "       c.left_visit_date, c.fraud, c.verdict, a.approved, a.reviewer, a.decided_at "
    "FROM image_comparisons c "
    "LEFT JOIN image_approvals a ON a.comparison_id = c.comparison_id "
    "WHERE c.left_image_id <> '' "
    "  AND (a.approved = 1 OR a.approved IS NULL) "
)

# Gate 4, as the one clause it is: head office must not still be looking at this
# photograph, and must not have looked and said no.
#
# `decision IS NULL` is the queue. `decision = 0` is the flag upheld -- the
# pipeline's `closed`, the end of the line -- and it is in here rather than left
# to the fraud veto because the two do not cover the same photographs. A
# CHALLENGED upload with a clean fraud verdict carries no fraud finding at all,
# so nothing above would ever have excluded it; if head office then refuses it,
# this clause is the only thing standing between that refusal and a floor
# reading. `decision = 1` is deliberately absent from the test: an approved
# review admits, and admits over the top of a fraud finding, which is what
# `_review_approved_images` below does with it.
#
# `NOT EXISTS` and not a `LEFT JOIN ... IS NULL`, for the reason the comment
# above `_GATE_BASE_SQL` gives about the approvals join: one upload has many
# comparisons, this gate already returns a row per comparison and dedups them in
# Python, and a second outer join would multiply that out again. It is also the
# shape that stays correct when the same photograph acquires a second comparison
# tomorrow, which it does every time a neighbour lands in the corpus.
#
# Correlated on `c.left_image_id`, which `image_comparisons` has no index on --
# but the correlation runs against `image_reviews`, whose PRIMARY KEY is
# `image_id`, so each probe is a primary-key lookup on a table holding one row
# per photograph anybody has ever queried a person about. The three per-image
# vetoes below are separate queries precisely because they would have scanned
# `image_comparisons` once per candidate; this one does not.
REVIEW_VETO_SQL = (
    "  AND NOT EXISTS ( "
    "        SELECT 1 FROM image_reviews r "
    "         WHERE r.image_id = c.left_image_id "
    "           AND (r.decision IS NULL OR r.decision = 0) "
    "      ) "
)

# The whole gate, and the name says so. `_GATE_BASE_SQL` is not it: it is the
# half that can still be run when `image_reviews` does not exist, which
# `candidates` falls back to and argues for.
GATE_SQL = _GATE_BASE_SQL + REVIEW_VETO_SQL


@dataclass
class Candidate:
    """One upload that passed the gate, with what the verdict row knows about it."""

    image_id: str
    comparison_id: str = ""
    source_url: str = ""
    dealer_id: str = ""
    visit_date: Optional[str] = None
    fraud: str = ""
    verdict: str = ""
    approved: Optional[bool] = None
    approved_by: Optional[str] = None
    passed_gate: str = "model_pass"
    compared_at: Optional[Any] = None


@dataclass
class RunReport:
    """What one run did, and every reason it did not do more.

    The counts are the point. A run that read nine hundred verdicts and wrote
    eleven readings is a different event from one that wrote nine hundred, and
    `dropped` is where the difference is explained -- per reason, with a count,
    zeroes included, exactly as `site_progress`' own `dropped` does it.
    """

    candidates: int = 0
    read: int = 0
    written: int = 0
    dropped: Dict[str, int] = field(default_factory=dict)
    readings: List[Dict[str, Any]] = field(default_factory=list)
    message: str = ""
    # Structured, for a caller that must tell a failed read or write from a refusal.
    read_failed: bool = False
    write_failed: bool = False

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidates": self.candidates,
            "read": self.read,
            "written": self.written,
            "dropped": dict(self.dropped),
            "message": self.message,
        }


def candidates(
    limit: Optional[int] = None,
    *,
    dealer_id: Optional[str] = None,
    since: Optional[str] = None,
    image_ids: Optional[Iterable[str]] = None,
    db=None,
    failures: Optional[list] = None,
) -> List[Candidate]:
    """Every upload that passed the verdict gate, newest first.

    Deduped by `image_id` and not by comparison: one photograph is compared
    against every candidate in its dossier, so a single upload can carry fifteen
    passed verdicts and it is still one photograph with one stage. The newest
    comparison wins, and its `comparison_id` is recorded on the reading as the
    row that let the photograph through.

    `image_ids` narrows to named photographs. That is what a reviewer pressing
    the tick needs: the gate's answer about THAT upload, asked and acted on while
    they are still looking at it, rather than at the next whole-corpus run.

    `failures`, when given, collects one entry for every database read that failed
    and was swallowed, so a caller can tell an unreadable gate from a refusing one.
    """
    from app.core.record_db import RecordDatabaseError, get_record_db

    # The database first, because the gate the query is built from depends on
    # whether `image_reviews` can be reached at all.
    try:
        database = db or get_record_db()
    except RecordDatabaseError as exc:
        logger.warning("The verdict gate could not be read: %s", exc)
        if failures is not None:
            failures.append(str(exc))
        return []

    # `image_reviews` is created lazily, by its own store, the first time
    # anything writes a review. A gate naming a table nothing has created yet
    # does not veto -- it RAISES, and the `except` below would turn that into an
    # empty run that reads exactly like a clean corpus with nothing to do. So the
    # table is brought into existence before it is named, and where it cannot be,
    # the veto is dropped rather than the gate.
    #
    # That is the safe direction and not a shrug. A login that cannot create
    # `image_reviews` cannot have written a review into it either, so there is
    # nothing in the queue for the dropped clause to have kept out; whereas a
    # gate that dies on a missing table stops every stage reading in the service
    # and reports it as "nothing to do". It is the same argument
    # `_disapproved_images` makes for failing open, and it is logged for the same
    # reason: a missing veto is visible in the readings, a total blackout is not.
    reviews_ready = _ensure_reviews(database)
    sql = GATE_SQL if reviews_ready else _GATE_BASE_SQL
    # No parameters in the gate itself any more: the fraud test moved out of the
    # WHERE and into `_fraudulent_images`, which is per photograph.
    params: List[Any] = []
    if image_ids is not None:
        # An empty list is "no photographs", not "every photograph". Falling
        # through to an unfiltered gate would read the whole corpus on what the
        # caller meant as a no-op.
        wanted_ids = [str(one).strip() for one in image_ids if str(one or "").strip()]
        if not wanted_ids:
            return []
        sql += "AND c.left_image_id IN (" + ", ".join(["%s"] * len(wanted_ids)) + ") "
        params.extend(wanted_ids)
    if dealer_id:
        sql += "AND c.left_dealer_id = %s "
        params.append(str(dealer_id).strip())
    if since:
        sql += "AND c.compared_at >= %s "
        params.append(str(since).strip())
    sql += "ORDER BY c.compared_at DESC NULLS LAST"

    try:
        rows = database.select(sql, params)
    except RecordDatabaseError as exc:
        logger.warning("The verdict gate could not be read: %s", exc)
        if failures is not None:
            failures.append(str(exc))
        return []

    # The veto, as one indexed query rather than a correlated NOT EXISTS.
    # `image_comparisons` has no index on `left_image_id`, so a subquery
    # correlated on it would scan the table once per candidate row;
    # `image_approvals_idx_approved` makes this one cheap.
    vetoed = _disapproved_images(database, failures)
    # A fraud finding on ANY comparison of a photograph vetoes the photograph --
    # UNLESS a reviewer has ticked it. That subtraction is not a softening of the
    # veto, it is the reviewer tick continuing to work: this gate's stated rule is
    # that a person outranks the model in BOTH directions, and a `suspected` row a
    # reviewer cleared is the whole reason the `a.approved = 1` branch exists.
    #
    # It was briefly broken. While the fraud test lived in the WHERE clause,
    # `a.approved = 1` was an alternative to it and bypassed it by construction.
    # Moving the test out to a per-photograph veto made it unconditional and ran it
    # BEFORE the approval was even read, so every ticked `suspected` photograph was
    # dropped and the tick did nothing.
    #
    # A cross still wins over a tick -- see `vetoed`, applied after this and not
    # subtracted from. Two reviewers disagreeing about one photograph resolves the
    # safe way round.
    ticked = _approved_images(database, failures)
    if reviews_ready:
        # Gate 4's approvals, which live in `image_reviews` and are keyed on the
        # PHOTOGRAPH. They join the same set the `image_approvals` ticks are in
        # and they lift the fraud veto in exactly the same way, because they are
        # the same act: a person looked at this photograph and said yes. Keeping
        # two sets apart here would mean a photograph head office approved on the
        # gate 4 queue was still vetoed by a fraud finding it was approved IN
        # SPITE OF, which is the whole point of there being a queue.
        #
        # `setdefault`, so a tick recorded against a comparison keeps its own
        # reviewer's name where both tables know about the photograph. Neither
        # name is more right than the other; picking one and saying which is
        # better than a name that changes with the row order.
        for approved_id, approved_by in _review_approved_images(database, failures).items():
            ticked.setdefault(approved_id, approved_by)
    fraudulent = _fraudulent_images(database, failures) - set(ticked)

    found: Dict[str, Candidate] = {}
    for row in rows:
        image_id = str(row.get("left_image_id") or "").strip()
        if not image_id or image_id in found:
            continue
        if image_id in fraudulent:
            # Some comparison of this photograph says fraud or suspected. The
            # stage read is refused for it whatever this particular row says.
            continue
        if image_id in vetoed:
            # A reviewer crossed this PHOTOGRAPH on some comparison of it. One
            # upload is compared against every candidate in its dossier, so it
            # can carry a cross on one row and a clean model verdict on another
            # -- and admitting it on the second would let the pipeline route
            # around the person who looked at it. The cross is about the
            # photograph, so it vetoes the photograph.
            continue
        raw_approved = row.get("approved")
        approved: Optional[bool] = None
        if raw_approved is not None:
            if isinstance(raw_approved, bool):
                approved = raw_approved
            else:
                try:
                    approved = bool(int(raw_approved))
                except (ValueError, TypeError):
                    approved = bool(raw_approved)
        reviewer = str(row.get("reviewer") or "") or None
        if approved is None and image_id in ticked:
            # The tick is on a DIFFERENT comparison of this photograph. Dedup keeps
            # the newest row, which need not be the one a reviewer looked at, so
            # taking the approval off that row alone labelled a ticked photograph
            # `model_pass` or `ho_approved` depending on nothing but which pair
            # sorted first.
            approved = True
            reviewer = ticked[image_id] or reviewer
        if approved is False:
            # Belt and braces: the SQL above already excludes `a.approved = 0`,
            # and this re-checks it on the row. Not redundant -- the gate is a
            # veto, and a veto that lives in exactly one place is one edit away
            # from being lost. `GATE_SQL` is a string that any caller may pass a
            # different database to, and a filter that only exists in the WHERE
            # clause is not enforced on the value that actually arrives.
            continue
        is_ho_approved = approved is True
        found[image_id] = Candidate(
            image_id=image_id,
            comparison_id=str(row.get("comparison_id") or ""),
            source_url=str(row.get("left_url") or ""),
            dealer_id=str(row.get("left_dealer_id") or ""),
            visit_date=(str(row.get("left_visit_date"))[:10] or None)
            if row.get("left_visit_date") else None,
            fraud=str(row.get("fraud") or ""),
            verdict=str(row.get("verdict") or ""),
            approved=approved,
            approved_by=reviewer,
            passed_gate="ho_approved" if is_ho_approved else "model_pass",
            compared_at=row.get("compared_at"),
        )
        if limit is not None and len(found) >= int(limit):
            break
    return list(found.values())


def _fraudulent_images(database, failures: Optional[list] = None) -> set:
    """Every `left_image_id` any comparison of which carries a fraud finding.

    Per PHOTOGRAPH and not per comparison, for the reason the disapproval veto is:
    one upload is compared against every candidate in its dossier, and a fraud
    finding on any one of them is a finding about the photograph. Reading a
    construction stage off it would put a fabricated timeline on a real site.

    `indeterminate` is NOT here. It means the judge could not say, which is
    missing evidence about fraud rather than a finding against the photograph;
    excluding it would throw away every upload with a thin dossier.

    Fails OPEN on an unreadable table, like the disapproval veto: a broken read
    that silently excluded everything would report "nothing to do" as though the
    corpus were clean.
    """
    from app.core.record_db import RecordDatabaseError

    try:
        rows = database.select(
            "SELECT DISTINCT left_image_id FROM image_comparisons "
            "WHERE LOWER(fraud) IN ('fraud', 'suspected') AND left_image_id <> ''",
            [],
        )
    except RecordDatabaseError as exc:
        logger.warning("Fraud findings could not be read, so none are vetoed: %s", exc)
        if failures is not None:
            failures.append(str(exc))
        return set()
    return {str(row.get("left_image_id") or "").strip() for row in rows}


def _approved_images(database, failures: Optional[list] = None) -> Dict[str, Optional[str]]:
    """Every `left_image_id` a reviewer has ticked, on any comparison of it.

    Per photograph for the reason the two vetoes are: a tick is a statement about
    the photograph and not about the pair it happened to be sitting in.

    Fails CLOSED, and that is the opposite of the other two on purpose. This set
    only ever LIFTS the fraud veto, so an unreadable read returning empty leaves
    the veto standing -- a photograph some comparison of which says fraud stays
    out. Failing open here would admit exactly those on a broken read.

    The reviewer comes back with the id so the tick can name the person who made
    it even when it sits on a comparison the dedup did not keep.
    """
    from app.core.record_db import RecordDatabaseError

    try:
        rows = database.select(
            "SELECT DISTINCT c.left_image_id, a.reviewer FROM image_comparisons c "
            "JOIN image_approvals a ON a.comparison_id = c.comparison_id "
            "WHERE a.approved = 1 AND c.left_image_id <> ''",
            [],
        )
    except RecordDatabaseError as exc:
        logger.warning("Approvals could not be read, so the fraud veto stands: %s", exc)
        if failures is not None:
            failures.append(str(exc))
        return {}
    return {
        str(row.get("left_image_id") or "").strip(): (
            str(row.get("reviewer") or "") or None
        )
        for row in rows
    }


def _disapproved_images(database, failures: Optional[list] = None) -> set:
    """Every `left_image_id` a reviewer has crossed, on any comparison of it.

    A disapproval is a statement about the photograph and not about the pair it
    happened to be sitting in, so it has to be looked up per image rather than
    read off the joined row. Indexed by `image_approvals_idx_approved`, and the
    answer is small: a cross is rare and this is the set of them.

    An unreadable approvals table returns the EMPTY set and is logged, which
    fails open on purpose -- the alternative is a broken approvals read silently
    excluding every photograph and reporting "nothing to do" as though the corpus
    were clean. A missing veto is visible in the readings; a total blackout is
    not.
    """
    from app.core.record_db import RecordDatabaseError

    try:
        rows = database.select(
            "SELECT DISTINCT c.left_image_id FROM image_comparisons c "
            "JOIN image_approvals a ON a.comparison_id = c.comparison_id "
            "WHERE a.approved = 0 AND c.left_image_id <> ''",
            [],
        )
    except RecordDatabaseError as exc:
        logger.warning("Disapprovals could not be read, so none are vetoed: %s", exc)
        if failures is not None:
            failures.append(str(exc))
        return set()
    return {str(row.get("left_image_id") or "").strip() for row in rows}


def _ensure_reviews(database) -> bool:
    """Make sure `image_reviews` exists before the gate names it. Never fatal.

    Returns whether the gate may include `REVIEW_VETO_SQL`, and the answer is a
    boolean rather than an exception because a false one is a degradation and not
    a failure -- see the argument at the call site.

    `CREATE TABLE IF NOT EXISTS` through `RecordDatabase.ensure_table`, which is
    what every store in this service does with its own table and is idempotent
    and cheap on the ordinary path where the table is already there. It is done
    from HERE, and against the database this run was actually handed, rather than
    by reaching for `get_review_store()`: that singleton holds its own connection
    to whatever `RECORD_DB_HOST` says, and a caller who passed a `db` -- a test,
    a script pointed at a copy -- would have had a table created in one database
    and the gate run against another. The store is the writer's door; this is a
    reader making sure the thing it is about to name is there.

    Every failure is swallowed. A database object that has no `ensure_table` at
    all is one of them, and deliberately: the fakes in the test suite are exactly
    that, and they answer the gate query without the veto rather than exploding
    on a table they were never built to hold.
    """
    from app.core.review_record import CREATE_TABLE_SQL, TABLE

    try:
        database.ensure_table(TABLE, CREATE_TABLE_SQL)
    except Exception as exc:  # noqa: BLE001 -- a missing veto beats a dead gate
        logger.warning(
            "%s could not be reached, so the head office veto is not applied to this "
            "run: %s", TABLE, exc,
        )
        return False
    return True


def _review_approved_images(database, failures: Optional[list] = None) -> Dict[str, Optional[str]]:
    """Every photograph HEAD OFFICE has approved, off the gate 4 queue.

    The `image_reviews` half of the tick, read exactly as `_approved_images`
    reads the `image_approvals` half, and folded into the same set at the call
    site. Two tables answer this question and neither can answer for the other:
    `image_approvals` is keyed on `comparison_id` and this one on `image_id`,
    because a photograph that reached head office because somebody CHALLENGED it
    may have no comparison at all -- a dealer with no neighbours in the corpus
    produces no pair, and so no id to approve.

    Fails CLOSED, for the reason `_approved_images` does and not for the reason
    the two vetoes fail open: this set only ever LIFTS the fraud veto, so an
    unreadable read returning nothing leaves that veto standing. A photograph
    some comparison of which says fraud stays out, which is the direction a
    broken read has to fail in. `REVIEW_VETO_SQL` in the gate is unaffected
    either way -- it is a clause in the query rather than a set assembled here --
    so a failure here cannot admit a photograph head office is still holding.

    The reviewer comes back with the id so a reading can name the person who let
    the photograph through, the same way the other tick does. It is
    `image_reviews.reviewer`, whatever the caller of `ReviewStore.decide` sent,
    and it is a name rather than an authenticated identity -- the note beside it
    is what makes the decision auditable, and that is not this module's to show.

    Read as SQL rather than through `ReviewStore.approved_ids`, which answers the
    same question, because that store carries its own connection: see
    `_ensure_reviews` for why a run handed a `db` has to stay on it. The store's
    method is the one an endpoint should call.
    """
    from app.core.record_db import RecordDatabaseError

    try:
        rows = database.select(
            "SELECT image_id, reviewer FROM image_reviews "
            "WHERE decision = 1 AND image_id <> ''",
            [],
        )
    except RecordDatabaseError as exc:
        logger.warning(
            "Head office approvals could not be read, so the fraud veto stands: %s", exc
        )
        if failures is not None:
            failures.append(str(exc))
        return {}
    return {
        str(row.get("image_id") or "").strip(): (str(row.get("reviewer") or "") or None)
        for row in rows
        if str(row.get("image_id") or "").strip()
    }


def run(
    limit: Optional[int] = 200,
    *,
    dealer_id: Optional[str] = None,
    since: Optional[str] = None,
    image_ids: Optional[Iterable[str]] = None,
    store: bool = True,
    record_db=None,
    scene_store=None,
    visit_db=None,
    reading_store=None,
) -> RunReport:
    """Read the passed uploads, resolve a floor reading for each, keep it.

    **Nothing here spends anything.** Every per-floor answer was bought once when
    the image was read and is taken off `image_scenes`; the floor estimate is one
    indexed `IN (...)` against the CRM, batched across the whole run; the
    resolution is arithmetic. So a run can be repeated as often as anyone likes,
    and the whole corpus re-resolved when the rule changes.

    `store=False` computes and returns without writing, which is what a dry run
    and the tests use. With no stage database configured it is the only behaviour
    available, and that is a degradation and not a failure -- the same shape
    `record_db` has always had.
    """
    from app.core.floor_stage import resolve
    from app.core.project_floors import read_floors
    from app.core.scene_record import SceneRecordStore

    report = RunReport()
    # Every reason, zeroes included, so a reader can see which one did not fire.
    for reason in ("no_scene_record", "no_stage_on_file", "not_construction", "not_written"):
        report.dropped.setdefault(reason, 0)

    gate_failures: list = []
    wanted = candidates(
        limit, dealer_id=dealer_id, since=since, image_ids=image_ids, db=record_db,
        failures=gate_failures,
    )
    report.read_failed = bool(gate_failures)
    report.candidates = len(wanted)
    if not wanted:
        report.message = (
            "No upload has both reached a verdict and passed (by model or HO verification), "
            "so there is nothing to read a stage off. That is not a statement about the corpus: "
            "with layer three switched off, no row ever passes this gate."
        )
        return report

    # One batch read of the questionnaires, then one batch read of the CRM. Both
    # are the same rule: this service never loops a database lookup.
    try:
        scenes = (scene_store or SceneRecordStore()).get_many(
            [one.image_id for one in wanted]
        )
    except Exception as exc:
        report.message = f"The stored questionnaires could not be read: {exc}"
        report.read_failed = True
        return report

    # Where each visit was logged, so `project_floors.choose` can match a site to
    # its project on the ground instead of taking the account's most recent one.
    # It matters exactly where an account has several projects: measured, a Dealer
    # account is attached to 129 of them and only the fix says which one this
    # photograph is of. This service reads IHB OWNER accounts, which have one
    # each, so this is a safety net rather than the common path -- which is why a
    # failure here degrades the choice and never the run.
    #
    # ONE batched, cached call. `details_for_urls` is a full scan of 3.3M rows
    # against somebody else's production MySQL because `selfieimage_s3` carries no
    # index, so it is asked once for the whole run and never per candidate.
    fixes: Dict[str, Tuple[float, float]] = {}
    try:
        if visit_db is None:
            from app.core.visit_db import get_visit_db

            visit_db = get_visit_db()
        details = visit_db.details_for_urls(
            [one.source_url for one in wanted if one.source_url]
        )
        by_url = {one.source_url: one for one in wanted}
        for url, detail in (details or {}).items():
            candidate = by_url.get(url)
            latitude = getattr(detail, "latitude", None)
            longitude = getattr(detail, "longitude", None)
            if candidate and candidate.dealer_id and latitude is not None and longitude is not None:
                # First fix wins per dealer. Two visits to one account inside the
                # site radius pick the same project either way, and past it there
                # is no single answer to pick -- `project_count` on the reading is
                # what says the choice was made out of several.
                fixes.setdefault(candidate.dealer_id, (float(latitude), float(longitude)))
    except Exception as exc:
        logger.warning(
            "Visit fixes could not be read, so projects are chosen by date: %s", exc
        )

    estimates = read_floors(
        [one.dealer_id for one in wanted if one.dealer_id],
        visit_db=visit_db,
        fixes=fixes,
    )

    # One stamp for the run, so a dry run shows the time a stored one would carry.
    # `FloorReadingStore.put` stamps any record that arrives without one.
    from app.core.floor_stage_record import _now as read_now

    read_at = read_now()
    readings: List[Dict[str, Any]] = []
    for one in wanted:
        scene = scenes.get(one.image_id)
        if not scene:
            # Embedded and judged, but its questionnaire is missing. A different
            # job from "never ingested", and named separately for the reason
            # `site_progress` names those two apart.
            report.drop("no_scene_record")
            continue
        report.read += 1

        if scene.get("construction_present") is False:
            report.drop("not_construction")
            continue

        estimate = estimates.get(one.dealer_id)
        reading = resolve(
            scene.get("floor_stages"),
            whole_building_stage=scene.get("construction_stage"),
            # Asked of every photograph, and the only floor count most scenes
            # carry -- `floor_stages` is newer than nearly all of them.
            storeys_visible=scene.get("storeys_visible"),
            floors_estimated=estimate.floors_estimated if estimate else None,
        )
        if reading.basis == "none":
            report.drop("no_stage_on_file")
            continue

        readings.append(
            {
                "image_id": one.image_id,
                "read_at": read_at,
                "source_url": one.source_url,
                "comparison_id": one.comparison_id,
                "dealer_id": one.dealer_id,
                "visit_date": one.visit_date,
                "project_id": estimate.project_id if estimate else None,
                "floors_estimated": reading.floors_estimated,
                "floor_estimate_raw": estimate.total_floor_raw if estimate else None,
                "floor_estimate_alt": estimate.noof_floor if estimate else None,
                "project_count": estimate.project_count if estimate else None,
                "crm_current_stage": estimate.pro_current_status if estimate else None,
                "floors_observed": reading.floors_observed,
                "headline_floor": reading.floor,
                "headline_stage": reading.stage,
                "headline_basis": reading.basis,
                "beyond_estimate": reading.beyond_estimate,
                "floor_stages": [row.to_dict() for row in reading.floors],
                "whole_building_stage": scene.get("construction_stage") or "",
                "passed_gate": one.passed_gate,
                "approved": one.approved,
                "approved_by": one.approved_by,
                # No `verdict` or `fraud` here: `floor_readings` has no such
                # columns, so they were dropped on write. `comparison_id` joins.
                "note": " ".join(
                    part for part in (reading.note, estimate.message if estimate else "") if part
                ).strip(),
            }
        )

    report.readings = readings

    if store and readings:
        try:
            from app.core.floor_stage_record import FloorReadingStore, stage_db_enabled

            if stage_db_enabled():
                keeper = reading_store or FloorReadingStore()
                for row in readings:
                    keeper.put(row)
                    report.written += 1
            else:
                report.dropped["not_written"] = len(readings)
                report.message = (
                    "The readings were produced and not kept: no stage database is "
                    "configured. Set STAGE_DB_HOST to keep them."
                )
        except Exception as exc:
            logger.warning("Floor readings could not be written: %s", exc)
            report.dropped["not_written"] = len(readings)
            report.write_failed = True
            report.message = f"The readings were produced and could not be written: {exc}"

    return report


def refresh_for_image(
    image_id: str,
    *,
    record_db=None,
    scene_store=None,
    visit_db=None,
    reading_store=None,
) -> Dict[str, Any]:
    """Make the stage database agree with the gate about ONE photograph.

    **The gate is asked again, and its answer is applied in both directions.**
    A photograph that now passes gets a reading written; one that no longer
    passes has any reading it left behind removed. One rule, so a reviewer's
    press cannot leave the two databases disagreeing about the same upload:

        it passes now         write the reading (upsert, so a re-press rewrites)
        it does not           delete the reading, if there is one to delete

    This exists because a decision recorded in `image_approvals` changes what the
    gate says and nothing was recomputing it. The gate admitted the ticked
    photograph correctly and the Stage detection screen still showed nothing,
    because a reading is only ever produced by a RUN and no run had happened
    since the press -- measured on the live tables: four ticks, three readings,
    the missing one being the most recent tick.

    **It spends nothing.** The stage read is arithmetic over answers already
    bought when the image was ingested, so this is safe to call on any press and
    as often as anyone presses. See `run`.

    A cross and a cleared decision both come here for the same reason a tick
    does: they change the gate's answer. Note that clearing a tick does not
    necessarily remove the reading -- a photograph the model passed on its own
    stays in, and only the reading of one that was riding on the tick goes.
    """
    key = str(image_id or "").strip()
    out: Dict[str, Any] = {
        "image_id": key, "passed": False, "written": 0, "removed": False, "message": "",
        "read_failed": False, "write_failed": False,
    }
    if not key:
        out["message"] = "No image id, so there is nothing to refresh."
        return out

    gate_failures: list = []
    passed = candidates(image_ids=[key], db=record_db, failures=gate_failures)
    out["passed"] = bool(passed)
    out["read_failed"] = bool(gate_failures)

    if not passed and out["read_failed"]:
        # The gate could not be read: that is "we do not know", not "it does not
        # pass", so nothing is removed.
        out["message"] = "The verdict gate could not be read, so nothing was changed."
        return out

    if not passed:
        # It does not pass any more -- crossed, or found fraudulent on some other
        # comparison of it. Whatever reading it has is now a stage read of a
        # photograph the gate refuses, so it comes out.
        try:
            from app.core.floor_stage_record import stage_db_enabled

            if stage_db_enabled():
                from app.core.floor_stage_record import FloorReadingStore

                keeper = reading_store or FloorReadingStore()
                out["removed"] = bool(keeper.delete(key))
        except Exception as exc:  # noqa: BLE001 -- a press must not fail on this
            logger.warning("The reading for %s could not be removed: %s", key, exc)
            out["message"] = f"The reading could not be removed: {exc}"
            out["read_failed"] = True
            return out
        out["message"] = (
            "This photograph does not pass the verdict gate, so its stage reading "
            "was removed." if out["removed"] else
            "This photograph does not pass the verdict gate and had no stage reading."
        )
        return out

    report = run(
        limit=1,
        image_ids=[key],
        store=True,
        record_db=record_db,
        scene_store=scene_store,
        visit_db=visit_db,
        reading_store=reading_store,
    )
    out["written"] = report.written
    out["read_failed"] = out["read_failed"] or report.read_failed
    out["write_failed"] = report.write_failed
    out["message"] = report.message or ""
    if not report.written and not out["message"]:
        # It passed the gate and still produced nothing. That is one of `run`'s
        # own drop reasons -- no questionnaire on file, no stage in it, not a
        # construction photograph -- and saying which is better than reporting a
        # silent success.
        reasons = [name for name, count in report.dropped.items() if count]
        out["message"] = (
            f"This photograph passes the gate and no stage could be read off it: "
            f"{', '.join(reasons)}."
            if reasons else
            "This photograph passes the gate and no reading was written."
        )
    return out


def _without_reading(limit: int, *, record_db=None, reading_store=None) -> Dict[str, Any]:
    """The photographs that pass the gate and have no reading yet.

    The one selection `reconcile` and `queue_missing` both act on. Returns
    `passed` and `already` (counts), `missing` (the `Candidate`s) and, when
    `missing` is empty, the `message` that says why.
    """
    out: Dict[str, Any] = {"passed": 0, "already": 0, "missing": [], "message": ""}
    wanted = candidates(limit, db=record_db)
    out["passed"] = len(wanted)
    if not wanted:
        out["message"] = (
            "No photograph passes the verdict gate, so there is nothing that should "
            "have a reading."
        )
        return out

    try:
        from app.core.floor_stage_record import stage_db_enabled

        if not stage_db_enabled():
            out["message"] = (
                "No stage database is configured, so readings cannot be kept and the "
                "gate's answer cannot be reconciled against them."
            )
            return out
        from app.core.floor_stage_record import FLOOR_READINGS_TABLE
        from app.core.stage_db import get_stage_db

        # Through the injected store's own connection when there is one, so a
        # caller that passed a store is not silently reconciled against a
        # different database from the one it writes to.
        database = getattr(reading_store, "db", None) or get_stage_db()
        # One read of the ids, not of the readings. The rows carry a JSON floor
        # breakdown each and none of it is wanted here.
        held = {
            str(row.get("image_id") or "").strip()
            for row in database.select(
                f"SELECT image_id FROM {FLOOR_READINGS_TABLE}", []
            )
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("The stage readings could not be listed to reconcile: %s", exc)
        out["message"] = f"The stage readings could not be listed: {exc}"
        return out

    out["missing"] = [one for one in wanted if one.image_id not in held]
    out["already"] = len(wanted) - len(out["missing"])
    if not out["missing"]:
        out["message"] = "Every photograph that passes the gate already has a reading."
    return out


def _read_visits_ahead(links: List[str], visit_db=None) -> None:
    """One batched lookup of the visits behind these links. Never raises.

    Each stage job reads its photo's visit through `details_for_urls([link])`.
    For a link the visit index does not hold (a decoy, a console upload) that is
    the ~4 s full scan of the CRM's `dealerhistory`, once per photo: "cache it,
    never loop it". The process-wide `get_visit_db()` remembers every answer,
    misses included, so asking for all of them here, in chunks of
    DB_DETAIL_MAX_URLS (its own cap per call), leaves each job a cache hit.
    """
    wanted = list(dict.fromkeys(link for link in links if link))
    if not wanted:
        return
    try:
        from app.config import get_settings

        if visit_db is None:
            from app.core.visit_db import get_visit_db

            visit_db = get_visit_db()
        size = max(1, int(get_settings().db_detail_max_urls or 64))
        for start in range(0, len(wanted), size):
            visit_db.details_for_urls(wanted[start:start + size])
    except Exception as exc:  # noqa: BLE001 -- each job still reads its own
        logger.warning("Visits could not be read ahead of the stage jobs: %s", exc)


def queue_missing(
    limit: int = 500,
    *,
    record_db=None,
    reading_store=None,
    jobs=None,
    pipeline=None,
    visit_db=None,
) -> Dict[str, Any]:
    """The hourly safety net: a `stage` job for every passed photo with no reading.

    It writes no reading itself. The stage worker does, under the stage switch and
    its retries, and marks the photo `staged` -- which a reading written here never
    was. Same selection as `reconcile`, which stays for the screens that call it.

    The visit comes off the photo's pipeline row (one read for all of them), so the
    subject is the one the verdict step queued under and `add`, idempotent per
    pending subject, adds nothing twice. A photo is queued once per process, like
    `reconcile`'s memo: one that never yields a reading is not re-queued every hour.
    The visits behind the links are read once, in batches, before any job is added
    (`_read_visits_ahead`), so N jobs never mean N scans of the CRM.
    """
    out: Dict[str, Any] = {
        "passed": 0, "already": 0, "missing": 0, "queued": 0, "skipped": 0, "message": "",
    }
    found = _without_reading(limit, record_db=record_db, reading_store=reading_store)
    out["passed"], out["already"] = found["passed"], found["already"]
    missing: List[Candidate] = found["missing"]
    out["missing"] = len(missing)
    if not missing:
        out["message"] = found["message"]
        return out

    _QUEUED.intersection_update(one.image_id for one in missing)
    fresh = [one for one in missing if one.image_id not in _QUEUED]
    out["skipped"] = len(missing) - len(fresh)
    if not fresh:
        out["message"] = "Each already has a stage job from an earlier pass."
        return out

    from app.core.job_store import get_job_store, visit_subject

    try:
        if pipeline is None:
            from app.core.pipeline_record import get_pipeline_store

            pipeline = get_pipeline_store()
        rows = pipeline.for_ids([one.image_id for one in fresh]) or {}
    except Exception as exc:  # noqa: BLE001 -- the link still names the visit
        logger.warning("Pipeline rows could not be read for the stage safety net: %s", exc)
        rows = {}

    links = [one.source_url or str((rows.get(one.image_id) or {}).get("source_url") or "")
             for one in fresh]
    # Before the jobs exist, so the first job the stage worker claims is a cache hit.
    _read_visits_ahead(links, visit_db)

    store = jobs or get_job_store()
    for one in fresh:
        row = rows.get(one.image_id) or {}
        link = one.source_url or str(row.get("source_url") or "")
        dh_id = row.get("dh_id")
        try:
            store.add(
                "stage",
                subject=visit_subject(dh_id, link, one.image_id),
                image_id=one.image_id,
                dh_id=dh_id,
                source_url=link,
                dealer_id=one.dealer_id or str(row.get("dealer_id") or ""),
                post_user=str(row.get("post_user") or ""),
                # The keys the feeder starts a visit's meta with, and the verdict
                # step hands on to its stage job; `source` says who queued it.
                meta={"visit_date": one.visit_date, "latitude": None, "longitude": None,
                      "location": None, "source": "stage-catchup"},
            )
        except Exception as exc:  # noqa: BLE001 -- the next pass tries again
            logger.warning("Could not add a stage job for %s: %s", one.image_id, exc)
            break
        _QUEUED.add(one.image_id)
        out["queued"] += 1
    out["message"] = (
        f"Stage job queued for {out['queued']} of {len(fresh)} photograph(s) with no reading"
        + (f"; {out['skipped']} queued by an earlier pass" if out["skipped"] else "")
        + "."
    )
    return out


def reconcile(
    limit: int = 500,
    *,
    produce: int = 200,
    retry_unreadable: bool = False,
    record_db=None,
    scene_store=None,
    visit_db=None,
    reading_store=None,
) -> Dict[str, Any]:
    """Every photograph that passes the gate has a reading. That is the invariant.

    **"Passed the gate" and "has a reading" were two different sets, and only a
    manual run ever closed the difference.** The gate is right about which
    photographs belong -- unflagged by the model, or flagged and then ticked by a
    reviewer -- but a reading is only ever produced by a RUN, so a photograph
    entered that set the moment it was compared or approved and stayed off the
    Stage detection screen until somebody happened to run the whole corpus. This
    reads the difference and closes it.

    It ADDS and never removes, and that asymmetry is deliberate. `candidates`
    fails open on an unreadable record database -- it logs and returns the empty
    list -- so a reconcile that also deleted the readings of everything absent
    from that list would wipe the whole stage table on one failed query. Removal
    belongs to `refresh_for_image`, where the caller knows which single
    photograph changed and a broken read cannot be mistaken for "none of them
    qualify any more".

    `produce` caps how many readings one call will make, so a screen that
    triggers this cannot block on a thousand of them. The rest are made by the
    next call: the set only shrinks, and it is reported in `outstanding`.

    **A photograph that passes the gate and yields nothing is remembered, so this
    stays cheap enough to call on every page load.** Measured on the live tables:
    48 pass the gate, 43 have readings, and the remaining 5 never will -- no
    questionnaire on file, no stage in it, not a construction photograph. Without
    the memo those 5 were re-read on every single call, a permanent 1.2s tax on a
    screen that had nothing to gain from it. `skipped` says how many were held
    back, `retry_unreadable=True` clears the memo and tries them again, and it is
    a process-local memo rather than a column precisely so that a restart -- or an
    explicit Run -- gives every one of them another chance. `refresh_for_image`
    ignores it entirely: a caller naming one photograph always gets it tried.

    Costs nothing. See `run`.
    """
    out: Dict[str, Any] = {
        "passed": 0, "already": 0, "missing": 0, "written": 0,
        "outstanding": 0, "skipped": 0, "message": "",
    }
    if retry_unreadable:
        _UNREADABLE.clear()

    found = _without_reading(limit, record_db=record_db, reading_store=reading_store)
    out["passed"], out["already"] = found["passed"], found["already"]
    missing = [one.image_id for one in found["missing"]]
    out["missing"] = len(missing)
    if not missing:
        out["message"] = found["message"]
        return out

    # A reading that appeared since the memo was written un-remembers it: the
    # photograph is no longer missing, so it drops out of `missing` above and
    # there is nothing to hold back.
    _UNREADABLE.intersection_update(missing)
    fresh = [one for one in missing if one not in _UNREADABLE]
    out["skipped"] = len(missing) - len(fresh)
    if not fresh:
        # Deliberately without the count: it is reported beside this in `missing`
        # and `skipped`, and a screen that prints both reads "5 of 48 have no
        # reading. 5 have already been tried" -- the same number twice in two
        # sentences.
        out["message"] = (
            "Each has already been tried without producing a reading: no stored "
            "questionnaire, no construction stage in it, or not a construction "
            "photograph. Press Run to try them again."
        )
        return out

    batch = fresh[: max(int(produce), 1)]
    out["outstanding"] = len(fresh) - len(batch)

    report = run(
        limit=len(batch),
        image_ids=batch,
        store=True,
        record_db=record_db,
        scene_store=scene_store,
        visit_db=visit_db,
        reading_store=reading_store,
    )
    out["written"] = report.written
    # Whatever this batch did not produce is remembered as unreadable. Taken from
    # what came BACK rather than from the drop counts, which say how many and not
    # which -- so a photograph that read fine is never remembered by mistake.
    produced = {str(row.get("image_id") or "").strip() for row in report.readings}
    _UNREADABLE.update(one for one in batch if one not in produced)
    # A photograph that passes the gate and yields no reading is not an error and
    # must not be retried for ever in silence -- it has no questionnaire, no stage
    # in it, or is not a construction photograph. Naming the reasons is what makes
    # a permanently-missing reading explicable instead of a mystery.
    reasons = [f"{name}: {count}" for name, count in report.dropped.items() if count]
    out["message"] = report.message or (
        f"{report.written} of {len(batch)} produced a reading"
        + (f" ({'; '.join(reasons)})" if reasons else "")
        + (f"; {out['outstanding']} left for the next call" if out["outstanding"] else "")
        + "."
    )
    return out
