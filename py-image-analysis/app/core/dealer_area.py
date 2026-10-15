"""The area search: one dealer, a radius in metres, and the closest N selfies.

The question this answers is the one a reviewer asks about a dealer rather than
about a photograph: *of everything logged within N metres of this dealer, what
most resembles what this dealer's own visits look like?* A reused selfie moving
between neighbouring dealers, a field user photographing the same shopfront for
three different accounts, one picture doing service for a whole street -- those
are findings about a place, and until now the only way to reach them was to
check the photographs one at a time.

**Four steps, and only one of them is expensive.**

1. **Where is the dealer.** A dealer number is not a location, so the visits
   filed under it are read and reduced to a median fix -- see `median_fix` in
   app/core/visit_db.py on why a median and not a mean. A latitude and longitude
   typed in override it, for the dealer whose fixes are all bad.
2. **What is inside the circle.** A bounding box over `dealerhistory`, then an
   exact haversine to trim the box's corners back to a circle. This is the
   expensive step: neither coordinate column is indexed and both are `varchar`,
   so it is a full scan of 3.3M rows, about four seconds.
3. **What those images already are.** Every candidate link is looked up in
   `image_urls` for its `image_id`, and every id in `image_vectors` for its
   vector.
4. **Embed what is missing** -- and this one is *optional, priced and opted
   into*. See below.
5. **Rank.** Cosine against the dealer's reference vector, ordered by
   app/core/radix.py, top N returned. In one of four orders -- `score`,
   `distance`, `recent` or `oldest`, see `AREA_SORTS` -- because the same circle
   answers several different questions and the choice of order is which one is
   being asked. Each is one packed integer key, so the sort itself is unchanged.

**Steps 1 to 3 and 5 embed nothing, download nothing and call no model.** That
is the whole reason step 3 exists: the vectors already exist -- they were paid
for at ingestion -- and reading them back out of the local mirror costs one
query. `search_area` runs exactly those, and a candidate with no vector comes
back as `indexed: false`, counted and ranked nowhere.

**Step 4 is the one that spends, and it is two calls, not one.** Measured
against live `dealerhistory`, a circle is far bigger than the screen suggests:
the median dealer has 17 links inside 200 m and 80 inside 500 m, but the 90th
percentile is 289 and 1,155, and the busiest dealers reach 3,590 inside 200 m --
against a corpus overlap of nearly zero. Embedding that silently, per request,
is not a rounding error, so it is not silent:

* `plan_area` returns the counts and a price and spends nothing. `need_embed` is
  how many links in the circle have no vector, `estimated_cost_usd` what
  deriving them would cost, and `missing_links` exactly which ones.
* Only a second, explicit call embeds them, under an `app/core/budget.Budget`
  ceiling and in as many lanes as it asks for -- one by default, which is what
  every other batch path in this service runs at. The circle is the one batch
  that earns the choice: it is not a window a reviewer sized but every visit
  logged near one dealer, and each of them is an S3 download before it is a
  model call.
* It performs a **full ingest** -- image vector, vision probe, scene record --
  at $0.002828 an image, following `SCENE_ANALYSIS_ENABLED` like every other
  ingest in this service.

**Why full, when the ranking here never reads a scene answer.** Because the
alternative is a corpus with holes in it. The vector-only path is twenty-four
times cheaper and it writes a row into `image_vectors` with nothing behind it:
Ingest check, the scene browser and the match comparison all read the scene
record, and each would show a blank for an image this service claims to hold.
Filling it in afterwards means downloading the photograph again and paying for
the image embedding a second time, so the cheap path is only cheap until anyone
looks at what it wrote. An image is ingested once, properly, or not at all.

The binding constraint is not money. Gemini's free tier caps embeddings at
1,000 a day and a full ingest makes one embed call an image plus a
generateContent, so a 90th-percentile circle spends a large share of one day's
allowance and a busy dealer's exceeds it. That is what the ceiling and the count
are for.

An image the corpus already holds spends neither: `image_id` is a hash of the
bytes, so the same photograph arriving under a second link resolves to the id it
already has and `ingest_image` answers from the store. It reaches the report as
`embed_reused` rather than `embedded`, because nothing was bought for it.

**Both comparisons are exact.** The geofence is a haversine, not the box that
selected it, and the similarity is a dot product over every candidate rather
than an approximate-nearest-neighbour probe -- the candidate set is a few
hundred rows, so there is nothing to approximate for.
"""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.config import get_settings
from app.core import radix, visit_index
from app.core.geo import bounding_box, haversine_m
from app.core.visit_db import VisitDatabaseError, VisitDetail, get_visit_db, median_fix

logger = logging.getLogger(__name__)

__all__ = [
    "AREA_SORTS",
    "AreaSearchError",
    "AreaCandidate",
    "AreaReport",
    "ReferenceList",
    "ReferenceOption",
    "list_references",
    "plan_area",
    "rank_area",
    "score_candidates",
    "search_area",
    "sort_key",
]

