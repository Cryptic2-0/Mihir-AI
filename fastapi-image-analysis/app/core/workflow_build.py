"""Assemble one photograph's four stages into a single row.

The join the Workflow screen used to do in the browser, done once, server-side,
keyed by `image_id`. See `app/core/workflow_record.py` for why it moved.

**One identity, and it is `image_id`.** Every stage is looked up by it and by
nothing else, which is the whole guarantee this module exists to give:

    1. it arrived      `decoy_uploads` / `auto_watcher_runs`, matched on the LINK
                       the corpus row carries -- an upload has no image id until
                       it has been read, so this is the one stage keyed the other
                       way round.
    2. the front door   `image_intake`, on `image_id`. NOT on the link: a
                       photograph filed twice has two links and one check,
                       recorded against the first, and looking it up by the
                       current link finds nothing and reads as "never checked".
    3. the verdict      `image_comparisons`, on `left_image_id` and falling back
                       to `left_url` -- measured, `left_image_id` is null on
                       every row on that path, and the link is just as good an
                       identity for a photograph.
    4. the stage        `floor_readings`, on `image_id`. It lives in the STAGE
                       database, which is why this module reads two connections.

**Nothing is invented.** A stage that produced nothing leaves its columns empty,
`reached` is the furthest that did produce something, and `stages_present` says
which are merely unrecorded. The count is what actually happened, never what
should have.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["build_for", "image_id_for_link", "rebuild", "sources_for"]


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def sources_for(image_id: str, *, record_db=None, stage_db=None) -> Dict[str, Any]:
    """The four rows behind one photograph, each looked up by its own key.

    Returned separately from the assembly so a caller -- or a test -- can see
    exactly what was found before it is flattened, which is what makes a wrong
    join visible instead of plausible.
    """
    from app.core.comparison_record import TABLE as COMPARISONS
    from app.core.intake_record import TABLE as INTAKE
    from app.core.record_db import RecordDatabaseError, get_record_db

    key = _text(image_id)
    found: Dict[str, Any] = {"image_id": key, "intake": None, "verdict": None,
                             "floor": None, "arrival": None}
    if not key:
        return found

    db = record_db or get_record_db()

    # --- 2. the front door, by image ------------------------------------------
    try:
        found["intake"] = db.select_one(
            f"SELECT * FROM {INTAKE} WHERE image_id = %s "
            f"ORDER BY checked_at DESC NULLS LAST LIMIT 1",
            (key,),
        )
    except RecordDatabaseError as exc:
        logger.warning("Intake could not be read for %s: %s", key, exc)

    # --- 3. the verdict, by image and then by link ----------------------------
    #
    # Newest first, and `judged` preferred: an upload is compared against every
    # candidate in its dossier and only the one the model named carries the
    # judgement, so ordering by `judged` puts the answered row first when there
    # is one.
    try:
        found["verdict"] = db.select_one(
            f"SELECT * FROM {COMPARISONS} WHERE left_image_id = %s "
            f"ORDER BY judged DESC NULLS LAST, compared_at DESC NULLS LAST LIMIT 1",
            (key,),
        )
    except RecordDatabaseError as exc:
        logger.warning("Verdict could not be read for %s: %s", key, exc)

    link = _text((found["intake"] or {}).get("source_url"))

    # --- 4. the stage reading, by image, from the OTHER database --------------
    try:
        from app.core.floor_stage_record import (
            FLOOR_READINGS_TABLE,
            normalise_floor_reading,
            stage_db_enabled,
        )

        if stage_db_enabled():
            from app.core.stage_db import get_stage_db

            sdb = stage_db or get_stage_db()
            row = sdb.select_one(
                f"SELECT * FROM {FLOOR_READINGS_TABLE} WHERE image_id = %s LIMIT 1", (key,)
            )
            found["floor"] = normalise_floor_reading(row) if row else None
            if found["floor"] and not link:
                link = _text(found["floor"].get("source_url"))
    except Exception as exc:  # noqa: BLE001 -- a missing stage DB must not fail the build
        logger.warning("Stage reading could not be read for %s: %s", key, exc)

    # The verdict by link, when the image id was not on any comparison. Measured:
    # `left_image_id` is null on every row written on the watcher's path.
    if found["verdict"] is None and link:
        try:
            found["verdict"] = db.select_one(
                f"SELECT * FROM {COMPARISONS} WHERE left_url = %s "
                f"ORDER BY judged DESC NULLS LAST, compared_at DESC NULLS LAST LIMIT 1",
                (link,),
            )
        except RecordDatabaseError as exc:
            logger.warning("Verdict by link could not be read for %s: %s", key, exc)

    if not link:
        link = _text((found["verdict"] or {}).get("left_url"))

    # --- 1. the arrival, by link ----------------------------------------------
    if link:
        try:
            from app.core.decoy_db import TABLE as DECOY

            found["arrival"] = db.select_one(
                f"SELECT * FROM {DECOY} WHERE source_url = %s ORDER BY dh_id DESC LIMIT 1",
                (link,),
            )
        except RecordDatabaseError as exc:
            logger.warning("Arrival could not be read for %s: %s", key, exc)
    found["link"] = link
    return found


def image_id_for_link(link: str, *, record_db=None) -> Optional[str]:
    """The corpus id of the photograph filed under `link`, or None.

    A decoy row -- and an arrival row generally -- is keyed by `dh_id` and carries
    a link, never an image id: a photograph has no id until it has been READ, and
    filing precedes reading. So a screen holding an upload can only ask for its
    workflow by link, and the resolution has to happen here rather than in the
    browser guessing from the newest row, which is the exact failure the whole
    `image_workflow` table exists to prevent.

    Comparisons first, the intake log second. `image_scenes` is NOT consulted and
    cannot be: it is keyed by `image_id` and carries no link column at all, so the
    questionnaire cannot say which upload it was read from. The intake log is the
    only other table holding both halves of the mapping, and it covers the case
    comparisons miss -- a photograph checked at the front door and turned away
    never reaches a comparison, and following one of those is exactly what the
    Turned away screen wants.
    """
    from app.core.comparison_record import TABLE as COMPARISONS
    from app.core.record_db import RecordDatabaseError, get_record_db

    key = _text(link)
    if not key:
        return None
    db = record_db or get_record_db()

    try:
        row = db.select_one(
            f"SELECT left_image_id FROM {COMPARISONS} "
            f"WHERE left_url = %s AND left_image_id IS NOT NULL AND left_image_id <> '' "
            f"ORDER BY compared_at DESC NULLS LAST LIMIT 1",
            (key,),
        )
        if row and _text(row.get("left_image_id")):
            return _text(row["left_image_id"])
    except RecordDatabaseError as exc:
        logger.warning("Comparisons could not be searched for %s: %s", key, exc)

    try:
        from app.core.intake_record import TABLE as INTAKE

        row = db.select_one(
            f"SELECT image_id FROM {INTAKE} WHERE source_url = %s "
            f"AND image_id IS NOT NULL AND image_id <> '' "
            f"ORDER BY checked_at DESC NULLS LAST LIMIT 1",
            (key,),
        )
        if row and _text(row.get("image_id")):
            return _text(row["image_id"])
    except RecordDatabaseError as exc:
        logger.warning("The intake log could not be searched for %s: %s", key, exc)
    return None


def build_for(image_id: str, *, record_db=None, stage_db=None) -> Optional[Dict[str, Any]]:
    """One photograph's whole workflow, flattened. None when nothing is on file.

    `reached` is the furthest stage that produced something; `stages_present`
    says which of the four actually have a row, so a gap in the middle reads as
    unrecorded rather than as the pipeline having stopped.
    """
    found = sources_for(image_id, record_db=record_db, stage_db=stage_db)
    key = found["image_id"]
    intake, verdict, floor, arrival = (
        found["intake"], found["verdict"], found["floor"], found["arrival"],
    )
    if not key or not any((intake, verdict, floor, arrival)):
        return None

    link = found.get("link") or ""
    dealer = (
        _text((intake or {}).get("dealer_id"))
        or _text((verdict or {}).get("dealer_id"))
        or _text((floor or {}).get("dealer_id"))
        or _text((arrival or {}).get("dealer_id"))
    )
    visit_date = (
        (intake or {}).get("visit_date")
        or (verdict or {}).get("left_visit_date")
        or (floor or {}).get("visit_date")
        or (arrival or {}).get("visit_date")
    )

    # **The FURTHEST stage that produced something, not the first gap.**
    #
    # It stopped at the first gap once, and that was wrong on real data: an
    # intake check is written when a photograph is INGESTED, and a photograph the
    # corpus already holds is not ingested again -- measured, 274 checks and none
    # for a repeat filing. So rows with a verdict and a stage reading but no
    # intake row reported `reached = 1`, which says the photograph never got past
    # arriving when in fact it went the whole way.
    #
    # A missing stage is a recording gap, not a pipeline stop. `stages` says
    # which are actually present so a screen can mark the empty one as "no
    # record" rather than pretending the run halted there.
    stages = [bool(arrival or link), bool(intake), bool(verdict), bool(floor)]
    reached = 0
    for index, present in enumerate(stages, start=1):
        if present:
            reached = index

    return {
        "image_id": key,
        "source_url": link,
        "dealer_id": dealer,
        "visit_date": visit_date,
        "dh_id": (arrival or {}).get("dh_id"),
        "filed_at": (arrival or {}).get("filed_at"),
        "filled_from": _text((arrival or {}).get("filled_from")),
        "forced": (arrival or {}).get("force"),
        "intake_id": _text((intake or {}).get("intake_id")),
        "intake_verdict": _text((intake or {}).get("verdict")),
        "intake_reason": _text((intake or {}).get("primary_reason")),
        "intake_checked_at": (intake or {}).get("checked_at"),
        "comparison_id": _text((verdict or {}).get("comparison_id")),
        "verdict": _text((verdict or {}).get("verdict")),
        "fraud": _text((verdict or {}).get("fraud")),
        "flagged": None if verdict is None else bool((verdict or {}).get("fraud") in ("fraud", "suspected")),
        "judged": None if verdict is None else bool((verdict or {}).get("judged")),
        "similarity": (verdict or {}).get("similarity"),
        "headline_stage": _text((floor or {}).get("headline_stage")),
        "headline_floor": (floor or {}).get("headline_floor"),
        "headline_basis": _text((floor or {}).get("headline_basis")),
        "floors_estimated": (floor or {}).get("floors_estimated"),
        "floors_observed": (floor or {}).get("floors_observed"),
        "reached": reached,
        "stages_present": "".join("1" if one else "0" for one in stages),
        "note": _text((floor or {}).get("note")),
    }


def rebuild(
    image_ids: Optional[List[str]] = None,
    *,
    limit: int = 200,
    store: bool = True,
    record_db=None,
    stage_db=None,
) -> Dict[str, Any]:
    """Build (and keep) a row per photograph. Free: four indexed reads each.

    With no ids given it takes the photographs the corpus has most recently
    compared, which is the set anybody is looking at. Rebuilding is always safe --
    every column is copied from somewhere else, and the write is an upsert.
    """
    from app.core.comparison_record import TABLE as COMPARISONS
    from app.core.record_db import get_record_db

    db = record_db or get_record_db()
    wanted: List[str] = [one for one in (image_ids or []) if _text(one)]
    if not wanted:
        rows = db.select(
            f"SELECT DISTINCT left_image_id FROM {COMPARISONS} "
            f"WHERE left_image_id IS NOT NULL AND left_image_id <> '' "
            f"ORDER BY left_image_id DESC LIMIT %s",
            [int(limit)],
        )
        wanted = [_text(row.get("left_image_id")) for row in rows]
        wanted = [one for one in wanted if one]

    built, kept = 0, 0
    keeper = None
    if store:
        from app.core.workflow_record import get_workflow_store

        keeper = get_workflow_store()

    for one in wanted:
        row = build_for(one, record_db=db, stage_db=stage_db)
        if row is None:
            continue
        built += 1
        if keeper is not None:
            try:
                keeper.put(row)
                kept += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("Workflow row for %s could not be kept: %s", one, exc)
    return {"asked": len(wanted), "built": built, "kept": kept}
