"""What one upload gets compared against, picked four ways and paid for once.

Layer three used to be handed whatever the 300 m circle ranked highest and then
asked, one pair at a time, up to fifteen times per upload. Two things were wrong
with that. A circle cannot see a photograph reused forty kilometres away, which
is the finding this service exists for. And fifteen calls re-sent the upload's own
half fifteen times.

So the candidates are chosen here, deliberately, from four directions at once:

    same_dealer     the account's own recent visits
    nearest_date    the account's visits closest in time to this one
    nearest_place   the circle the area search already ranked
    nearest_match   the highest cosines in the WHOLE corpus, not just the circle

Each answers a different question and each is blind to what the others find. A
photograph filed twice against one dealer is a `same_dealer` hit; a photograph
filed on two consecutive days is a `nearest_date` hit; a photograph reused across
the country is a `nearest_match` hit and nothing else would have seen it. The
buckets overlap heavily and that is the point -- `buckets` on each candidate keeps
the union, and a photograph three buckets picked is stronger evidence than one
picked by a single bucket.

**Nothing here spends.** Every vector and every questionnaire was bought when the
image was ingested, and this reads them back:

  * `site_visits` is one indexed lookup on `dealer_id` -- see its docstring;
  * the place bucket is a slice of a ranking `plan_area` already computed;
  * the match bucket is one scan of the local vector namespace;
  * the cosines are `numpy` over vectors read in a single `IN (...)`;
  * the questionnaires are one `get_many`;
  * the other filings of the upload's own file are one indexed read of
    `image_urls`.

Seven queries per upload, whatever the candidate count.

**A candidate the corpus has not read is dropped, not ingested.** Buckets 1 and 2
come out of `dealerhistory`, where about 59,000 rows of 3.3 million have a vector.
Filling a bucket by ingesting would cost $0.002828 a head -- more than the verdict
it feeds -- so what is not on file is counted into `dropped_unread` and said out
loud, because a thin candidate list read as "nothing nearby" would be a much
stronger claim than the truth.

**A byte-identical candidate needs no model at all.** `image_id` is a hash of the
bytes, so a candidate sharing one with the upload is literally the same photograph
filed against a second visit. `same_image` marks it, and the caller answers from
identity and never opens a call.

**And it is looked up, not hoped for.** None of the four ways of looking can be
relied on to find it -- see `_by_identity` -- so the URL log is asked outright
which other links are the upload's own bytes.

**An edited copy needs no model either, since 2026-09-25.** A recoloured, straightened,
cropped, screenshotted or turned copy has new bytes, so every candidate is also
lined up against the upload by its pixels (`near_copy.match`), and `same_frame`
is identity again. A fifth way of looking, `near_copy`, searches every stored
print by hash for a copy the four above did not pick. See app/core/near_copy.py
and docs/near_copy.md.

**And the uploader's own photos, since 2026-10-27.** The employee filing a visit
is the likeliest to reuse a picture -- one of their own, on this account or
another -- so `same_user` adds the few of their photos most like the upload,
however far away or long ago. How many is the verdict rule set's
`same_user_matches` setting (3 to start, 0 off), so it changes without a deploy.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.core.comparison import _cosine, _day, _days_between
from app.core.geo import haversine_m
from app.core.visit_db import VisitDetail

logger = logging.getLogger(__name__)

__all__ = [
    "BUCKETS",
    "Candidate",
    "CandidateSet",
    "IDENTITY_BUCKET",
    "SAME_USER_BUCKET",
    "gather",
]

# The four, in the order they are tried and in the order their labels read. The
# names are what reaches the prompt, so they are written for somebody reading a
# verdict rather than for this module.
BUCKETS: Tuple[str, ...] = (
    "same_dealer",
    "nearest_date",
    "nearest_place",
    "nearest_match",
)

_BUCKET_WORDS = {
    "same_dealer": "filed against the same account",
    "nearest_date": "filed closest in time to this visit",
    "nearest_place": "closest to this photograph on the ground",
    "nearest_match": "one of the closest matches in the whole corpus",
    # Neutral on purpose: what reaches the model from this bucket is a hash hit
    # that the pixels did NOT confirm as a copy (a confirmed one is decided
    # without a model), and the prompt is load-bearing.
    "near_copy": "its perceptual hash is near the upload's, anywhere in the corpus",
}

# A fifth way of looking, and deliberately not one of the four above: it is the
# only one that never puts a photograph in front of the model on its own say-so.
# What the corpus-wide hash search finds is lined up against the upload by
# `near_copy.match`, and a hit that does not line up is dropped as noise. Sorted
# first in `_assemble`, so CANDIDATE_MAX can never cut the one photograph most
# likely to be the finding. See app/core/near_copy.py.
NEAR_COPY_BUCKET = "near_copy"

# Downloads that fail one after another before the line-up stops trying for
# this verdict. See `_check_frames`: S3 being down, not one bad photograph.
_FETCH_FAILURES_IN_A_ROW = 3

# Not one of the four, and deliberately not in `BUCKETS`. The four pick
# photographs that may RESEMBLE the upload; this is the upload's own file, found
# under another link, and it is identity rather than a way of looking.
IDENTITY_BUCKET = "same_file"
_BUCKET_WORDS[IDENTITY_BUCKET] = "this very file, filed in another visit or under another link"

# The uploading employee's own photos most like the upload, on any account. Not
# one of the four: they pick by account, date, place and the whole corpus, and an
# employee's photos are none of those. How many is a rule-set setting.
SAME_USER_BUCKET = "same_user"
_BUCKET_WORDS[SAME_USER_BUCKET] = "filed by the same field employee"

# The most other filings of one file that are carried. Each becomes a saved pair
# and none of them costs a call, so this bounds rows on a screen, not money.
_IDENTITY_LIMIT = 5


@dataclass
class Candidate:
    """One photograph the upload is set against, and how it got here."""

    index: int
    source_url: str
    image_id: str
    # Which of the four picked it. More than one is the ordinary case and is
    # evidence in itself -- see the module docstring.
    buckets: List[str] = field(default_factory=list)

    similarity: Optional[float] = None
    distance_m: Optional[float] = None
    days_apart: Optional[int] = None
    same_dealer: Optional[bool] = None
    same_user: Optional[bool] = None
    # Identity, not resemblance. The single most useful thing in this whole list.
    same_image: bool = False
    # What the pixels say, from `near_copy.match`: `same_frame` is one exposure
    # edited -- identity again, by the picture rather than the bytes -- and
    # `same_view` is a second photograph of the same view: it lines up, but not
    # all of it. None when nothing lines up, and also when the check could not
    # run; `frame_points` is None in the second case and a number in the first.
    near_copy: Optional[str] = None
    frame_points: Optional[int] = None
    frame_agreement: Optional[float] = None
    frame_perspective: Optional[float] = None

    visit_date: Optional[str] = None
    dealer_id: Optional[str] = None
    post_user: Optional[str] = None
    dh_id: Optional[int] = None
    # All fifty-five, out of `image_scenes`. Empty when the row is missing, which
    # is reported rather than filled in.
    fields: Dict[str, Any] = field(default_factory=dict)

    @property
    def read(self) -> bool:
        return bool(self.fields)

    @property
    def same_frame(self) -> bool:
        return self.near_copy == "same_frame"

    def why(self) -> str:
        """Why this photograph is in front of the model, in words."""
        return "; ".join(_BUCKET_WORDS.get(name, name) for name in self.buckets)


@dataclass
class CandidateSet:
    """The upload, everything picked to set against it, and what is missing."""

    upload: Candidate
    candidates: List[Candidate] = field(default_factory=list)
    # Picked by a bucket and then dropped because the corpus has never read it.
    # Counted rather than ingested: see the module docstring.
    dropped_unread: int = 0
    # Named absences, rendered into the prompt and returned on the response. A
    # verdict reached without the questionnaire is weaker than one reached with
    # it, and a reviewer has to be able to tell.
    gaps: List[str] = field(default_factory=list)
    # Store reads that RAISED a database/vector-store error: work not done, as
    # opposed to a gap, which is thin evidence. Only RecordDatabaseError,
    # VisitDatabaseError and VectorStoreError land here.
    read_errors: List[str] = field(default_factory=list)
    timings_ms: Dict[str, float] = field(default_factory=dict)

    @property
    def duplicates(self) -> List[Candidate]:
        """Candidates that are byte-for-byte the upload. Decided without a model."""
        return [one for one in self.candidates if one.same_image]

    @property
    def copies(self) -> List[Candidate]:
        """Candidates that are the upload edited, by their pixels. Also decided without one."""
        return [one for one in self.candidates if one.same_frame and not one.same_image]


# --- the selection ---------------------------------------------------------------


class _Gaps(list):
    """`gaps`, carrying the store failures seen while gathering.

    The helpers all take `gaps`; riding the read errors on it saves threading a
    second list through every one of them.
    """

    def __init__(self, *args):
        super().__init__(*args)
        self.read_errors: List[str] = []


def _read_error(gaps, what: str, exc: BaseException) -> None:
    """Record `exc` as a read error when it is a store failing to answer.

    Only the three store errors count. A no-visits-nearby `AreaSearchError`, a
    missing OpenCV install and every other exception stay a gap alone.
    """
    from app.core.record_db import RecordDatabaseError
    from app.core.vector_store import VectorStoreError
    from app.core.visit_db import VisitDatabaseError

    if isinstance(exc, (RecordDatabaseError, VisitDatabaseError, VectorStoreError)):
        sink = getattr(gaps, "read_errors", None)
        if sink is not None:
            sink.append(f"{what}: {type(exc).__name__}: {exc}"[:300])


def gather(
    upload_url: str,
    upload_image_id: Optional[str],
    *,
    dealer_id: Optional[str] = None,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    visit_date: Optional[str] = None,
    post_user: Optional[str] = None,
    dh_id: Optional[int] = None,
    report=None,
    account_type_id: Optional[int] = None,
    settings=None,
    visit_db=None,
    url_store=None,
    vector_store=None,
    scene_store=None,
    print_store=None,
    ruled_out_store=None,
    same_user_matches: Optional[int] = None,
) -> CandidateSet:
    """Everything one upload is judged against. Blocking; run it in a threadpool.

    `report` is an `AreaReport` the caller has already computed -- the auto
    watcher always has one, because it draws the 300 m circle before it judges --
    and passing it makes the place bucket free. Without one that bucket is simply
    empty, which is the honest outcome for a hand-picked pair on Side by side.

    `account_type_id` keeps only candidates filed against accounts of one kind --
    10 is IHB OWNER. It is applied AFTER the visit rows are attached, because
    that is when a candidate's account is known, and before the questionnaires
    are read, because a candidate about to be dropped is not worth reading. None
    or 0 keeps every kind, which is what a hand-made comparison wants: a reviewer
    who picked two photographs has already decided what to compare.

    Never raises for a store that will not answer: each bucket is attempted, each
    failure is named on `gaps`, and a thin list is a reported thin list rather
    than a lost verdict.

    **The one thing here that is not a read.** The near-copy check needs a print
    of every candidate, and photographs ingested before prints existed have
    none. Up to NEAR_COPY_FETCH_MAX of them are downloaded, printed and stored
    here -- free, but a download each -- so the corpus fills itself in and each
    photograph is fetched once.

    `same_user_matches` is how many of the uploading employee's own photos are
    added (the `same_user` bucket); None reads the live rule set's setting.

    A photo refused at intake, or flagged and not cleared by head office, leaves
    the set before the cap -- see `app/core/ruled_out.py`. `ruled_out_store` is
    that lookup; None reads the record database.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()

    started = time.perf_counter()
    timings: Dict[str, float] = {}
    gaps = _Gaps()

    visit_db = visit_db if visit_db is not None else _visit_db(gaps)
    url_store = url_store if url_store is not None else _store("url", gaps)
    vector_store = vector_store if vector_store is not None else _store("vector", gaps)
    scene_store = scene_store if scene_store is not None else _store("scene", gaps)
    near = _near_copy_on(settings, gaps)
    if near and print_store is None:
        print_store = _store("print", gaps)
    near = near and print_store is not None
    # One budget for the whole verdict, the upload's own print included.
    fetch_budget = [max(0, int(settings.near_copy_fetch_max or 0))]

    upload = Candidate(
        index=0,
        source_url=(upload_url or "").strip(),
        image_id=(upload_image_id or "").strip(),
        visit_date=_day(visit_date),
        dealer_id=(dealer_id or "").strip() or None,
        post_user=(post_user or "").strip() or None,
        dh_id=dh_id,
    )

    # --- 1 & 2. the account's own visits, by recency and by date distance ----
    picks: Dict[str, Dict[str, Any]] = {}
    clock = time.perf_counter()
    rows = _dealer_visits(visit_db, upload.dealer_id, settings, gaps)
    timings["dealer_visits"] = _ms(clock)
    _claim(picks, "same_dealer", _by_recency(rows, int(settings.candidate_same_dealer)))
    _claim(
        picks,
        "nearest_date",
        _by_date_distance(rows, upload.visit_date, int(settings.candidate_nearest_date)),
    )

    # --- 3. the circle the area search already ranked -----------------------
    _claim(
        picks,
        "nearest_place",
        _by_place(report, int(settings.candidate_nearest_place)),
    )

    # --- 4. the closest matches anywhere in the corpus ----------------------
    clock = time.perf_counter()
    _claim(
        picks,
        "nearest_match",
        _by_match(
            vector_store, upload.image_id, int(settings.candidate_nearest_match), gaps
        ),
    )
    timings["match_search"] = _ms(clock)

    # --- 4b. the uploading employee's own closest photos ---------------------
    clock = time.perf_counter()
    # The rules are only read when the bucket can run at all.
    if same_user_matches is None and upload.post_user and hasattr(visit_db, "links_by_user"):
        same_user_matches = _same_user_matches(settings)
    _claim(
        picks,
        SAME_USER_BUCKET,
        _by_user(visit_db, vector_store, url_store, upload, int(same_user_matches or 0), gaps),
    )
    timings["user_search"] = _ms(clock)

    # --- 5. the pixels: an edited copy of the upload, anywhere in the corpus --
    upload_print = None
    if near:
        clock = time.perf_counter()
        upload_print = _upload_print(print_store, upload, settings, fetch_budget, gaps)
        _claim(picks, NEAR_COPY_BUCKET, _by_print(print_store, upload_print, upload, settings, gaps))
        timings["print_search"] = _ms(clock)

    # --- and the upload's own file, under any other link --------------------
    clock = time.perf_counter()
    _claim(picks, IDENTITY_BUCKET, _by_identity(url_store, upload, gaps))
    timings["identity"] = _ms(clock)

    # The upload is not a candidate for itself: its own link is dropped here, and
    # the match bucket has already skipped its own vector. A DIFFERENT link onto
    # the same bytes is not the upload finding itself -- it is the file filed a
    # second time, and it is what the lookup above is for.
    picks.pop(upload.source_url, None)

    previous_filings = _previous_filings(upload, settings, gaps)
    if not picks and not previous_filings:
        gaps.append(
            "no other photograph the corpus holds was picked by any of the four ways of "
            "looking, so there was nothing to set this one against"
        )
        return CandidateSet(
            upload=upload, gaps=list(gaps), read_errors=list(gaps.read_errors),
            timings_ms=_close(timings, started),
        )

    # --- resolve, drop what is unread, and read back what was bought --------
    clock = time.perf_counter()
    ids = _resolve_ids(url_store, picks, gaps)
    timings["resolve"] = _ms(clock)

    unread = [link for link in picks if not ids.get(link)]
    for link in unread:
        picks.pop(link, None)
    if unread:
        gaps.append(
            f"{len(unread)} photograph(s) picked out of the visit table have never been "
            f"read into the corpus, so they carry no vector and no questionnaire and were "
            f"left out rather than paid for"
        )

    candidates = _assemble(picks, ids, upload)
    # A URL alone cannot distinguish visits. Prefer the ledger's immutable
    # image/visit association where it supplies the same candidate link.
    filed_links = {one.source_url for one in previous_filings}
    candidates = previous_filings + [one for one in candidates if one.source_url not in filed_links]
    candidates = _dedup(candidates, upload)
    clock = time.perf_counter()
    candidates = _drop_ruled_out(candidates, ruled_out_store, settings, gaps)
    timings["ruled_out"] = _ms(clock)
    cap = max(0, int(settings.candidate_max))
    if cap and len(candidates) > cap:
        logger.info(
            "Capping %d candidates at CANDIDATE_MAX=%d for upload %s",
            len(candidates), cap, upload.image_id or upload.source_url,
        )
        gaps.append(
            f"{len(candidates) - cap} further photograph(s) were picked and left out by "
            f"CANDIDATE_MAX={cap}"
        )
        candidates = candidates[:cap]

    clock = time.perf_counter()
    _score(candidates, upload, vector_store, gaps)
    timings["cosine"] = _ms(clock)

    clock = time.perf_counter()
    _attach_visits(candidates, upload, visit_db, latitude, longitude, gaps, vector_store)
    timings["visits"] = _ms(clock)

    # Only accounts of the wanted kind. Here rather than in any of the four
    # buckets: each of them picks by a different key -- account, date, place,
    # cosine -- and only one of them knows the account before this point, so a
    # filter in the buckets would be four filters that could disagree.
    clock = time.perf_counter()
    # Defaulted from settings, not left to the caller. Every caller wants the
    # service-wide rule; passing it explicitly is how the watcher states its own
    # override, and `0` is how a caller says "every kind" on purpose.
    if account_type_id is None:
        account_type_id = int(settings.account_type_id or 0)
    candidates = _of_kind(candidates, account_type_id, visit_db, gaps)
    timings["account_kind"] = _ms(clock)
    for position, candidate in enumerate(candidates, start=1):
        candidate.index = position

    # After the account filter, so nothing about to be dropped is downloaded;
    # before the questionnaires, so a hash hit that does not line up is not read.
    if upload_print is not None:
        clock = time.perf_counter()
        candidates = _check_frames(candidates, upload_print, print_store, settings, fetch_budget, gaps)
        timings["near_copy"] = _ms(clock)
        for position, candidate in enumerate(candidates, start=1):
            candidate.index = position

    clock = time.perf_counter()
    _attach_scenes(candidates, upload, scene_store, gaps)
    timings["scenes"] = _ms(clock)

    for position, candidate in enumerate(candidates, start=1):
        candidate.index = position

    unread_scenes = [one for one in candidates if not one.read]
    if unread_scenes:
        gaps.append(
            f"{len(unread_scenes)} of the {len(candidates)} candidates have a vector but no "
            f"questionnaire on file, so only their similarity is in front of the model"
        )

    return CandidateSet(
        upload=upload,
        candidates=candidates,
        dropped_unread=len(unread),
        gaps=list(gaps),
        read_errors=list(gaps.read_errors),
        timings_ms=_close(timings, started),
    )