# The orderings the circle can be read in, and what each one is for. All three
# rank the same list -- the candidates the corpus holds a vector for -- and
# differ only in which half of the packed key decides.
#
#   score     the default, and the question the search was built to answer:
#             what in this circle most resembles this dealer's own photograph.
#   distance  the circle read as a map. A reviewer checking one shopfront wants
#             the rows nearest the pin, whatever they scored.
#   recent    the circle read as a diary. A selfie reused this week is a live
#             problem; the same reuse two years ago is history.
#   oldest    the same diary from the other end -- where a reused photograph
#             first appeared, which is the row that dates the pattern.
#
# `recent` and `oldest` read the same field, and both directions are offered
# because a date sort with one direction answers half the question: "when did
# this start" and "is it still happening" are asked about the same circle.
#
# Ordering is a *ranking* choice, not a filter: `top_k` is applied after it, so
# the answer to "the nearest 10" and "the 10 most alike" are different rows, and
# both are honest answers to different questions.
AREA_SORTS: Tuple[str, ...] = ("score", "distance", "recent", "oldest")

# What breaks a tie in each, in the words the response reports it in. Every
# ordering states one, because ties are the expected input rather than an edge
# case -- a circle is full of visits filed on the same day, at the same metre,
# by the same handset.
SORT_TIEBREAK: Dict[str, str] = {
    "score": "distance ascending",
    "distance": "score descending",
    "recent": "score descending",
    "oldest": "score descending",
}

# One phrase each for the message on the response.
SORT_WORDS: Dict[str, str] = {
    "score": "similarity to the reference, nearest first within a tie",
    "distance": "distance from the centre, nearest first",
    "recent": "when the visit was logged, newest first",
    "oldest": "when the visit was logged, oldest first",
}

# The timestamp formats `dealerhistory` writes. Both columns are text, so this
# is parsing rather than reading -- see `_epoch`.
_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y",
)
_EPOCH = datetime(1970, 1, 1)


class AreaSearchError(RuntimeError):
    """The area search could not be answered. Carries a reason for the caller."""


class AreaReadError(AreaSearchError):
    """The CRM could not be READ while the circle was drawn: a failure to retry, not a gap."""


@dataclass
class AreaCandidate:
    """One visit inside the circle, and what is known about its photograph."""

    visit: VisitDetail
    distance_m: float
    image_id: Optional[str] = None
    score: Optional[float] = None
    # This link is the reference itself, found again inside its own circle.
    is_reference: bool = False
    # A different link carrying the same bytes as the reference. `image_id` is a
    # hash of the image, so equality here is identity of the photograph -- which
    # is the finding, not a coincidence.
    same_image: bool = False

    @property
    def indexed(self) -> bool:
        return bool(self.image_id) and self.score is not None


@dataclass
class AreaReport:
    """What one area search found, and what it had to do to find it."""

    dealer_id: str
    radius_m: float
    top_k: int
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    centre_source: str = "median"
    reference_url: Optional[str] = None
    reference_image_id: Optional[str] = None
    matches: List[AreaCandidate] = field(default_factory=list)
    dealer_visits: int = 0
    dealer_fixes: int = 0
    in_box: int = 0
    in_radius: int = 0
    scored: int = 0
    not_indexed: int = 0
    timings_ms: Dict[str, float] = field(default_factory=dict)
    # Which of `AREA_SORTS` the ranking is in. Held on the report rather than
    # passed to `rank_area` alone, because the two phases of an embedding search
    # are two calls and the order asked for in the first must survive into the
    # second -- a reviewer who asked for the nearest and got the most alike back
    # after paying for the embeddings has been answered a different question.
    sort_by: str = "score"
    sort: Dict[str, Any] = field(default_factory=dict)
    message: str = ""

    # --- the plan, and what acting on it would cost --------------------------
    #
    # `not_indexed` says how many links in the circle the corpus does not hold.
    # These say what to do about it. They are filled in by `plan_area` whether
    # or not anything is embedded, because the count is the thing the reviewer
    # is being asked to approve -- a screen that offered "embed the rest" without
    # saying how many that is, is asking for a signature on a blank cheque.
    need_embed: int = 0
    estimated_cost_usd: float = 0.0
    # Every link in the circle with no stored vector, newest first. Carried on
    # the report rather than recomputed, so the phase that spends money embeds
    # exactly the list the phase that quoted the price counted.
    missing_links: List[str] = field(default_factory=list)
    # True when the search stopped at the plan and returned counts instead of a
    # ranking. The screen reads this to decide whether it is showing an answer
    # or a quotation.
    planned: bool = False

    # --- and what acting on it actually did ----------------------------------
    embedded: int = 0
    # Links the circle had no vector for that turned out, once downloaded, to be
    # a photograph the corpus already holds under another link. `image_id` is a
    # hash of the bytes, so this is the same picture filed twice -- which in this
    # corpus is not a curiosity, it is the finding the service exists for. Held
    # apart from `embedded` because nothing was bought for these: the row is
    # written, the vector and the scene are read back, and the bill is zero.
    embed_reused: int = 0
    embed_failed: int = 0
    embed_skipped: int = 0
    # How many images the embed step actually ran at once. One unless a caller
    # asked for lanes, and reported rather than assumed: it is capped by the
    # length of the list, so a request for eight lanes over three links ran
    # three, and a screen that echoed the number asked for would be wrong.
    concurrency: int = 1
    spent_usd: float = 0.0

    # The working set: every visit inside the circle, ranked or not. Not part of
    # the response -- `matches` is the top K of it -- but `rank_area` needs the
    # whole list and the embed step needs to write image ids back onto it.
    candidates: List[AreaCandidate] = field(default_factory=list)
    # The dealer's own most recent link, held for the case where the reference
    # itself has to be embedded before anything can be scored against it.
    reference_candidate_url: Optional[str] = None
    # The unit vector every candidate is scored against. A working field: it is
    # read once, and the embed step needs it again to score what it just wrote.
    reference_vector: Optional[List[float]] = None


