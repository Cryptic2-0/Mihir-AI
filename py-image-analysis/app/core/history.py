"""What this service knows about one person or one dealer.

Two databases answer a history, and they answer different halves of it:

  the CRM        every visit the subject ever filed -- `dealerhistory`, keyed on
                 `post_user` for a field employee and `dealer_id` for a dealer,
                 both INDEXED, which is what makes the screen affordable
  our records    what the pipeline did with the photographs it has actually
                 seen -- `image_intake` (was it worth reading) and
                 `image_comparisons` (was it a duplicate)

**The gap between the two halves is the most important thing on the screen.**
A field employee with 3,364 visits whose photographs this service has read ten
of is the normal case, not an error: ingestion has covered a few thousand images
against a corpus of 3.3 million rows. A screen that showed "9 turned away" and
"0 flagged" without also showing "read 10 of 3,364" would read as a clean record
when it is an unexamined one, and somebody would make a judgement about a person
on it. So `Coverage` carries both numbers and the page states the ratio.

Nothing here writes, and nothing here spends: every figure was bought when the
image was ingested.
"""
import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled

logger = logging.getLogger(__name__)

__all__ = ["Coverage", "activity_for", "coverage_for", "outcomes_for_urls"]

# What counts as a finding, as SQL. The verdict column holds the judge's own
# word; `fraud` and `suspected` are the two that mean "somebody should look",
# and they are lower-cased in the comparison because the column is free text
# written by three different code paths over its life.
_FLAGGED = ("fraud", "suspected")

# Photographs head office has ruled on, with no review on them still open. History's
# Flagged tab is the photographs WAITING for a ruling (2026-12-01): one upheld moves
# to the Fraud tab, one cleared drops out. A reopened review is open again.
_RULED_SQL = (
    "SELECT source_url FROM image_reviews WHERE COALESCE(source_url, '') <> '' "
    "GROUP BY source_url HAVING bool_and(decision IS NOT NULL)"
)


@dataclass
class Coverage:
    """How much of one subject's filing this service has examined, and found.

    Every count is of OUR rows, not the CRM's -- `visits` is the only figure
    here that comes from the other database, and it is carried alongside so the
    ratio can never be quoted without its denominator.
    """

    visits: int = 0
    reads: int = 0
    refused: int = 0
    verdicts: int = 0
    flagged: int = 0
    # Photographs head office ruled fraud -- see `ruled_fraud_urls`.
    fraud: int = 0
    # False when there is no record database at all, so a screen can say "not
    # known" rather than draw four zeros that look like a clean record.
    known: bool = True

    @property
    def examined(self) -> int:
        """Photographs this service has looked at, by either route."""
        return max(self.reads, self.verdicts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "visits": self.visits,
            "reads": self.reads,
            "refused": self.refused,
            "verdicts": self.verdicts,
            "flagged": self.flagged,
            "fraud": self.fraud,
            "examined": self.examined,
            "known": self.known,
        }