def _of_kind(candidates, account_type_id, visit_db, gaps: List[str]):
    """Keep only candidates filed against accounts of one kind.

    A dropped candidate is counted on `gaps` rather than discarded quietly: the
    list the model was shown is what its verdict rests on, and "there was nothing
    to compare against" and "there were eleven, all of them masons" are different
    facts about the same upload.

    A candidate whose visit row carries no account number is dropped too. It
    cannot be shown to be of the wanted kind, and letting it through would put
    the filter's weakest case -- a visit the CRM never linked to an account -- in
    front of the model as though it had passed.

    Never raises. A lookup that fails leaves the list as it was and says so:
    losing every candidate because `dealer_master` was briefly unreachable would
    turn an outage into a page of `no_evidence` verdicts that look like findings.
    """
    try:
        kind = int(account_type_id or 0)
    except (TypeError, ValueError):
        kind = 0
    if kind <= 0 or not candidates:
        return candidates
    if visit_db is None:
        gaps.append(
            "the visit database could not be read, so candidates were not narrowed to one "
            "account kind and may include others"
        )
        return candidates

    try:
        allowed = visit_db.dealers_of_kind(
            [one.dealer_id for one in candidates if one.dealer_id], kind
        )
    except Exception as exc:
        logger.warning("Could not read the candidates' account kinds: %s", exc)
        _read_error(gaps, "Could not read the candidates' account kinds", exc)
        gaps.append(
            "the accounts behind the candidates could not be read, so they were not narrowed "
            "to one kind and may include others"
        )
        return candidates

    kept = [one for one in candidates if one.dealer_id and one.dealer_id in allowed]
    dropped = len(candidates) - len(kept)
    if dropped:
        gaps.append(
            f"{dropped} photograph(s) were picked and then left out because their account is "
            f"not of the kind this check looks at (account_type_id {kind})"
        )
    return kept