def plan_area(
    dealer_id: str,
    radius_m: float,
    top_k: int,
    *,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    reference_url: Optional[str] = None,
    sort_by: str = "score",
    allow_embed: bool = False,
    foreign_reference: bool = False,
    visit_db=None,
    url_store=None,
    vector_store=None,
    settings=None,
) -> AreaReport:
    """Everything free: find the circle, and say what ranking it would take.

    Steps 1 to 3 above plus the cosine, which costs nothing once the vectors are
    read. What it does *not* do is embed, so it can be called to quote a price
    before anything is spent -- `need_embed` is how many links in the circle the
    corpus does not hold and `estimated_cost_usd` what deriving them would cost.

    Synchronous by design, and called from a threadpool by the endpoint: every
    expensive thing it does is a blocking database driver, and wrapping those in
    coroutines would add an event loop to code that never awaits anything.

    `sort_by` is validated here and carried on the report rather than used here,
    because this function does not rank -- `rank_area` does, and it may be a
    separate call with an embedding step in between. One of `AREA_SORTS`.

    `foreign_reference` lets the pinned reference be a photograph that is NOT one
    of this dealer's visits. Off by default, and that default is the safe one: a
    link that belongs to nobody here is nearly always a mistake, and comparing a
    dealer's area against somebody else's photograph answers a question nobody
    asked. It is on for a **decoy** upload, where the photograph deliberately
    comes from outside `dealerhistory` -- a file off a phone, a test shot -- and
    the whole exercise is "what is filed near this dealer that looks like this".
    The reference is then embedded like any other unindexed one, so it still has
    to pass the front door before it can be compared against anything.

    `allow_embed` softens the two reference failures. Without it, a dealer whose
    photographs have never been ingested is an `AreaSearchError` -- there is
    nothing to compare against and no way to get it. With it, that is a plan
    rather than a refusal: the dealer's most recent link goes to the front of
    `missing_links`, and the caller embeds it before scoring. The flag does not
    embed anything itself; this function never calls a model.

    Raises `AreaSearchError` for the states that are not results -- no visits
    under that dealer number, no usable fix to centre on, no visit database
    configured, and (unless `allow_embed`) no indexed photograph to compare
    against. Each is a different thing for the reviewer to do next, so each says
    which one it is rather than returning an empty list.
    """
    settings = settings or get_settings()
    visits = visit_db or get_visit_db()
    urls = url_store if url_store is not None else _url_store()
    vectors = vector_store if vector_store is not None else _vector_store()

    # Before the scans, not after: an ordering nobody offers is a typo, and
    # eight seconds of `dealerhistory` is a lot to spend discovering one.
    order = normalise_sort(sort_by)

    radius = float(radius_m)
    ceiling = float(settings.area_max_radius_m)
    if radius <= 0:
        raise AreaSearchError("The radius must be more than zero metres")
    if radius > ceiling:
        raise AreaSearchError(
            f"{radius:.0f} m is beyond the {ceiling:.0f} m ceiling (AREA_MAX_RADIUS_M). "
            "A wider box selects more of the table than the exact pass can afford to measure."
        )

    report = AreaReport(
        dealer_id=str(dealer_id).strip(), radius_m=radius, top_k=int(top_k), sort_by=order
    )
    timings: Dict[str, float] = {}

    # --- 1. the dealer, and where it is --------------------------------------
    #
    # Read even when coordinates were typed in. The centre is only half of what
    # this gives: the other half is the dealer's own photographs, which are what
    # every candidate is scored against, and there is no second source for them.
    started = time.perf_counter()
    try:
        dealer_visits = visits.fixes_for_dealer(report.dealer_id)
    except VisitDatabaseError as exc:
        raise AreaReadError(str(exc)) from None
    timings["dealer_scan"] = _ms(started)

    if not dealer_visits:
        raise AreaSearchError(
            f"No visit in {settings.db_table} is logged against dealer {report.dealer_id!r}."
        )
    report.dealer_visits = len(dealer_visits)
    report.dealer_fixes = sum(1 for visit in dealer_visits if visit.has_fix)

    if latitude is not None and longitude is not None:
        centre: Optional[Tuple[float, float]] = (float(latitude), float(longitude))
        report.centre_source = "manual"
    else:
        centre = median_fix(dealer_visits)
        report.centre_source = "median"
    if centre is None:
        raise AreaSearchError(
            f"Dealer {report.dealer_id!r} has {report.dealer_visits} visit(s) but not one "
            "carries a usable GPS fix, so there is no point to search around. "
            "Type a latitude and longitude to search anyway."
        )
    report.latitude, report.longitude = centre

    # --- 2. the reference photograph -----------------------------------------
    #
    # The dealer's own most recent indexed selfie, unless one was named. It is
    # the query, and it is one this service has already paid for: its vector is
    # read from the mirror, never re-derived.
    started = time.perf_counter()
    dealer_links = [visit.source_url for visit in dealer_visits]
    dealer_ids = urls.image_ids_for_urls(dealer_links)
    reference_id: Optional[str] = None
    pinned: Optional[str] = None
    if reference_url:
        pinned = str(reference_url).strip()
        reference_id = dealer_ids.get(pinned)
        if not reference_id:
            # Two different failures wearing one message until now. A link that
            # is not this dealer's visit at all is a mistake and stays a refusal;
            # a link that *is* one of this dealer's visits but has never been
            # ingested is a plan, because the reviewer picked it off a list this
            # service drew and the answer to "that one has no vector yet" is to
            # quote deriving it, not to reject the choice.
            if pinned not in {(link or "").strip() for link in dealer_links} and not foreign_reference:
                raise AreaSearchError(
                    f"{pinned} is not a visit of dealer {report.dealer_id!r}, so it cannot be "
                    "the photograph this dealer's area is compared against."
                )
            if not allow_embed:
                raise AreaSearchError(
                    f"{pinned} is a visit of dealer {report.dealer_id!r} but has never been "
                    "ingested, so there is no stored vector to compare against. Ingest it "
                    "first, or pick a reference that is already in the corpus."
                )
        report.reference_url = pinned
    else:
        # `fixes_for_dealer` returns newest first, so the first indexed link is
        # the most recent one -- the photograph that best describes what this
        # dealer's visits currently look like.
        for visit in dealer_visits:
            found = dealer_ids.get(visit.source_url)
            if found:
                reference_id, report.reference_url = found, visit.source_url
                break
    # The dealer's newest link, whatever its state. It is the reference of last
    # resort: when nothing of this dealer's is in the corpus, this is the one
    # the embed step derives so that the circle has something to be scored
    # against. `fixes_for_dealer` returns newest first, so the first link is it.
    for visit in dealer_visits:
        if visit.source_url and visit.source_url.strip():
            report.reference_candidate_url = visit.source_url.strip()
            break
    if pinned and not reference_id:
        # A named reference outranks the newest link. The reviewer chose this
        # photograph; deriving a different one and comparing the area against it
        # would answer a question nobody asked.
        report.reference_candidate_url = pinned

    if not reference_id:
        if not allow_embed:
            raise AreaSearchError(
                f"None of dealer {report.dealer_id!r}'s {report.dealer_visits} visit(s) has been "
                "indexed, so there is nothing to compare the area against. Ingest one first."
            )
        if not report.reference_candidate_url:
            raise AreaSearchError(
                f"None of dealer {report.dealer_id!r}'s {report.dealer_visits} visit(s) carries "
                "a photograph link, so there is nothing to embed and nothing to compare against."
            )
        report.reference_url = report.reference_candidate_url

    reference_vector = (
        vectors.get_vectors([reference_id]).get(reference_id) if reference_id else None
    )
    if reference_id and not reference_vector and not allow_embed:
        raise AreaSearchError(
            f"{report.reference_url} is logged as indexed under {reference_id}, but no "
            "vector for it is in `image_vectors`. Re-ingest the link, or pick another "
            "reference."
        )
    if reference_vector:
        report.reference_image_id = reference_id
        report.reference_vector = _unit(reference_vector)
    else:
        # Logged as ingested but with no vector stored, or never ingested at
        # all. Either
        # way the vector has to be derived before anything can be ranked, and
        # the link -- not the id -- is what the embed step works from.
        report.reference_candidate_url = report.reference_url
    timings["reference"] = _ms(started)

    # --- 3. the circle -------------------------------------------------------
    started = time.perf_counter()
    min_lat, max_lat, min_lon, max_lon = bounding_box(report.latitude, report.longitude, radius)
    try:
        # Through the visit location index when it is complete -- a lookup in our
        # own databases -- and the CRM's own scan of 3.4M rows only when it is
        # not. The rows are the same either way. See app/core/visit_index.py.
        boxed = visit_index.visits_in_box(
            visits, min_lat, max_lat, min_lon, max_lon, limit=int(settings.area_box_max_rows)
        )
    except VisitDatabaseError as exc:
        raise AreaReadError(str(exc)) from None
    timings["box_scan"] = _ms(started)
    report.in_box = len(boxed)

    reference_link = (report.reference_url or "").strip()
    candidates: List[AreaCandidate] = []
    for visit in boxed:
        if not visit.has_fix:
            continue
        # The exact distance, which is what trims the box back to a circle: a
        # bounding box over-selects by about 27% at the corners, and every one of
        # those rows is outside the radius the reviewer asked for.
        distance = haversine_m(report.latitude, report.longitude, visit.latitude, visit.longitude)
        if distance > radius:
            continue
        candidates.append(
            AreaCandidate(
                visit=visit,
                distance_m=round(distance, 1),
                is_reference=visit.source_url.strip() == reference_link,
            )
        )
    report.in_radius = len(candidates)

    # --- 4. what those images are, and how alike they are --------------------
    started = time.perf_counter()
    found_ids = urls.image_ids_for_urls([c.visit.source_url for c in candidates])
    stored = vectors.get_vectors(set(found_ids.values()))
    timings["vectors"] = _ms(started)

    for candidate in candidates:
        image_id = found_ids.get(candidate.visit.source_url)
        if not image_id:
            continue
        candidate.image_id = image_id
        candidate.same_image = bool(reference_id) and image_id == reference_id
        vector = stored.get(image_id)
        if not vector:
            continue
        candidate.score = _cosine(report.reference_vector, vector) if report.reference_vector else None

    report.candidates = candidates
    report.timings_ms = {name: round(value, 2) for name, value in timings.items()}
    _count(report)
    return report


