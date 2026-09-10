"""LSD radix sort, and the measurement that says whether it was worth it.

The area search ranks candidates by similarity and reports the nearest N. That
is a *selection*, not an ordering, and the two have different right answers:
`heapq.nsmallest` picks k out of n in O(n) and sorts only the k it kept, while a
radix sort has to bucket all n whatever k is. This module implements the radix
sort anyway, because it was asked for, and it implements `benchmark` beside it
so the trade is a number on the screen rather than an argument.

**Why a radix sort is even applicable here.** Radix sort needs keys that are
bounded non-negative integers, and a cosine similarity is a float in [0, 1].
`quantise` is the bridge: multiply by `SCALE` and round, giving an integer in
[0, 1_000_000], which is three base-256 digits. Distances in metres are already
integers once rounded and are bounded by the search radius, and a visit date is
a bounded count of minutes since the epoch -- `nearness` and `recency` are the
same bridge for those -- see `SCALE` on why the quantisation is lossy in a way
that does not matter, and `pack` on how the ties it creates are broken.

**Every ordering is two of those halves packed into one integer**, primary in
the high digits and tie-break in the low ones, so ranking by distance or by date
is a different pair handed to `pack` rather than a different sort. That is what
lets the area search offer a choice of orderings and still measure all of them
with the one `benchmark`.

**Stability is load-bearing, not a nicety.** An LSD radix sort is only correct
if each pass is stable -- pass two must preserve the order pass one established,
or the lower digits it sorted are undone. Appending to per-digit buckets in
input order and concatenating them in digit order is what gives that, and it is
why this is written with lists rather than an in-place counting scheme.

Nothing here talks to a database, a model or the network. It is arithmetic over
a list, which is what makes it the one part of the area search that can be
timed honestly.
"""
import time
from typing import Any, Callable, Dict, List, Sequence, Tuple

__all__ = [
    "SCALE",
    "RADIX_BITS",
    "TIEBREAK_MAX",
    "TIME_MAX",
    "quantise",
    "nearness",
    "recency",
    "oldness",
    "radix_sort",
    "pack",
    "packed_key",
    "rank",
    "benchmark",
    "passes_for",
]

# One pass reads 8 bits, so a digit is a byte and there are 256 buckets. Fewer
# bits means more passes over the whole list; more means a bucket list longer
# than most inputs, and allocating 65,536 buckets to sort 400 candidates costs
# more than the pass it saves.
RADIX_BITS = 8
_RADIX = 1 << RADIX_BITS
_MASK = _RADIX - 1

# A similarity of 0.9412039 becomes 941204. Six figures because the scores this
# ranks are cosine similarities from float32 vectors, which carry about seven
# significant figures in the first place -- so the quantisation is throwing away
# noise, not signal. What it does create is ties, and ties are broken explicitly
# rather than left to the sort; see `rank`.
SCALE = 1_000_000


def quantise(value: float, scale: int = SCALE) -> int:
    """A float in [0, 1] as a bounded non-negative integer key.

    Clamped rather than trusted. A cosine similarity computed in float32 can
    land a hair outside [0, 1], and a negative key would index a bucket from the
    wrong end of the list -- Python would accept `buckets[-1]` silently and the
    worst match in the set would sort as the best.
    """
    if value != value:  # NaN: no direction, no ranking, sorts last
        return 0
    return max(0, min(scale, int(round(float(value) * scale))))