# --- the four buckets ------------------------------------------------------------


def _dealer_visits(visit_db, dealer_id: Optional[str], settings, gaps: List[str]) -> List[Any]:
    """Every recent visit on this account. One indexed lookup, not a scan.

    `dealer_id` is indexed on `dealerhistory`, which is what makes both of the
    first two buckets one query between them -- the recency ordering and the
    date-distance ordering are two sorts of the same rows.
    """
    if visit_db is None or not dealer_id:
        return []
    # Enough rows for both buckets to have somewhere to choose from, without
    # pulling an account's entire decade. Twelve columns each, so this is bytes
    # rather than a second query.
    want = max(
        int(settings.candidate_same_dealer), int(settings.candidate_nearest_date)
    ) * 6
    try:
        return list(visit_db.site_visits(dealer_id, limit=max(50, want)) or [])
    except Exception as exc:
        logger.warning("Could not read the account's visits: %s", exc)
        _read_error(gaps, "Could not read the account's visits", exc)
        gaps.append(
            "the account's own visits could not be read, so nothing was picked by account "
            "or by date"
        )
        return []


def _by_recency(rows: Sequence[Any], limit: int) -> List[Tuple[str, Dict[str, Any]]]:
    """The account's most recent visits. `site_visits` already orders them."""
    return _from_visits(rows, limit)


def _by_date_distance(
    rows: Sequence[Any], around: Optional[str], limit: int
) -> List[Tuple[str, Dict[str, Any]]]:
    """The account's visits closest in time to this one, either side of it.

    Deliberately scoped to the account. Closest by date across the whole table
    would be a scan of 3.3 million rows on an unindexed column, and it would come
    back with strangers' photographs from the same afternoon -- which say nothing
    about whether this visit happened.
    """
    if not around:
        return []
    dated = [
        (abs(_ordinal(_day(getattr(row, "visit_date", None))) - _ordinal(around)), row)
        for row in rows
        if _day(getattr(row, "visit_date", None))
    ]
    dated.sort(key=lambda pair: pair[0])
    return _from_visits([row for _distance, row in dated], limit)