def _count(report: AreaReport) -> None:
    """Recount what is ranked and what is not, and price the difference.

    Called after the plan and again after any embedding, because both change
    the same two numbers. `missing_links` is deduplicated and ordered exactly as
    the circle was -- newest first -- so the list quoted is the list embedded,
    and the reference, if it needs deriving, leads it: nothing else can be
    scored until it exists.
    """
    scored = [candidate for candidate in report.candidates if candidate.indexed]
    report.scored = len(scored)
    report.not_indexed = len(report.candidates) - len(scored)

    missing: List[str] = []
    seen = set()
    if report.reference_vector is None and report.reference_candidate_url:
        missing.append(report.reference_candidate_url)
        seen.add(report.reference_candidate_url)
    for candidate in report.candidates:
        if candidate.indexed:
            continue
        link = (candidate.visit.source_url or "").strip()
        if link and link not in seen:
            missing.append(link)
            seen.add(link)
    report.missing_links = missing
    report.need_embed = len(missing)
    # Eight places, not the usual six: on an install with the probe switched off
    # one image costs $0.0001161, and rounding a per-image price to six would
    # quote it as $0.000116 -- a 0.1% error that compounds over a
    # four-thousand-link circle.
    report.estimated_cost_usd = round(len(missing) * _per_image_cost(), 8)