def coverage_for(
    *,
    post_user: Optional[str] = None,
    dealer_id: Optional[str] = None,
    visits: int = 0,
    urls: Optional[list] = None,
    db=None,
    awaiting_only: bool = False,
) -> Coverage:
    """The four counts for one subject. Four indexed-ish counts, nothing spent.

    A field employee is matched on `image_intake.post_user` and
    `image_comparisons.left_post_user`: LEFT, not either side, because the left
    of a comparison is the photograph that was uploaded and the right is
    whatever the corpus offered back. Counting both sides would credit a person
    with every verdict in which one of their old photographs happened to be the
    candidate, which is not their history.

    **`urls` overrides the column, and for a dealer it has to.**
    `image_intake.dealer_id` is whatever the CALLER passed -- the endpoint takes
    it as a form field, and a bulk check sends one dealer for every photograph
    in the batch. Measured: of 1,008 intake rows carrying both a dealer and a
    `dh_id`, **558 name a different dealer than the photograph's own visit**.
    One dealer card read "22 examined of 1 filed" because 21 of those 22
    photographs belonged to 21 other accounts.

    So when the caller can say which photographs are genuinely the subject's --
    the CRM knows, and answers from an indexed column -- it passes them here and
    the counts are taken over those links instead. `post_user` needs no such
    help: all 1,008 rows agree with the CRM, because that column was filled per
    photograph by `scripts/backfill_intake_identity.py` rather than by a caller.

    A missing record database is reported as `known=False` rather than as zeros:
    "we have examined none of this person's work" and "we cannot tell you" are
    different sentences, and only one of them is safe to put next to a name.
    """
    subject_user = str(post_user).strip() if post_user is not None else ""
    subject_dealer = str(dealer_id).strip() if dealer_id is not None else ""
    if not subject_user and not subject_dealer:
        raise ValueError("Supply a field-employee id or a dealer number")

    if not record_db_enabled():
        return Coverage(visits=visits, known=False)

    placeholders = ", ".join(["%s"] * len(_FLAGGED))
    # `awaiting_only`: History's Flagged count, which leaves out what head office
    # has ruled on. The fraud employee report keeps "flagged by the check".
    waiting = f"AND left_url NOT IN ({_RULED_SQL}) " if awaiting_only else ""
    listed = [str(one) for one in (urls or []) if str(one or "").strip()]
    try:
        db = db if db is not None else get_record_db()
        if urls is not None:
            # Counted over the subject's OWN photographs, as the CRM says they
            # are. An empty list is an answer, not a missing filter: a dealer
            # whose visits carry no link has had nothing to examine.
            if not listed:
                return Coverage(visits=visits)
            marks = ", ".join(["%s"] * len(listed))
            intake = db.select_one(
                f"SELECT COUNT(DISTINCT source_url) AS reads, "
                f"COUNT(DISTINCT CASE WHEN reupload_required = 1 THEN source_url END) AS refused "
                f"FROM image_intake WHERE source_url IN ({marks})",
                tuple(listed),
            ) or {}
            verdicts = db.select_one(
                f"SELECT COUNT(DISTINCT left_url) AS verdicts, "
                f"COUNT(DISTINCT CASE WHEN LOWER(TRIM(fraud)) IN ({placeholders}) {waiting}"
                f"THEN left_url END) AS flagged "
                f"FROM image_comparisons WHERE left_url IN ({marks})",
                (*_FLAGGED, *listed),
            ) or {}
            return Coverage(
                visits=int(visits or 0),
                reads=int(intake.get("reads") or 0),
                refused=int(intake.get("refused") or 0),
                verdicts=int(verdicts.get("verdicts") or 0),
                flagged=int(verdicts.get("flagged") or 0),
            )
        # PHOTOGRAPHS, not rows. Both tables hold several rows per photograph,
        # for different reasons: `image_intake` writes one row per CHECK, so a
        # retaken photograph is checked again, and `image_comparisons` writes
        # one row per PAIR, so one upload weighed against eighteen candidates is
        # eighteen rows.
        #
        # Counting rows put "22 of 1 filed visits have been examined" on a
        # dealer card. A count that can exceed its own denominator is not a
        # count of the thing its label claims, so both sides count DISTINCT
        # links -- which is one per photograph in either table.
        if subject_user:
            intake = db.select_one(
                "SELECT COUNT(DISTINCT source_url) AS reads, "
                "COUNT(DISTINCT CASE WHEN reupload_required = 1 THEN source_url END) AS refused "
                "FROM image_intake WHERE post_user = %s AND COALESCE(source_url, '') <> ''",
                (subject_user,),
            ) or {}
            verdicts = db.select_one(
                "SELECT COUNT(DISTINCT left_url) AS verdicts, "
                f"COUNT(DISTINCT CASE WHEN LOWER(TRIM(fraud)) IN ({placeholders}) {waiting}"
                "THEN left_url END) AS flagged "
                "FROM image_comparisons WHERE left_post_user = %s "
                "AND COALESCE(left_url, '') <> ''",
                (*_FLAGGED, subject_user),
            ) or {}
        else:
            intake = db.select_one(
                "SELECT COUNT(DISTINCT source_url) AS reads, "
                "COUNT(DISTINCT CASE WHEN reupload_required = 1 THEN source_url END) AS refused "
                "FROM image_intake WHERE dealer_id = %s AND COALESCE(source_url, '') <> ''",
                (subject_dealer,),
            ) or {}
            verdicts = db.select_one(
                "SELECT COUNT(DISTINCT left_url) AS verdicts, "
                f"COUNT(DISTINCT CASE WHEN LOWER(TRIM(fraud)) IN ({placeholders}) {waiting}"
                "THEN left_url END) AS flagged "
                "FROM image_comparisons WHERE left_dealer_id = %s "
                "AND COALESCE(left_url, '') <> ''",
                (*_FLAGGED, subject_dealer),
            ) or {}
    except RecordDatabaseError as exc:
        # Not fatal: the CRM half of the history is the half somebody came for,
        # and losing our own counters must not take the page down with them.
        logger.warning("Could not read the coverage counters: %s", exc)
        return Coverage(visits=visits, known=False)

    return Coverage(
        visits=int(visits or 0),
        reads=int(intake.get("reads") or 0),
        refused=int(intake.get("refused") or 0),
        verdicts=int(verdicts.get("verdicts") or 0),
        flagged=int(verdicts.get("flagged") or 0),
    )