def _by_place(report, limit: int) -> List[Tuple[str, Dict[str, Any]]]:
    """The circle, nearest first, out of a ranking that has already been computed.

    Only candidates the corpus has actually read: `indexed` false is a visit
    inside the circle with no vector, and it is already counted on the report as
    `not_indexed`. Picking it here would only get it dropped again downstream.
    """
    if report is None or not getattr(report, "matches", None):
        return []
    inside = [
        one for one in report.matches
        if getattr(one, "indexed", False)
        and not getattr(one, "is_reference", False)
        and (getattr(getattr(one, "visit", None), "source_url", "") or "").strip()
    ]
    inside.sort(key=lambda one: (one.distance_m if one.distance_m is not None else 1e9))
    picked: List[Tuple[str, Dict[str, Any]]] = []
    for one in inside[: max(0, limit)]:
        visit = one.visit
        picked.append((
            (visit.source_url or "").strip(),
            {
                "image_id": one.image_id or "",
                "distance_m": one.distance_m,
                "visit": visit,
            },
        ))
    return picked


def _record_db_for_lookalikes():
    """The record database to keep look-alike pairs in, or None without one."""
    from app.core.record_db import get_record_db, record_db_enabled

    return get_record_db() if record_db_enabled() else None


def _remember_lookalikes(upload_image_id: str, hits) -> None:
    """Store the corpus search's 95%+ matches in `image_lookalikes` (see
    `lookalikes.remember`). One small write, only when there is a match that close."""
    from app.core import lookalikes

    db = _record_db_for_lookalikes()
    if db is not None:
        lookalikes.remember(db, upload_image_id, hits)


def _by_match(
    vector_store, upload_image_id: str, limit: int, gaps: List[str]
) -> List[Tuple[str, Dict[str, Any]]]:
    """The closest vectors in the whole corpus, circle or no circle.

    **Not limited to the area.** A photograph reused forty kilometres away is the
    case the thresholds and the geofence between them cannot see, and it is the
    one this bucket exists for. One exact scan of the local namespace; no call.

    Keyed by `source_url` off the vector's own metadata, because the id is a
    content hash and the link is what every other bucket is keyed on.
    """
    if vector_store is None or not upload_image_id or limit <= 0:
        return []
    reader = getattr(vector_store, "get_vector", None)
    if reader is None:
        return []
    try:
        vector = reader(upload_image_id)
    except Exception as exc:
        logger.warning("Could not read the upload's own vector: %s", exc)
        _read_error(gaps, "Could not read the upload's own vector", exc)
        vector = None
    if not vector:
        gaps.append(
            "the upload's own vector could not be read, so nothing was picked by similarity"
        )
        return []
    try:
        # One extra, because the upload finds itself.
        hits = vector_store.search(vector, top_k=max(1, limit) + 1) or []
    except Exception as exc:
        logger.warning("The corpus-wide match search failed: %s", exc)
        _read_error(gaps, 'The corpus-wide match search failed', exc)
        gaps.append("the corpus-wide similarity search failed, so nothing was picked by it")
        return []
    # The same matches, kept as look-alike pairs (95%+) for the Look-alike page, so
    # it is current without a separate run over the index. Never at the check's cost.
    try:
        _remember_lookalikes(upload_image_id, hits)
    except Exception as exc:  # noqa: BLE001 -- a missed pair is caught up by the button
        logger.warning("Could not keep the upload's look-alike pairs: %s", exc)

    picked: List[Tuple[str, Dict[str, Any]]] = []
    for doc_id, score, metadata in hits:
        if str(doc_id) == upload_image_id:
            continue
        link = str((metadata or {}).get("source_url") or "").strip()
        if not link:
            continue
        picked.append((link, {"image_id": str(doc_id), "similarity": score}))
        if len(picked) >= limit:
            break
    return picked


def _same_user_matches(settings) -> int:
    """The live rule set's `same_user_matches`. Never raises: the starting value
    when the rules cannot be read -- `active_rule_set` says so on its own."""
    from app.core.verdict_rules import setting

    try:
        from app.core.verdict_rule_store import active_rule_set

        return max(0, int(setting(active_rule_set(settings)[0], "same_user_matches") or 0))
    except Exception as exc:  # noqa: BLE001 -- a verdict must not fail on a setting
        logger.warning("Could not read same_user_matches from the rules: %s", exc)
        return max(0, int(setting(None, "same_user_matches") or 0))


def _by_user(
    visit_db, vector_store, url_store, upload: Candidate, limit: int, gaps: List[str]
) -> List[Tuple[str, Dict[str, Any]]]:
    """The uploading employee's own photos most like the upload, on any account.

    **The likeliest reuse is the uploader's own.** A field employee short of a
    photograph reaches first for one they took, at this site or another, and the
    corpus-wide search ranks that among everyone else's; this asks of their
    photos alone. Their links are one indexed read of the visit table; the
    scoring is the vector store's, over that set only.
    """
    if limit <= 0 or not upload.post_user or not upload.image_id:
        return []
    links_of = getattr(visit_db, "links_by_user", None)
    if links_of is None or vector_store is None or url_store is None:
        return []
    try:
        links = [link for link in links_of(upload.post_user) if link != upload.source_url]
        ids = url_store.image_ids_for_urls(links) or {} if links else {}
    except Exception as exc:
        logger.warning("Could not read the employee's own photos: %s", exc)
        gaps.append("the uploading employee's own photos could not be read, so none were picked")
        return []
    by_id: Dict[str, str] = {}
    for link in links:
        image_id = ids.get(link)
        if image_id and image_id != upload.image_id:
            by_id.setdefault(image_id, link)
    if not by_id:
        return []
    try:
        vector = vector_store.get_vector(upload.image_id)
        if not vector:
            return []
        nearest = getattr(vector_store, "nearest_among", None)
        if nearest is not None:
            hits = [(str(doc), float(score)) for doc, score, _meta in nearest(vector, list(by_id), limit)]
        else:
            vectors = vector_store.get_vectors(list(by_id)) or {}
            hits = sorted(((doc, _cosine(vector, held)) for doc, held in vectors.items() if held),
                          key=lambda hit: -hit[1])[:limit]
    except Exception as exc:
        logger.warning("Could not score the employee's own photos: %s", exc)
        gaps.append("the uploading employee's own photos could not be scored, so none were picked")
        return []
    return [(by_id[doc], {"image_id": doc, "similarity": score}) for doc, score in hits if doc in by_id]


def _by_identity(
    url_store, upload: Candidate, gaps: List[str]
) -> List[Tuple[str, Dict[str, Any]]]:
    """Every other link the upload's own bytes were filed under, oldest first.

    `image_id` is a hash of the bytes, so this is not a search: it is one indexed
    read of `image_urls`, and what comes back is the same file and nothing else.

    **None of the four buckets can be relied on to find it.** The match bucket
    skips the upload's own vector, and an identical file IS that vector -- the
    namespace holds one row per image, however many links resolve to it. So an
    earlier filing of the same file reached the verdict only when the account or
    the circle happened to pick its link, and both of those are read out of
    `dealerhistory`. The hole is open under a real upload whose first filing is
    on another account outside the circle, which is the finding this service
    exists for.
    """
    if url_store is None or not upload.image_id:
        return []
    reader = getattr(url_store, "for_image", None)
    if reader is None:
        return []
    try:
        rows = reader(upload.image_id) or []
    except Exception as exc:
        logger.warning("Could not read the other links onto the upload's bytes: %s", exc)
        _read_error(gaps, 'Could not read the other links onto', exc)
        gaps.append(
            "the URL log could not be read for other filings of this same file, so an "
            "identical photograph under another link would not have been found"
        )
        return []

    links: List[str] = []
    for row in rows:
        link = str((row or {}).get("source_url") or "").strip()
        if link and link != upload.source_url and link not in links:
            links.append(link)
    if len(links) > _IDENTITY_LIMIT:
        gaps.append(
            f"this same file is on record under {len(links)} other links; the "
            f"{_IDENTITY_LIMIT} earliest are set against it here"
        )
        links = links[:_IDENTITY_LIMIT]
    return [(link, {"image_id": upload.image_id}) for link in links]


