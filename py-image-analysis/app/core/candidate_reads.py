"""The 59 answers for picked candidates that have only a vector. Bounded, and paid.

The backlog is stored cheaply: a vector and a pixel print for every visit
photograph, about $0.0003 each (`scripts/fill_corpus.py`), so the look-alike
search and the copy checks can find any of them. The 59-question read, about
$0.0027, is bought only for a photograph that is actually picked to be set
against an upload -- at most `CANDIDATE_READ_ON_DEMAND` per upload, in the order
the candidates already stand, which puts the identical file, the edited copies
and the look-alikes first. Each is bought once: the next upload that picks the
same photograph reads it from the store.

**What it buys is only the missing half.** `EmbeddingService.ingest_image` asks
the stores first, and for a photograph whose vector is held and whose scene is
not, it runs the probe and not the embedding. It is read as history
(`history=True`): a candidate is not an upload being admitted, so the front door
is skipped and its pipeline state is left as it was.

**Never raises, never fails a check.** A candidate that cannot be fetched or
read stays as it was, with only its similarity in front of the judge, which is
exactly where it stood before this existed.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app.core.costing import Usage

logger = logging.getLogger(__name__)

__all__ = ["read_unread"]

# The worst one read costs, for stopping before a ceiling rather than after it:
# a 59-field read of a dense photograph plus the upright check, measured
# $0.0029 to $0.0034 on the 2026-10-14 bench.
_WORST_READ_USD = 0.004

_UNREAD_GAP = "have a vector but no questionnaire on file"

# Slots of the `CANDIDATE_READ_ON_DEMAND` kept for the dealer's own photos. The
# candidates stand look-alikes from any account first, deliberately, and on a full
# corpus ten of those pushed the dealer's only other photo out of the reads, so
# the dealer reading had no questionnaire to compare (job 75: `indeterminate`).
SAME_DEALER_SLOTS = 2


def _usage(result) -> Usage:
    from app.services.embedding_service import _usage_from_report

    try:
        return _usage_from_report(getattr(result, "usage", None))
    except Exception:  # noqa: BLE001 -- a usage block that will not parse costs nothing here
        return Usage(estimated=False)


def _picked(wanted: List[Any], limit: int) -> List[Any]:
    """`limit` of `wanted`, at most `SAME_DEALER_SLOTS` of them kept for the dealer.

    The first same-dealer candidates are taken, then the rest fill up in the order
    they stand; what is read keeps that order. The total is still `limit`, so the
    spend does not change.
    """
    own = [one for one in wanted if one.same_dealer is True][:min(SAME_DEALER_SLOTS, limit)]
    kept = {id(one) for one in own}
    for one in wanted:
        if len(kept) >= limit:
            break
        kept.add(id(one))
    return [one for one in wanted if id(one) in kept]


def _restate_gap(found) -> None:
    """Replace the unread count in the gaps with what is still unread."""
    found.gaps[:] = [gap for gap in found.gaps if _UNREAD_GAP not in gap]
    still = [one for one in found.candidates if not one.read]
    if still:
        found.gaps.append(
            f"{len(still)} of the {len(found.candidates)} candidates {_UNREAD_GAP}, so only "
            f"their similarity is in front of the model"
        )


async def read_unread(
    found,
    *,
    settings=None,
    service=None,
    scene_store=None,
    max_cost: float = 0.0,
) -> Usage:
    """Buy the questionnaire of the best unread candidates, and attach it. Returns the bill.

    `max_cost` is what is left of the caller's ceiling in dollars; 0 is none.
    """
    if settings is None:
        from app.config import get_settings

        settings = get_settings()
    spent = Usage(estimated=False)
    limit = max(0, int(getattr(settings, "candidate_read_on_demand", 0) or 0))
    wanted = [one for one in found.candidates if not one.read and one.source_url and one.image_id]
    if not limit or not wanted:
        return spent

    from app.core.image_fetch import fetch_image
    from app.core.uploads import validate_image

    if service is None:
        from app.services.embedding_service import get_embedding_service

        service = get_embedding_service()

    bought: List[Any] = []
    for candidate in _picked(wanted, limit):
        if max_cost > 0 and spent.cost_usd(settings) + _WORST_READ_USD > max_cost:
            logger.info("Stopped reading candidates at the ceiling: $%.4f spent", spent.cost_usd(settings))
            break
        try:
            data, mime = await fetch_image(candidate.source_url)
            validate_image(data)
            result = await service.ingest_image(
                image_bytes=data,
                mime_type=mime,
                image_id=None,
                metadata={"source_url": candidate.source_url, "source": "candidate_read"},
                with_scene=True,
                history=True,
            )
        except Exception as exc:  # noqa: BLE001 -- see the module docstring
            logger.warning("Could not read candidate %s: %s", candidate.source_url, exc)
            continue
        spent = spent + _usage(result)
        if getattr(result, "status", "") == "success":
            bought.append(candidate)

    if bought:
        _attach(bought, scene_store)
    _restate_gap(found)
    return spent


def _attach(candidates: List[Any], scene_store) -> None:
    """Read back what was just bought, the same way `candidates` reads every questionnaire."""
    from app.core.image_fields import MODEL_FIELDS

    if scene_store is None:
        from app.core.scene_record import get_scene_record_store

        scene_store = get_scene_record_store()
    try:
        rows: Dict[str, Dict[str, Any]] = scene_store.get_many(
            [one.image_id for one in candidates]
        ) or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not read back the questionnaires just bought: %s", exc)
        return
    for candidate in candidates:
        row = rows.get(candidate.image_id) or {}
        candidate.fields = {name: row[name] for name in MODEL_FIELDS if name in row}