def radix_sort(
    items: Sequence[Any],
    key: Callable[[Any], int],
    *,
    max_key: int,
    descending: bool = False,
) -> List[Any]:
    """`items`, sorted by an integer `key` in [0, max_key]. LSD, base 256.

    Least-significant digit first: the list is bucketed by the low byte, put
    back together, bucketed by the next byte, and so on. Each pass is stable, so
    after the last pass the list is ordered by the whole key. The number of
    passes comes from `max_key`, not from the width of an int -- ranking 400
    candidates whose keys top out at 1,000,000 is three passes, and asking for
    eight because a Python int is 64 bits would more than double the work for
    digits that are always zero.

    `descending` reverses at the end rather than negating the key: a negated key
    is no longer non-negative, and a radix sort over signed integers needs a
    separate pass to put the negatives back in front. Reversing a list once is
    O(n) against an extra O(n) pass plus the sign handling, and it keeps the
    stable order within a run of equal keys readable in one direction.
    """
    ordered = list(items)
    if len(ordered) < 2:
        return ordered

    passes = 1
    ceiling = max(0, int(max_key))
    while ceiling >= _RADIX**passes:
        passes += 1

    for index in range(passes):
        shift = index * RADIX_BITS
        buckets: List[List[Any]] = [[] for _ in range(_RADIX)]
        for item in ordered:
            buckets[(key(item) >> shift) & _MASK].append(item)
        # Rebuilt in bucket order, each bucket keeping the order it was filled
        # in. That is the stability the next pass depends on.
        ordered = [item for bucket in buckets for item in bucket]

    if descending:
        ordered.reverse()
    return ordered


# 100 km, in metres, and the width of the distance half of a packed key. A
# candidate further out than this shares the bottom with everything else that
# far away -- which is the right amount of precision to spend on a field that
# usually only separates otherwise-equal scores, and it keeps the pass count
# fixed regardless of the radius asked for.
TIEBREAK_MAX = 100_000

# Minutes since the epoch, a little past the year 2100. Minutes and not seconds
# because a visit is dated to the minute at best, and the finer digits would buy
# an extra base-256 pass over the whole list to order noise.
TIME_MAX = 70_000_000


def nearness(distance: Any, span: int = TIEBREAK_MAX) -> int:
    """A distance in metres as a higher-is-better key: close to the centre is a
    big number, far from it a small one.

    An unknown distance takes the bottom. A distance nobody recorded is not a
    short one, and a 0 here would rank it as "at the centre".
    """
    if distance is None or distance != distance:
        return 0
    return span - max(0, min(span, int(round(float(distance)))))