def _previous_filings(upload: Candidate, settings, gaps: List[str]) -> List[Candidate]:
    """Find prior visits of the same bytes even when they reused the same URL.

    The current CRM visit must be known to avoid accusing a retry of its own
    filing. Historical URL mappings alone cannot prove which bytes were filed.
    """
    from app.core.record_db import record_db_enabled
    if upload.dh_id is None or not upload.image_id or not record_db_enabled(settings):
        return []
    try:
        from app.core.submission_verdict import SubmissionVerdictStore
        rows = SubmissionVerdictStore().db.select(
            "SELECT source_url, dealer_id, visit_date, dh_id FROM submission_verdicts "
            "WHERE image_id = %s AND dh_id IS NOT NULL AND dh_id <> %s "
            "AND source_url <> '' ORDER BY "
            "CASE WHEN dealer_id <> %s AND dealer_id <> '' THEN 0 ELSE 1 END, "
            "judged_at, subject LIMIT %s",
            (upload.image_id, upload.dh_id, upload.dealer_id or "", _IDENTITY_LIMIT),
        )
    except Exception as exc:
        _read_error(gaps, "Could not read earlier filings of this image", exc)
        gaps.append("earlier filings of this image could not be read")
        return []
    return [Candidate(
        index=0, source_url=row["source_url"], image_id=upload.image_id,
        buckets=[IDENTITY_BUCKET], same_image=True, similarity=1.0,
        dealer_id=row.get("dealer_id") or None, visit_date=_day(row.get("visit_date")),
        dh_id=row["dh_id"],
    ) for row in rows]


def _from_visits(rows: Sequence[Any], limit: int) -> List[Tuple[str, Dict[str, Any]]]:
    """Visit rows as (link, hint) pairs, skipping the ones with no photograph.

    A limit of 0 switches the bucket off and returns nothing. Guarded before the
    loop rather than inside it: checking after appending would let a bucket
    somebody deliberately turned off still contribute its first row.
    """
    if limit <= 0:
        return []
    picked: List[Tuple[str, Dict[str, Any]]] = []
    for row in rows:
        link = (getattr(row, "source_url", "") or "").strip()
        if not link:
            continue
        picked.append((link, {"visit": row}))
        if len(picked) >= limit:
            break
    return picked


def _claim(
    picks: Dict[str, Dict[str, Any]],
    bucket: str,
    found: Iterable[Tuple[str, Dict[str, Any]]],
) -> None:
    """Fold one bucket's picks in, keeping the union of labels and of hints.

    A link a second bucket also picked is not a second candidate -- it is one
    photograph with two reasons to be here, and both reasons are kept.
    """
    for link, hint in found:
        if not link:
            continue
        held = picks.setdefault(link, {"buckets": []})
        if bucket not in held["buckets"]:
            held["buckets"].append(bucket)
        for key, value in hint.items():
            if value is not None and held.get(key) is None:
                held[key] = value


# --- turning picks into candidates -----------------------------------------------


def _resolve_ids(url_store, picks: Dict[str, Dict[str, Any]], gaps: List[str]) -> Dict[str, str]:
    """link -> image_id, for everything picked. One query.

    A pick that already carries an id -- from the circle, or from the match
    search -- keeps it and is not looked up again.
    """
    known = {
        link: str(hint.get("image_id") or "")
        for link, hint in picks.items()
        if hint.get("image_id")
    }
    unknown = [link for link in picks if link not in known]
    if not unknown or url_store is None:
        return known
    try:
        found = url_store.image_ids_for_urls(unknown) or {}
    except Exception as exc:
        logger.warning("Could not resolve links to image ids: %s", exc)
        _read_error(gaps, 'Could not resolve links to image ids', exc)
        gaps.append(
            "the URL log could not be read, so photographs picked out of the visit table "
            "could not be matched to what the corpus holds"
        )
        return known
    known.update({link: str(value) for link, value in found.items() if value})
    return known


def _assemble(
    picks: Dict[str, Dict[str, Any]], ids: Dict[str, str], upload: Candidate
) -> List[Candidate]:
    """One `Candidate` per surviving pick, in bucket order.

    Ordered by which bucket found it first, so `nearest_match` hits -- the ones a
    circle could never have produced -- do not get pushed off the end by a busy
    account's routine visits when `CANDIDATE_MAX` bites.
    """
    built: List[Candidate] = []
    for link, hint in picks.items():
        visit = hint.get("visit")
        built.append(
            Candidate(
                index=0,
                source_url=link,
                image_id=ids.get(link, ""),
                buckets=list(hint.get("buckets") or []),
                similarity=hint.get("similarity"),
                distance_m=hint.get("distance_m"),
                visit_date=_day(getattr(visit, "visit_date", None)) if visit else None,
                dealer_id=(getattr(visit, "dealer_id", None) or None) if visit else None,
                post_user=(getattr(visit, "post_user", None) or None) if visit else None,
                same_image=bool(upload.image_id) and ids.get(link) == upload.image_id,
            )
        )
    order = {name: position for position, name in enumerate(BUCKETS)}
    # Ahead of the routine three: `CANDIDATE_MAX` cuts from the end, and the
    # candidates that settle the verdict for free must never be what it cuts.
    # The identical file first, then a hash hit, which is the next likeliest
    # finding -- and then the look-alikes from anywhere, which find a photograph
    # reused on another account. Until 2026-10-14 they sorted LAST, so once the
    # corpus was full the account's own visits, the nearest dates and the circle
    # filled the cap on their own and cut exactly the finding this bucket is for.
    order[IDENTITY_BUCKET] = -4
    order[NEAR_COPY_BUCKET] = -3
    # The uploader's own look-alikes next (2026-10-27): the likeliest reuse.
    order[SAME_USER_BUCKET] = -2
    order["nearest_match"] = -1
    built.sort(key=lambda one: min(
        (order.get(name, len(BUCKETS)) for name in one.buckets), default=len(BUCKETS)
    ))
    return built


def _dedup(candidates: Sequence[Candidate], upload: Candidate) -> List[Candidate]:
    """One row per photograph, not per link.

    Two links onto the same bytes are one photograph, and sending both would put
    the same questionnaire in front of the model twice at full price. The links
    are kept on the survivor's `buckets` reasoning by union, and the duplicate
    itself is not lost: `same_image` against the upload is the finding, and two
    candidates sharing an id with each other is not one.

    **Filings of the upload's own file are the exception, and every one is
    kept.** Each is a separate filing of this photograph, which account each was
    filed against is not known until the visit rows are attached, and
    `judgement.by_identity` names the worst of them -- folded into the first, a
    filing on another account would be hidden behind one on the same account.
    None of them costs anything: an identical file is settled without a call.
    """
    seen: Dict[str, Candidate] = {}
    out: List[Candidate] = []
    for candidate in candidates:
        if candidate.same_image:
            out.append(candidate)
            continue
        key = candidate.image_id or candidate.source_url
        held = seen.get(key)
        if held is None:
            seen[key] = candidate
            out.append(candidate)
            continue
        for bucket in candidate.buckets:
            if bucket not in held.buckets:
                held.buckets.append(bucket)
        if held.distance_m is None:
            held.distance_m = candidate.distance_m
        if held.similarity is None:
            held.similarity = candidate.similarity
    return out