def _per_image_cost() -> float:
    """What one image costs to ingest, from the same arithmetic the ceiling uses
    -- so the price quoted here and the price enforced there cannot drift apart.

    A full ingest: image vector, vision probe and scene record, $0.002828 an
    image. Not the $0.0001161 vector-only path this once quoted, because that
    path leaves a row in `image_vectors` with no scene record behind it and
    every other screen in this service reads one.

    Read off `SCENE_ANALYSIS_ENABLED` rather than assumed, because an install
    with no vision client will not run the probe and must not be quoted for it.
    """
    from app.core.budget import expected_image_cost

    settings = get_settings()
    return expected_image_cost(settings, with_scene=bool(settings.scene_analysis_enabled))


@dataclass
class ReferenceOption:
    """One of this dealer's own photographs, offered as the thing to compare against."""

    visit: VisitDetail
    image_id: Optional[str] = None
    # A vector for it is in the local mirror, so choosing it costs nothing. False
    # means the search would have to ingest it first -- allowed, quoted, and not
    # the same as unusable.
    indexed: bool = False
    # The one the search picks when nobody names a reference: the newest with a
    # stored vector. Marked rather than merely ordered first, because after a
    # reviewer scrolls the list the default is no longer at the top of the view.
    is_default: bool = False


@dataclass
class ReferenceList:
    """Which of a dealer's photographs the area can be compared against."""

    dealer_id: str
    options: List[ReferenceOption] = field(default_factory=list)
    dealer_visits: int = 0
    indexed: int = 0
    truncated: bool = False
    timings_ms: Dict[str, float] = field(default_factory=dict)
    message: str = ""