def recency(epoch_seconds: Any, ceiling: int = TIME_MAX) -> int:
    """A moment as a higher-is-better key: minutes since the epoch, newest largest.

    An undated row takes the bottom, for the same reason an unknown distance
    does: a visit nobody dated is not a recent one.
    """
    if epoch_seconds is None or epoch_seconds != epoch_seconds:
        return 0
    return max(0, min(ceiling, int(float(epoch_seconds) // 60)))


def oldness(epoch_seconds: Any, ceiling: int = TIME_MAX) -> int:
    """The same moment as a higher-is-better key the other way round: oldest largest.

    Not `-recency`, which would be negative and index a bucket from the wrong
    end, and not `ceiling - recency` applied blindly either -- an undated row
    scores 0 under `recency`, and inverting that would put it at the very top of
    the oldest-first list. It takes the bottom under **both** directions: a
    visit nobody dated is neither the newest nor the oldest, and floating it to
    the head of one of them would dress an unrecorded field as a finding.

    A row genuinely stamped at the epoch itself is indistinguishable from an
    undated one here, which is the right reading: 1970-01-01 00:00 in a table of
    2020s field visits is a null that was written as a zero.
    """
    minutes = recency(epoch_seconds, ceiling)
    if minutes <= 0:
        return 0
    return ceiling - minutes


def pack(
    primary_of: Callable[[Any], int],
    secondary_of: Callable[[Any], int],
    *,
    primary_max: int,
    secondary_max: int,
) -> Tuple[Callable[[Any], int], int]:
    """One integer holding two rankings -- the first deciding, the second breaking
    its ties -- and the ceiling that says how many passes it takes.

    Both halves are *higher is better* and both are bounded non-negative
    integers, which is exactly what a radix sort needs and what `quantise`,
    `nearness` and `recency` produce. The primary takes the high digits and the
    secondary the low ones, so a single descending sort orders by the primary
    and, within a tied primary, by the secondary -- no second pass and no tuple
    key.

    The tie-break is not decoration. `quantise` maps a score onto a millionth,
    so two candidates whose similarity differs in the eighth decimal become one
    key -- and for the case this ranks, near-identical selfies inside one
    geofence, near-identical scores are the *expected* input rather than an edge
    case. Without a stated tie-break their order would fall out of whatever
    order the database returned the rows in, and the same query would answer
    differently on two runs.

    Both halves are clamped here as well as in the digit functions, because a
    secondary over its stated maximum would carry into the primary's digits and
    reorder the very thing that was supposed to decide.
    """
    span = max(0, int(secondary_max)) + 1

    def key(item: Any) -> int:
        primary = max(0, min(int(primary_max), int(primary_of(item))))
        secondary = max(0, min(int(secondary_max), int(secondary_of(item))))
        return primary * span + secondary

    return key, int(primary_max) * span + int(secondary_max)


def packed_key(
    score_of: Callable[[Any], float],
    tiebreak_of: Callable[[Any], Any],
    *,
    scale: int = SCALE,
) -> Tuple[Callable[[Any], int], int]:
    """One integer holding "best score, then nearest", and its ceiling.

    The default ordering of the area search, and `pack` with the two halves it
    uses: between two equally similar photographs, the nearer one is the one a
    reviewer is being asked about.
    """
    return pack(
        lambda item: quantise(score_of(item), scale),
        lambda item: nearness(tiebreak_of(item)),
        primary_max=scale,
        secondary_max=TIEBREAK_MAX,
    )


def rank(
    items: Sequence[Any],
    score_of: Callable[[Any], float],
    tiebreak_of: Callable[[Any], Any],
    *,
    scale: int = SCALE,
) -> List[Any]:
    """Candidates ordered best-first, by radix sort over `packed_key`."""
    ordered = list(items)
    if len(ordered) < 2:
        return ordered
    key, ceiling = packed_key(score_of, tiebreak_of, scale=scale)
    return radix_sort(ordered, key, max_key=ceiling, descending=True)


def benchmark(
    items: Sequence[Any],
    key: Callable[[Any], int],
    max_key: int,
    top_k: int,
) -> Tuple[List[Any], Dict[str, Any]]:
    """Rank by radix sort, and time the alternative on the same input.

    Takes a key already built -- by `packed_key`, or by `pack` over whichever
    halves the caller is ordering on -- rather than a score and a tie-break, so
    that every ordering the area search offers is measured by this one function
    instead of each growing its own.

    Both sorts run, on the same list, in the same request, and the radix result
    is the one returned -- so the number reported is what the answer actually
    cost, not an estimate of it. `heapq.nlargest` is timed and its output thrown
    away; it is here to be measured against, and running it once more over a few
    hundred items is microseconds.

    They are also *checked* against each other, on the same key, so what the
    check tests is the sort and not the quantisation the two share. A
    disagreement means the radix implementation is wrong, and a ranking that is
    quietly wrong is worse than a slow one -- so it is reported on the response
    rather than swallowed.
    """
    import heapq

    started = time.perf_counter()
    ordered = radix_sort(items, key, max_key=max_key, descending=True)
    radix_seconds = time.perf_counter() - started

    started = time.perf_counter()
    reference = heapq.nlargest(top_k, items, key=key)
    heap_seconds = time.perf_counter() - started

    head = ordered[:top_k]
    agrees = [key(item) for item in head] == [key(item) for item in reference]

    return head, {
        "algorithm": "radix",
        "items": len(ordered),
        "top_k": top_k,
        "radix_ms": round(radix_seconds * 1000, 4),
        "heapq_ms": round(heap_seconds * 1000, 4),
        "passes": passes_for(max_key),
        "agrees_with_heapq": agrees,
    }


def passes_for(max_key: int) -> int:
    """How many base-256 passes a key of this size needs."""
    passes = 1
    while max(0, int(max_key)) >= _RADIX**passes:
        passes += 1
    return passes