def _drop_ruled_out(candidates: List[Candidate], store, settings, gaps: List[str]) -> List[Candidate]:
    """Leave out what was refused at intake or flagged and not cleared.

    One lookup for the whole set. When it cannot be read the set is kept whole and
    the failure is a read error, as an unread earlier filing is.
    """
    ids = {one.image_id for one in candidates if one.image_id}
    if not ids:
        return candidates
    if store is None:
        from app.core.record_db import record_db_enabled

        if not record_db_enabled(settings):
            return candidates
        from app.core.ruled_out import RuledOutStore

        store = RuledOutStore()
    try:
        found = store.lookup(ids)
    except Exception as exc:
        logger.warning("Could not read which candidates were refused or flagged: %s", exc)
        _read_error(gaps, "Could not read which candidates were refused or flagged", exc)
        gaps.append("refused or flagged photographs could not be told apart, so none was left out")
        return candidates
    kept = [one for one in candidates if not found.drops(one)]
    dropped = len(candidates) - len(kept)
    if dropped:
        gaps.append(
            f"{dropped} photograph(s) were left out because they were refused at intake, "
            f"or flagged as fraud and not cleared by head office"
        )
    return kept


# --- reading back what was already bought ----------------------------------------


def _score(
    candidates: Sequence[Candidate], upload: Candidate, vector_store, gaps: List[str]
) -> None:
    """The cosine for every candidate, from one batch read of stored vectors.

    The same `_cosine` `/compare` uses, so a similarity here and one on the Side
    by side screen are the same number on the same scale. A candidate the match
    bucket already scored keeps that score; the rest are computed here.

    Nothing is embedded. Every vector involved was paid for at ingestion.
    """
    wanted = [one for one in candidates if one.similarity is None and one.image_id]
    if not wanted or vector_store is None or not upload.image_id:
        return
    reader = getattr(vector_store, "get_vectors", None)
    if reader is None:
        return
    try:
        vectors = reader([upload.image_id, *{one.image_id for one in wanted}]) or {}
    except Exception as exc:
        logger.warning("Could not read the stored vectors: %s", exc)
        _read_error(gaps, 'Could not read the stored vectors', exc)
        gaps.append("the stored vectors could not be read, so the pair similarities are missing")
        return
    reference = vectors.get(upload.image_id)
    if not reference:
        gaps.append(
            "the upload's own vector is not in the local mirror, so the similarities below "
            "could not be computed"
        )
        return
    for candidate in wanted:
        held = vectors.get(candidate.image_id)
        if held:
            candidate.similarity = _cosine(reference, held)


def _attach_visits(
    candidates: Sequence[Candidate],
    upload: Candidate,
    visit_db,
    latitude: Optional[float],
    longitude: Optional[float],
    gaps: List[str],
    vector_store=None,
) -> None:
    """The match numbers off the visit rows: metres, days, same account, same user.

    One call to the cached `details_for_urls`, and only for the candidates the
    buckets did not already carry a row for -- the account's own visits arrive
    with theirs attached. A candidate whose link that call found on no CRM row
    takes its visit from our own record of it instead (`_filed_visits`).
    """
    if visit_db is None:
        gaps.append(
            "the visit table could not be read, so how far apart and how long apart these "
            "photographs were taken is not known"
        )
        return
    missing = [one.source_url for one in candidates if one.visit_date is None and one.dh_id is None]
    # Only these links were asked of the CRM. A candidate that arrived with its
    # row was never looked up, so its absence from `details` says nothing about
    # whether the CRM still has it.
    looked_up = set(missing)
    details: Dict[str, Any] = {}
    if missing:
        try:
            details.update(visit_db.details_for_urls(missing) or {})
        except Exception as exc:
            logger.warning("Could not read the candidates' visit rows: %s", exc)
            _read_error(gaps, "Could not read the candidates' visit rows", exc)
            gaps.append("some candidates' visit rows could not be read")
            # A lookup that failed found nothing missing: every link is unknown.
            looked_up = set()

    misses = [
        one for one in candidates
        if one.dh_id is None and one.image_id and one.source_url
        and one.source_url in looked_up and one.source_url not in details
    ]
    filed, unreadable = _filed_visits(misses, upload, visit_db, vector_store)

    rescued = 0
    for candidate in candidates:
        detail = details.get(candidate.source_url) if candidate.dh_id is None else None
        if detail is None and candidate.dh_id is None and candidate.source_url in filed:
            detail = filed[candidate.source_url]
            # The visit it was filed on, so it reads as that filing from here on.
            candidate.dh_id = detail.dh_id
            rescued += 1
        if detail is not None:
            candidate.visit_date = candidate.visit_date or _day(detail.visit_date)
            candidate.dealer_id = candidate.dealer_id or (detail.dealer_id or None)
            candidate.post_user = candidate.post_user or (detail.post_user or None)
        candidate.days_apart = _days_between(upload.visit_date, candidate.visit_date)
        candidate.same_dealer = _same(upload.dealer_id, candidate.dealer_id)
        candidate.same_user = _same(upload.post_user, candidate.post_user)
        if candidate.distance_m is None and latitude is not None and longitude is not None:
            fix = _fix(detail)
            if fix is not None:
                candidate.distance_m = round(
                    haversine_m(float(latitude), float(longitude), fix[0], fix[1]), 1
                )
    if unreadable:
        gaps.append(
            "some candidates are no longer on any CRM visit and our own record of them could "
            "not be read, so they were left without a visit"
        )
    if rescued:
        gaps.append(
            f"{rescued} candidate(s) are no longer on any CRM visit -- the visit was filed "
            f"again with another photo -- so their visit was read from our own record of them"
        )


def _filed_visits(
    candidates: Sequence[Candidate], upload: Candidate, visit_db, vector_store
) -> Tuple[Dict[str, VisitDetail], bool]:
    """The visit each re-filed candidate was on, by link, and whether a read failed.

    Filing a visit again overwrites `selfie_image_s3` on the same `dh_id`, so the
    replaced photograph's link is on no CRM row any more and `details_for_urls`
    finds nothing -- the candidate then has no account and `_of_kind` drops it.
    But a replaced photograph is still evidence (swapping it is how a reused one
    is hidden), and the metadata written at ingest still names the visit.

    A miss has other causes, so a record is believed only when the CRM bears out
    the re-filing: its `dh_id` still exists and now carries another photograph.
    A deleted test visit is gone outright, and resurrecting it
    would judge against a visit nobody filed. That check is one primary-key read
    for all of them -- never a lookup by link: `selfieimage_s3` is unindexed.

    A record naming the upload's own visit is never used. A retry overwrites its
    own visit's link, and reading the old one back would call the retry a repeat
    of its own photograph -- the accusation `_previous_filings`' `dh_id <> %s`
    exists to refuse.

    Never raises. The first failed read stops the rest -- a store that is down
    for one id is down for the next -- and is one warning and one note.
    """
    reader = getattr(vector_store, "get", None)
    current_links = getattr(visit_db, "links_of", None)
    if not candidates or reader is None or current_links is None:
        return {}, False
    own_visit = str(upload.dh_id).strip() if upload.dh_id is not None else None
    records: Dict[str, VisitDetail] = {}
    unreadable = False
    for candidate in candidates:
        try:
            meta = reader(candidate.image_id)
        except Exception as exc:
            logger.warning("Could not read %s from our own record: %s", candidate.image_id, exc)
            unreadable = True
            break
        detail = _filed_visit(meta, candidate)
        if detail is None or str(detail.dh_id) == own_visit:
            continue
        records[candidate.source_url] = detail
    if not records:
        return {}, unreadable
    try:
        now = current_links([one.dh_id for one in records.values()]) or {}
    except Exception as exc:
        logger.warning("Could not read the re-filed candidates' visits: %s", exc)
        return {}, True
    refiled = {}
    for link, detail in records.items():
        # '' is a visit with no photograph at all, which is not "filed again
        # with another photo"; the candidate's own link means it was never moved.
        held = (now.get(detail.dh_id) or "").strip()
        if held and held != link:
            refiled[link] = detail
    return refiled, unreadable