def list_references(
    dealer_id: str,
    limit: int = 100,
    *,
    visit_db=None,
    url_store=None,
    vector_store=None,
    settings=None,
) -> ReferenceList:
    """This dealer's own visits, newest first, and what the corpus holds of each.

    The search compares an area against *one* of the dealer's photographs, and
    until now naming a different one meant typing an S3 link from memory. This
    is that list: every visit filed under the dealer number, each with its
    `image_id` if it has one and a flag for whether a vector is actually stored,
    so a screen can show the choice instead of asking for it.

    **It embeds nothing and downloads nothing.** One unindexed scan of
    `dealerhistory` for the dealer's rows -- the same four seconds the search
    itself pays for step 1 -- then two local queries against `image_urls` and
    `image_vectors`. The photographs themselves are never fetched; the links go
    to the screen and the browser loads them from S3, which is where they live.

    Deduplicated by link, because the same selfie can be filed on more than one
    visit row and offering it twice would be a choice between two identical
    things. The first occurrence wins, which is the most recent -- see
    `fixes_for_dealer`, which orders newest first.

    `limit` is passed to the scan, so a dealer with a thousand visits is a
    thousand-row read and not a 3.3M-row one twice over.
    """
    settings = settings or get_settings()
    visits = visit_db or get_visit_db()
    urls = url_store if url_store is not None else _url_store()
    vectors = vector_store if vector_store is not None else _vector_store()

    wanted = str(dealer_id or "").strip()
    if not wanted:
        raise AreaSearchError("Supply a dealer number")

    capped = max(1, int(limit))
    report = ReferenceList(dealer_id=wanted)
    timings: Dict[str, float] = {}

    started = time.perf_counter()
    try:
        # One more than asked for, which is how `truncated` can be honest about
        # there being more without a second query to count them.
        found = visits.fixes_for_dealer(wanted, limit=capped + 1)
    except VisitDatabaseError as exc:
        raise AreaSearchError(str(exc)) from None
    timings["dealer_scan"] = _ms(started)

    if not found:
        raise AreaSearchError(
            f"No visit in {settings.db_table} is logged against dealer {wanted!r}."
        )

    seen = set()
    unique: List[VisitDetail] = []
    for visit in found:
        link = (visit.source_url or "").strip()
        if not link or link in seen:
            continue
        seen.add(link)
        unique.append(visit)
    report.dealer_visits = len(unique)
    report.truncated = len(unique) > capped
    unique = unique[:capped]

    started = time.perf_counter()
    links = [visit.source_url for visit in unique]
    found_ids = urls.image_ids_for_urls(links)
    stored = vectors.get_vectors(set(found_ids.values()))
    timings["vectors"] = _ms(started)

    for visit in unique:
        image_id = found_ids.get(visit.source_url)
        report.options.append(
            ReferenceOption(
                visit=visit,
                image_id=image_id,
                indexed=bool(image_id) and bool(stored.get(image_id)),
            )
        )

    report.indexed = sum(1 for option in report.options if option.indexed)
    # The same choice `plan_area` makes with no `reference_url`: the newest one
    # the corpus already holds. Nothing is marked when the corpus holds none of
    # them -- the search would then have to ingest one, and saying which it would
    # pick is `plan_area`'s answer to give, not this list's.
    for option in report.options:
        if option.indexed:
            option.is_default = True
            break

    report.timings_ms = {name: round(value, 2) for name, value in timings.items()}
    report.message = _reference_message(report)
    return report


def _reference_message(report: ReferenceList) -> str:
    """One sentence saying what there is to choose from."""
    more = " (the most recent; there are more)" if report.truncated else ""
    if not report.indexed:
        return (
            f"Dealer {report.dealer_id} has {report.dealer_visits} photograph(s){more}, and the "
            "corpus holds none of them. Picking one searches the area only after ingesting it, "
            "which the search quotes before it spends."
        )
    return (
        f"Dealer {report.dealer_id} has {report.dealer_visits} photograph(s){more}; "
        f"{report.indexed} are in the corpus and can be compared against for nothing. "
        "The rest would have to be ingested first."
    )


def normalise_sort(sort_by: Optional[str]) -> str:
    """One of `AREA_SORTS`, or a stated refusal.

    Checked before anything is read, so a mistyped ordering costs nothing: the
    two scans behind this search are eight seconds of somebody else's database,
    and spending them to answer with an order nobody asked for -- or to fail
    after them -- is worse than saying so first.
    """
    wanted = (sort_by or "score").strip().lower()
    if wanted not in AREA_SORTS:
        raise AreaSearchError(
            f"{sort_by!r} is not an ordering this search knows. "
            f"Use one of: {', '.join(AREA_SORTS)}."
        )
    return wanted


def _epoch(candidate: AreaCandidate) -> Optional[float]:
    """When this visit was logged, in seconds since 1970, or None if nobody said.

    `entry_timestamp` first and `visit_date` second: the timestamp is when the
    app filed the row and carries a time of day, while the date is what the
    field user typed and is a day at best. Both columns are text in
    `dealerhistory`, so this parses rather than reads, and a value in none of
    the known shapes is None -- which `radix.recency` sends to the bottom, the
    same place an unknown distance goes.

    Measured against a fixed epoch rather than `datetime.timestamp()`, which
    reads the machine's timezone: the ordering must not change because the
    server moved, and only the relative order of these numbers is ever used.
    """
    for raw in (candidate.visit.entry_timestamp, candidate.visit.visit_date):
        text = str(raw or "").strip()
        if not text:
            continue
        # Fractional seconds and a trailing zone marker are noise at minute
        # resolution, and neither belongs to any format below.
        text = text.replace("Z", "").split(".")[0].strip()
        for shape in _TIME_FORMATS:
            try:
                return (datetime.strptime(text, shape) - _EPOCH).total_seconds()
            except ValueError:
                continue
    return None