def activity_for(db, emp_id: str) -> Dict[str, Optional[int]]:
    """What this service has done with one employee's filing, for the fraud report.

    The History page's own counts (`coverage_for`: distinct PHOTOGRAPHS examined and
    flagged by the check) and the visits we index for them. Each value is None when
    its read fails -- the report omits a detail it cannot read, it does not fail.
    """
    emp = str(emp_id or "").strip()
    try:
        found = coverage_for(post_user=emp, db=db)
        checked, flagged = (found.examined, found.flagged) if found.known else (None, None)
    except Exception as exc:  # noqa: BLE001 -- a detail must not fail the report
        logger.warning("Could not count the photographs examined for %s: %s", emp, exc)
        checked = flagged = None
    try:
        visits = int(db.scalar("SELECT COUNT(*) FROM visit_points WHERE post_user = %s", (emp,)) or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not count the visits indexed for %s: %s", emp, exc)
        visits = None
    return {"photos_checked": checked, "photos_flagged": flagged, "visits_filed": visits}


def ruled_fraud_urls(urls, *, excluded=(), db=None) -> set:
    """Which of these photographs head office ruled FRAUD: History's "Fraud" tab.

    The fraud employee report's rule (`app/core/fraud_employees.py`): the flag
    upheld (`decision` = 0) on grounds that include `fraud`, by a named reviewer
    who is not in `excluded`. A refusal upheld, an approval, an open row and an
    objection the employee withdrew (blank reviewer) are not fraud. One bounded
    `IN (...)`, like `outcomes_for_urls`.
    """
    from app.core.review_record import REASON_FRAUD, reason_tokens

    listed = [str(one) for one in (urls or []) if str(one or "").strip()]
    if not listed:
        return set()
    if db is None:
        if not record_db_enabled():
            return set()
        db = get_record_db()
    skip = {str(name).strip().lower() for name in excluded or () if str(name or "").strip()}
    marks = ", ".join(["%s"] * len(listed))
    found = set()
    for row in db.select(
        f"SELECT source_url, reason, reviewer FROM image_reviews "
        f"WHERE decision = 0 AND source_url IN ({marks})",
        tuple(listed),
    ):
        reviewer = str(row.get("reviewer") or "").strip()
        if not reviewer or reviewer.lower() in skip:
            continue
        if REASON_FRAUD in reason_tokens(row.get("reason")):
            found.add(str(row.get("source_url")))
    return found


def outcomes_for_urls(urls, *, db=None) -> Dict[str, str]:
    """What this service did with each of these photographs, in one word each.

    `url -> "flagged" | "refused" | "examined"`. "flagged" is a flag still
    waiting for head office: once ruled on, the photograph keeps the word it had
    before. Links nothing here has seen are
    ABSENT from the result rather than mapped to a word: "not examined" is the
    commonest thing true of a photograph on any real history, and it is the
    caller's denominator, not a finding to be listed alongside two findings.

    The precedence is the screen's, not the pipeline's: a photograph that was
    both turned away and later flagged counts once, as flagged. Two tables are
    read and each is one bounded `IN (...)` over a list the caller has already
    established is small -- a few hundred links for the busiest subject.

    Separate from `coverage_for`, which counts the same two tables and returns
    totals. This one keeps the links, because the rail and the month strip have
    to attribute each finding to a dealer and to a month, and a total cannot be
    divided up after the fact.
    """
    listed = [str(one) for one in (urls or []) if str(one or "").strip()]
    if not listed or not record_db_enabled():
        return {}
    marks = ", ".join(["%s"] * len(listed))
    placeholders = ", ".join(["%s"] * len(_FLAGGED))
    out: Dict[str, str] = {}
    try:
        db = db if db is not None else get_record_db()
        for row in db.select(
            f"SELECT DISTINCT source_url FROM image_intake "
            f"WHERE source_url IN ({marks})",
            tuple(listed),
        ):
            link = row.get("source_url")
            if link:
                out[str(link)] = "examined"
        for row in db.select(
            f"SELECT DISTINCT left_url FROM image_comparisons "
            f"WHERE left_url IN ({marks})",
            tuple(listed),
        ):
            link = row.get("left_url")
            if link:
                out[str(link)] = "examined"
        # After the two "we saw it" reads and before the flag, so the order of
        # the three words on a photograph is decided here once rather than by
        # which query happened to run last.
        for row in db.select(
            f"SELECT DISTINCT source_url FROM image_intake "
            f"WHERE reupload_required = 1 AND source_url IN ({marks})",
            tuple(listed),
        ):
            link = row.get("source_url")
            if link:
                out[str(link)] = "refused"
        for row in db.select(
            f"SELECT DISTINCT left_url FROM image_comparisons "
            f"WHERE LOWER(TRIM(fraud)) IN ({placeholders}) AND left_url IN ({marks}) "
            f"AND left_url NOT IN ({_RULED_SQL})",
            (*_FLAGGED, *listed),
        ):
            link = row.get("left_url")
            if link:
                out[str(link)] = "flagged"
    except RecordDatabaseError as exc:
        # The rail is a decoration on a history that is still readable without
        # it. Losing our own counters must not take the page down.
        logger.warning("Could not read the outcomes for a breakdown: %s", exc)
        return out
    return out