def _filed_visit(meta, candidate: "Candidate") -> Optional[VisitDetail]:
    """The visit our own vector record of a photograph says it was filed on.

    Trusted only when it is about this link and names both the account and the
    visit. The record is keyed by the image's content, so it can be about another
    link onto the same bytes -- that link's visit, not this one's; without an
    account the candidate would be dropped anyway; and without a `dh_id` the
    re-filing cannot be checked against the CRM.
    """
    if not meta:
        return None
    if str(meta.get("source_url") or "").strip() != candidate.source_url:
        return None
    dealer = str(meta.get("dealer_id") or "").strip()
    if not dealer:
        return None

    def _number(value):
        try:
            return float(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    try:
        dh_id = int(meta["dh_id"]) if meta.get("dh_id") not in (None, "") else None
    except (TypeError, ValueError):
        dh_id = None
    if dh_id is None:
        return None
    return VisitDetail(
        source_url=candidate.source_url,
        visit_date=meta.get("visit_date") or None,
        latitude=_number(meta.get("latitude")),
        longitude=_number(meta.get("longitude")),
        dealer_id=dealer,
        post_user=str(meta.get("post_user") or "").strip() or None,
        location=meta.get("location") or None,
        dh_id=dh_id,
    )


def _attach_scenes(
    candidates: Sequence[Candidate], upload: Candidate, scene_store, gaps: List[str]
) -> None:
    """All fifty-five fields, for the upload and every candidate, in one query.

    The whole questionnaire and not a subset. It is the evidence -- the only
    evidence, now that the pictures are not sent -- and choosing here which of its
    answers matter would be this module deciding the verdict in advance.
    """
    if scene_store is None:
        gaps.append("the scene table could not be read, so no questionnaire is in front of the model")
        return
    ids = [one.image_id for one in candidates if one.image_id]
    if upload.image_id:
        ids.append(upload.image_id)
    if not ids:
        return
    try:
        rows = scene_store.get_many(ids) or {}
    except Exception as exc:
        logger.warning("Could not read the stored questionnaires: %s", exc)
        _read_error(gaps, 'Could not read the stored questionnaires', exc)
        gaps.append("the stored questionnaires could not be read")
        return

    from app.core.image_fields import MODEL_FIELDS

    def _fields(image_id: str) -> Dict[str, Any]:
        row = rows.get(image_id)
        if not row:
            return {}
        # Only the names the row actually carries. A row written before a field
        # existed must read as silent on it, never as answered null.
        return {name: row[name] for name in MODEL_FIELDS if name in row}

    upload.fields = _fields(upload.image_id)
    if not upload.fields:
        gaps.append(
            "the upload's own questionnaire is not on file, so the judgement below rests on "
            "the similarities and the candidates' readings alone"
        )
    for candidate in candidates:
        candidate.fields = _fields(candidate.image_id)


# --- small helpers ---------------------------------------------------------------


def _same(left: Optional[str], right: Optional[str]) -> Optional[bool]:
    """Three-state. `unknown` is not `no`, and the difference is a finding."""
    if not left or not right:
        return None
    return str(left).strip() == str(right).strip()


def _fix(detail) -> Optional[Tuple[float, float]]:
    if detail is None or not getattr(detail, "has_fix", False):
        return None
    try:
        return float(detail.latitude), float(detail.longitude)
    except (TypeError, ValueError):
        return None


def _ordinal(day: Optional[str]) -> int:
    from datetime import datetime

    if not day:
        return 0
    try:
        return datetime.strptime(day, "%Y-%m-%d").toordinal()
    except ValueError:
        return 0


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 2)


def _close(timings: Dict[str, float], started: float) -> Dict[str, float]:
    timings["total"] = _ms(started)
    return timings


# --- the pixels ------------------------------------------------------------------


def frame_check(
    upload: Candidate, candidates: List[Candidate], settings, gaps: List[str], print_store=None
) -> List[Candidate]:
    """The pixel check on its own, for a caller that picked its candidates by hand.

    `/compare` judges one pair a reviewer chose; it never calls `gather`, and
    without this the Side by side screen -- where a person is asking exactly
    "is this the same photograph?" -- would be the one place the check did not
    run. Blocking, like `gather`.
    """
    if not _near_copy_on(settings, gaps):
        return candidates
    print_store = print_store if print_store is not None else _store("print", gaps)
    if print_store is None:
        return candidates
    budget = [max(0, int(settings.near_copy_fetch_max or 0))]
    upload_print = _upload_print(print_store, upload, settings, budget, gaps)
    if upload_print is None:
        return candidates
    return _check_frames(candidates, upload_print, print_store, settings, budget, gaps)


def _near_copy_on(settings, gaps: List[str]) -> bool:
    if not bool(settings.near_copy_enabled):
        return False
    from app.core.near_copy import available

    if available():
        return True
    gaps.append(
        "the near-copy check is on but OpenCV is not installed, so no candidate was checked "
        "for an edited copy"
    )
    return False


def _fetch_print(print_store, image_id: str, link: str, settings, *, keep: bool = True):
    """Download one photograph and print it, pixels and all. None on any failure.

    `image_prints` keeps hashes only, so this is how every line-up gets its
    pixels -- one photograph at a time, the same thumbnail `fingerprint` made at
    ingest. `keep` writes the hashes for a photograph with no row on file; a
    row already there is not written again on every verdict.

    `gather` runs in a worker thread, so the async fetcher gets a loop of its
    own. Called on a thread that already has one -- which no caller does --
    it declines rather than block that loop.
    """
    import asyncio

    from app.core.near_copy import fingerprint

    if not image_id or not link:
        return None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return None
    try:
        from app.core.image_fetch import fetch_image

        data, _mime = asyncio.run(fetch_image(link))
    except Exception as exc:  # noqa: BLE001 -- a photograph that will not download is unchecked
        logger.info("Could not fetch %s to print it: %s", link, exc)
        return None
    found = fingerprint(data, max_px=int(settings.near_copy_thumb_px))
    if found is None or not keep:
        return found
    try:
        print_store.put(image_id, link, found)
    except Exception as exc:  # noqa: BLE001 -- the print is still good for this verdict
        logger.warning("Could not keep the print of %s: %s", image_id, exc)
    return found