def sort_key(sort_by: str) -> Tuple[Callable[[AreaCandidate], int], int]:
    """The packed integer key one ordering ranks by, and its ceiling.

    Every ordering is the same shape -- a deciding half and a tie-breaking half,
    both higher-is-better, both bounded -- so the choice of ordering is a choice
    of which two halves go into `radix.pack`, and not a second sort or a
    different algorithm. See `AREA_SORTS` for what each is for.
    """
    order = normalise_sort(sort_by)

    def score_digits(candidate: AreaCandidate) -> int:
        return radix.quantise(candidate.score or 0.0)

    def near_digits(candidate: AreaCandidate) -> int:
        return radix.nearness(candidate.distance_m)

    if order == "distance":
        return radix.pack(
            near_digits,
            score_digits,
            primary_max=radix.TIEBREAK_MAX,
            secondary_max=radix.SCALE,
        )
    if order in ("recent", "oldest"):
        # The same field, read from both ends. `oldness` is not the negation of
        # `recency`: an undated row takes the bottom of either, so it never
        # leads the oldest-first list on the strength of a blank column.
        direction = radix.recency if order == "recent" else radix.oldness
        return radix.pack(
            lambda candidate: direction(_epoch(candidate)),
            score_digits,
            primary_max=radix.TIME_MAX,
            secondary_max=radix.SCALE,
        )
    return radix.packed_key(
        lambda candidate: candidate.score or 0.0,
        lambda candidate: candidate.distance_m,
    )


def rank_area(report: AreaReport, sort_by: Optional[str] = None) -> AreaReport:
    """Order what has a score, take the top K, and say what happened.

    Split from `plan_area` because between the two sits the only step that can
    spend money. Everything here is arithmetic over vectors already in hand.

    `sort_by` overrides the ordering the report was planned with, and is how a
    caller re-ranks a circle it has already read. Omitted, the report's own
    `sort_by` is used -- which is what the endpoint does, so that the ordering
    asked for before the embedding step is the ordering after it.
    """
    order = normalise_sort(sort_by if sort_by is not None else report.sort_by)
    report.sort_by = order
    scored = [candidate for candidate in report.candidates if candidate.indexed]
    key, ceiling = sort_key(order)
    started = time.perf_counter()
    ranked, sort_report = radix.benchmark(scored, key, ceiling, report.top_k)
    report.timings_ms["rank"] = round(_ms(started), 2)

    report.matches = ranked
    sort_report["sort_by"] = order
    sort_report["tiebreak"] = SORT_TIEBREAK[order]
    report.sort = sort_report
    report.message = _message(report)

    if not sort_report.get("agrees_with_heapq", True):
        # Never seen, and it must not pass quietly if it ever is: it would mean
        # the ranking on screen is not the ranking the scores imply.
        logger.error(
            "Radix ranking disagreed with the reference selection for dealer %s", report.dealer_id
        )
    return report


def score_candidates(report: AreaReport, *, url_store=None, vector_store=None) -> AreaReport:
    """Re-read the mirror for links that had no vector, and score what is new.

    The other half of the embed step. Embedding writes to `image_urls` and
    `image_vectors`; this is what turns those writes into scores, and it asks
    only about the candidates still unscored -- an already-ranked row is not
    re-read to be given the same number twice.
    """
    urls = url_store if url_store is not None else _url_store()
    vectors = vector_store if vector_store is not None else _vector_store()

    pending = [c for c in report.candidates if not c.indexed]
    if not pending and report.reference_vector is not None:
        _count(report)
        return report

    if report.reference_vector is None and report.reference_candidate_url:
        found = urls.image_ids_for_urls([report.reference_candidate_url])
        reference_id = found.get(report.reference_candidate_url)
        if reference_id:
            vector = vectors.get_vectors([reference_id]).get(reference_id)
            if vector:
                report.reference_image_id = reference_id
                report.reference_url = report.reference_candidate_url
                report.reference_vector = _unit(vector)
                # Everything already scored was scored against nothing, because
                # there was no reference when the plan ran. Score them now.
                pending = list(report.candidates)

    if report.reference_vector is None:
        _count(report)
        return report

    found_ids = urls.image_ids_for_urls([c.visit.source_url for c in pending])
    stored = vectors.get_vectors(set(found_ids.values()))
    for candidate in pending:
        image_id = found_ids.get(candidate.visit.source_url)
        if not image_id:
            continue
        candidate.image_id = image_id
        candidate.same_image = image_id == report.reference_image_id
        vector = stored.get(image_id)
        if vector:
            candidate.score = _cosine(report.reference_vector, vector)

    _count(report)
    return report


def search_area(
    dealer_id: str,
    radius_m: float,
    top_k: int,
    *,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    reference_url: Optional[str] = None,
    sort_by: str = "score",
    visit_db=None,
    url_store=None,
    vector_store=None,
    settings=None,
) -> AreaReport:
    """The whole search over what the corpus already holds, embedding nothing.

    `plan_area` then `rank_area`, which is the pair the screen runs when the
    reviewer has not asked to derive anything. Kept as one call because that is
    what it is from the outside, and because nothing about it spends money.
    """
    report = plan_area(
        dealer_id,
        radius_m,
        top_k,
        latitude=latitude,
        longitude=longitude,
        reference_url=reference_url,
        sort_by=sort_by,
        visit_db=visit_db,
        url_store=url_store,
        vector_store=vector_store,
        settings=settings,
    )
    return rank_area(report)


def plan_message(report: AreaReport) -> str:
    """One sentence quoting the job, for a plan that has spent nothing yet."""
    where = (
        "at the coordinates given"
        if report.centre_source == "manual"
        else f"at the median of {report.dealer_fixes} fix(es)"
    )
    if not report.in_radius:
        return (
            f"Nothing is logged within {report.radius_m:.0f} m of dealer {report.dealer_id} "
            f"({where}). {report.in_box} row(s) fell in the bounding box and none survived the "
            "exact distance, so there is nothing to embed."
        )
    if not report.need_embed:
        return (
            f"{report.in_radius} visit(s) within {report.radius_m:.0f} m of dealer "
            f"{report.dealer_id} ({where}), and the corpus already holds every one of them. "
            "Nothing needs embedding; run the search."
        )
    reference_note = (
        " One of those is this dealer's own reference photograph, which has to be derived first."
        if report.reference_vector is None
        else ""
    )
    return (
        f"{report.in_radius} visit(s) within {report.radius_m:.0f} m of dealer "
        f"{report.dealer_id} ({where}). {report.scored} are already in the corpus; "
        f"{report.need_embed} are not and would cost about "
        f"${report.estimated_cost_usd:.4f} to embed.{reference_note} "
        "Nothing has been spent yet."
    )


def _message(report: AreaReport) -> str:
    """One sentence saying what was searched and what came back."""
    where = (
        "at the coordinates given"
        if report.centre_source == "manual"
        else f"at the median of {report.dealer_fixes} fix(es)"
    )
    spent = (
        f" {report.embedded} were embedded for this search at a cost of ${report.spent_usd:.4f}."
        if report.embedded
        else ""
    )
    if report.embed_reused:
        # Said out loud rather than folded into `embedded`: these are photographs
        # the corpus already held under a different link, which is the finding
        # this service exists for, and nothing was bought for any of them.
        spent += (
            f" {report.embed_reused} turned out to be photograph(s) already held under "
            f"another link, so nothing was spent on them."
        )
    stopped = (
        f" {report.embed_skipped} more were left unembedded by the cost ceiling."
        if report.embed_skipped
        else ""
    )
    if not report.in_radius:
        return (
            f"Nothing is logged within {report.radius_m:.0f} m of dealer {report.dealer_id} "
            f"({where}). {report.in_box} row(s) fell in the bounding box and none survived the "
            "exact distance."
        )
    if not report.scored:
        return (
            f"{report.in_radius} visit(s) within {report.radius_m:.0f} m of dealer "
            f"{report.dealer_id} ({where}), but none of them is in the corpus, so there is "
            f"nothing to compare. Ingest them first.{spent}{stopped}"
        )
    # The best score in the circle, not the score of the first row: under any
    # ordering but `score` the leading row is the nearest or the newest, and
    # reporting its similarity as "the closest scored" would be false.
    best = max(
        (
            candidate.score
            for candidate in report.candidates
            if candidate.indexed and candidate.score is not None
        ),
        default=None,
    )
    closest = (
        f" the closest scored {best:.4f} against {report.reference_image_id};"
        if best is not None
        else ""
    )
    return (
        f"{report.scored} of {report.in_radius} visit(s) within {report.radius_m:.0f} m of dealer "
        f"{report.dealer_id} ({where}) are indexed;{closest} ordered by "
        f"{SORT_WORDS[report.sort_by]}. "
        f"{report.not_indexed} in the circle are not in the corpus and were not ranked."
        f"{spent}{stopped}"
    )


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def _unit(values: List[float]) -> List[float]:
    """A vector scaled to unit length.

    Stored vectors are already unit length -- `_l2_normalize` in
    app/core/gemini_client.py -- so this is a guard rather than a correction, and
    it is the guard that lets `_cosine` below be a plain dot product over the
    candidates instead of a division per row.
    """
    total = sum(value * value for value in values) ** 0.5
    if total <= 0:
        raise AreaSearchError("The reference vector has no direction; it cannot rank anything.")
    return [value / total for value in values]


def _cosine(query: List[float], other: List[float]) -> Optional[float]:
    """Cosine similarity, clamped to [0, 1] on the same scale the search uses.

    None when the widths disagree, which is a vector left over from before an
    `EMBEDDING_DIMENSION` change: it cannot be compared with this query at all,
    and scoring it as 0 would rank it as "looks nothing like" rather than
    "cannot be compared".
    """
    if len(query) != len(other):
        return None
    total = sum(value * value for value in other) ** 0.5
    if total <= 0:
        return 0.0
    dot = sum(a * b for a, b in zip(query, other))
    return max(0.0, min(1.0, dot / total))


def _url_store():
    from app.core.url_record import UrlRecordStore

    return UrlRecordStore()


def _vector_store():
    """`image_vectors`, asked for by name rather than through `get_vector_store`.

    This search needs the stored vectors themselves, not a ranked list of hits,
    so it wants the concrete store and its `get_vectors`. Naming it also
    survives a second backend being added beside it later -- an ANN index that
    ranks would still not hand back values.
    """
    from app.core.vector_store_pg import PgVectorStore

    return PgVectorStore()