def _upload_print(print_store, upload: Candidate, settings, budget: List[int], gaps: List[str]):
    """The upload's print with its pixels: downloaded once now, since the record keeps hashes only."""
    if not upload.image_id:
        return None
    try:
        found = print_store.get_many([upload.image_id]).get(upload.image_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the upload's print: %s", exc)
        _read_error(gaps, "Could not read the upload's print", exc)
        gaps.append("the stored prints could not be read, so no candidate was checked for an edited copy")
        return None
    if found is not None and found.has_pixels:
        return found
    if not (upload.source_url or "").strip():
        return _kept_original_print(print_store, upload.image_id, settings, gaps, keep=found is None)
    if budget[0] <= 0:
        gaps.append("the upload was past NEAR_COPY_FETCH_MAX, so no candidate was checked for an edited copy")
        return None
    budget[0] -= 1
    fetched = _fetch_print(print_store, upload.image_id, upload.source_url, settings, keep=found is None)
    if fetched is None:
        gaps.append(
            "the upload could not be downloaded to line it up, so no candidate was checked for "
            "an edited copy"
        )
    return fetched


def _kept_original_print(print_store, image_id: str, settings, gaps: List[str], *, keep: bool):
    """The print of an upload queued with no link, from its kept original.

    A released challenge of a direct upload reaches the verdict with no link:
    `INTAKE_KEEP_ORIGINAL`'s copy in `image_intake_photos` is the only one. With
    the thumbnail gone from `image_prints`, that copy is where the pixels are.
    """
    from app.core.near_copy import fingerprint

    data = None
    try:
        from app.core.intake_photo import get_intake_photo_store

        data = get_intake_photo_store().original_for_image(image_id)
    except Exception as exc:  # noqa: BLE001 -- a read that fails is a gap like a missing copy
        logger.warning("Could not read the kept original of %s: %s", image_id, exc)
    found = fingerprint(data, max_px=int(settings.near_copy_thumb_px)) if data else None
    if found is None:
        gaps.append(
            "the upload has no link and no kept original, so no candidate was checked for an "
            "edited copy"
        )
        return None
    if keep:
        try:
            print_store.put(image_id, "", found)
        except Exception as exc:  # noqa: BLE001 -- the print is still good for this verdict
            logger.warning("Could not keep the print of %s: %s", image_id, exc)
    return found


def _by_print(print_store, upload_print, upload: Candidate, settings, gaps: List[str]):
    """Photographs whose hash is near the upload's in any turn or flip. Proposals only."""
    from app.core.near_copy import dihedral_hashes

    limit = int(settings.near_copy_hash_limit or 0)
    if upload_print is None or limit <= 0:
        return []
    try:
        hits = print_store.near(
            dihedral_hashes(upload_print.thumb),
            max_bits=int(settings.near_copy_hash_bits),
            exclude=upload.image_id,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("The print search failed: %s", exc)
        _read_error(gaps, 'The print search failed', exc)
        gaps.append(
            "the stored prints could not be searched, so a copy none of the four ways of "
            "looking picked could not be looked for"
        )
        return []
    return [(link, {"image_id": image_id}) for image_id, link, _bits in hits if link]


def _check_frames(
    candidates: List[Candidate], upload_print, print_store, settings, budget: List[int], gaps: List[str]
) -> List[Candidate]:
    """Line every candidate up against the upload, and drop hash hits that do not line up.

    Every candidate's photograph is downloaded for its pixels, one at a time --
    `image_prints` keeps hashes only. The account's own photographs go first
    when the budget is short: that is where a reused photograph is likeliest to
    come from, and the one place layer three is forbidden to look for
    resemblance.
    """
    from app.core.near_copy import match_many

    wanted = [one for one in candidates if one.image_id and not one.same_image]
    try:
        prints = print_store.get_many([one.image_id for one in wanted]) if wanted else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read the candidates' prints: %s", exc)
        _read_error(gaps, "Could not read the candidates' prints", exc)
        gaps.append("the stored prints could not be read, so no candidate was checked for an edited copy")
        return candidates
    on_file = set(prints)
    needed = [one for one in wanted if not (one.image_id in prints and prints[one.image_id].has_pixels)]
    needed.sort(key=lambda one: (one.same_dealer is not True, -(one.similarity or 0.0)))
    failed = over = skipped = in_a_row = 0
    for one in needed:
        # Each failed download can take the whole IMAGE_FETCH_TIMEOUT_SECONDS;
        # 31 of them would hold the job past QUEUE_STALE_AFTER_S and have it
        # claimed -- and the judge paid -- twice. Failures in a row mean S3 is
        # the problem, not the photograph.
        if in_a_row >= _FETCH_FAILURES_IN_A_ROW:
            skipped += 1
            continue
        if budget[0] <= 0:
            over += 1
            continue
        budget[0] -= 1
        found = _fetch_print(print_store, one.image_id, one.source_url, settings,
                             keep=one.image_id not in on_file)
        if found is None:
            failed += 1
            in_a_row += 1
        else:
            prints[one.image_id] = found
            in_a_row = 0

    lined_up = {one.image_id: prints[one.image_id] for one in wanted
                if one.image_id in prints and prints[one.image_id].has_pixels}
    results = match_many(
        upload_print,
        lined_up,
        min_points=int(settings.near_copy_min_points),
        min_agreement=float(settings.near_copy_min_agreement),
        max_perspective=float(settings.near_copy_max_perspective),
        view_agreement=float(settings.near_copy_view_agreement),
    )
    for one in wanted:
        found = results.get(one.image_id)
        if found is None:
            continue
        one.near_copy = found.verdict
        one.frame_points = found.points
        one.frame_agreement = found.agreement
        one.frame_perspective = found.perspective

    if failed:
        gaps.append(
            f"{failed} of the {len(wanted)} candidates could not be downloaded, so they were "
            f"not checked for an edited copy"
        )
    if over:
        gaps.append(
            f"{over} of the {len(wanted)} candidates were past NEAR_COPY_FETCH_MAX, so they were "
            f"not checked for an edited copy"
        )
    if skipped:
        gaps.append(
            f"{skipped} of the {len(wanted)} candidates were not tried after "
            f"{_FETCH_FAILURES_IN_A_ROW} downloads in a row failed, so they were not checked for "
            f"an edited copy"
        )
    # A hash hit that never got its pixels is dropped below like noise, but it
    # is not noise: it is the one photograph the search singled out.
    lost = [one for one in wanted if one.buckets == [NEAR_COPY_BUCKET] and one.image_id not in lined_up]
    if lost:
        gaps.append(
            f"{len(lost)} photograph(s) proposed by the hash search as a possible edited copy "
            f"could not be lined up, so they were not checked for an edited copy and were left out"
        )
    # The hash search only ever proposes. What it found and the pixels did not
    # bear out is noise, and it does not go in front of the model.
    return [
        one for one in candidates
        if not (one.buckets == [NEAR_COPY_BUCKET] and one.near_copy is None)
    ]


def _visit_db(gaps: List[str]):
    try:
        from app.core.visit_db import get_visit_db

        return get_visit_db()
    except Exception as exc:
        logger.warning("No visit database: %s", exc)
        _read_error(gaps, 'No visit database', exc)
        gaps.append("the visit table is not reachable from this install")
        return None


def _store(which: str, gaps: List[str]):
    try:
        if which == "url":
            from app.core.url_record import get_url_record_store

            return get_url_record_store()
        if which == "scene":
            from app.core.scene_record import get_scene_record_store

            return get_scene_record_store()
        if which == "print":
            from app.core.record_db import record_db_enabled

            if not record_db_enabled():
                gaps.append(
                    "there is no record database, so no print is on file and no candidate "
                    "was checked for an edited copy"
                )
                return None
            from app.core.print_record import get_print_record_store

            return get_print_record_store()
        from app.core.dealer_area import _vector_store

        return _vector_store()
    except Exception as exc:
        logger.warning("Could not open the %s store: %s", which, exc)
        _read_error(gaps, f"Could not open the {which} store", exc)
        gaps.append(f"the {which} store could not be opened")
        return None
