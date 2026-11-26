"""The CRMIT Fraud panel: pictures with duplicates, and what was found about each.

Reads `image_lookalikes` (filled by `scripts/fill_lookalikes.py`, see
app/core/lookalikes.py) as one row per picture, the most duplicates first and no
picture twice (`lookalikes.rank`), and adds what a reviewer needs beside it:
the IHB's and field employee's names from the CRM directory, and where the
photograph got to in this service -- the same one-word answer and reason the
History screen gives a visit (`_stage_of`), so the two screens never disagree.

Read-only. Nothing here decides fraud: a pair at 96% filed by one employee for
one IHB a week apart is usually an honest repeat visit, and the same pair across
two IHBs is what head office looks at. The panel shows both and says which.
"""
import logging
from typing import Any, Dict, Iterable, List

from fastapi import APIRouter, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.core import lookalikes
from app.core.record_db import RecordDatabaseError, get_record_db, record_db_enabled

logger = logging.getLogger(__name__)

router = APIRouter()

_DOWN = "The record database could not answer, so the look-alikes cannot be read."


def _db():
    if not record_db_enabled():
        raise HTTPException(status_code=503, detail=_DOWN)
    return get_record_db()


def _names(dealer_ids: Iterable[str], emp_ids: Iterable[str]):
    """IHB and employee names from the CRM directory; blanks when it cannot be read."""
    from app.core.crm_directory import get_crm_directory

    dealers = {one for one in dealer_ids if one}
    users = {one for one in emp_ids if one}
    try:
        directory = get_crm_directory()
        return (directory.dealer_names(dealers) if dealers else {},
                directory.user_names(users) if users else {})
    except Exception as exc:  # noqa: BLE001 -- a missing name is a missing name
        logger.warning("Could not read names for the look-alikes: %s", exc)
        return {}, {}


def _findings(urls: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """What this service found about each link, in History's words."""
    from app.api.v1.endpoints.history import _ours, _stage_of

    links = [one for one in dict.fromkeys(urls) if one]
    try:
        ours = _ours(links)
    except Exception as exc:  # noqa: BLE001 -- the pair is still the answer
        logger.warning("Could not read the findings for the look-alikes: %s", exc)
        return {}
    out = {}
    for link in links:
        mine = ours.get(link, {})
        stage, detail = _stage_of(mine, True)
        out[link] = {
            "stage": stage,
            "detail": detail,
            "fraud": mine.get("fraud"),
            "verdict": mine.get("verdict"),
            "state": mine.get("state"),
            "comparison_id": mine.get("comparison_id"),
        }
    return out


def _name(sides: List[Dict[str, Any]]) -> None:
    """IHB and employee names onto each side, in place, from one lookup."""
    dealers, users = _names((one.get("dealer_id") for one in sides),
                            (one.get("post_user") for one in sides))
    for one in sides:
        one["dealer_name"] = dealers.get(str(one.get("dealer_id") or "")) or None
        one["user_name"] = users.get(str(one.get("post_user") or "")) or None


def _decorate(sides: List[Dict[str, Any]]) -> None:
    """Names and findings onto each side, in place, from two lookups for the lot."""
    _name(sides)
    found = _findings(one.get("url") for one in sides)
    for one in sides:
        one["findings"] = found.get(one.get("url") or "") or {
            "stage": "not_examined" if one.get("url") else "no_photo",
            "detail": "", "fraud": None, "verdict": None, "state": None, "comparison_id": None,
        }


def _run(db):
    run = lookalikes.last_run(db)
    if not run:
        return None
    return {key: run.get(key) for key in
            ("min_similarity", "neighbours", "photos", "pairs", "started_at", "finished_at")}


def _list(min_similarity, ihbs, employees, ihb, employee, offset, limit):
    db = _db()
    page = lookalikes.list_pictures(db, min_similarity=min_similarity, ihbs=ihbs, employees=employees,
                                    ihb=ihb, employee=employee, offset=offset, limit=limit)
    # Names and findings for each picture; its duplicates' thumbnails need names only.
    _decorate([row["image"] for row in page["pictures"]])
    _name([one for row in page["pictures"] for one in row["duplicates"]])
    page["run"] = _run(db)
    return page


def _one(image_id, min_similarity):
    db = _db()
    links = lookalikes.links_of(db, image_id)
    filings = lookalikes.filings_of(db, image_id)
    others = lookalikes.lookalikes_of(db, image_id, min_similarity=min_similarity)
    if not links and not others:
        raise HTTPException(status_code=404, detail=f"No photograph {image_id} is on file.")
    this = {"image_id": image_id, "url": (filings[0]["url"] if filings else links[0] if links else "")}
    for one in others:
        one.pop("this", None)
    _decorate([this, *filings, *others])
    return {"image": this, "filings": filings, "lookalikes": others, "min_similarity": min_similarity}


@router.get("", tags=["CRMIT Fraud"])
async def list_lookalikes(
    min_similarity: float = Query(lookalikes.MIN_SIMILARITY, ge=0.5, le=1.0),
    ihbs: str = Query("", description="same: all filed for one IHB; different: for more than one"),
    employees: str = Query("", description="same: all filed by one field employee; different: by more"),
    ihb: str = Query("", description="Only pictures with this IHB among them and their duplicates"),
    employee: str = Query("", description="Only pictures with this field employee among them"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
):
    """Pictures with duplicates at or above `min_similarity`: most duplicates first, each once."""
    for name, value in (("ihbs", ihbs), ("employees", employees)):
        if value and value not in lookalikes.SPREADS:
            raise HTTPException(status_code=400,
                                detail=f"{name} must be one of {', '.join(lookalikes.SPREADS)}")
    try:
        return await run_in_threadpool(_list, min_similarity, ihbs, employees, ihb, employee,
                                       offset, limit)
    except RecordDatabaseError as exc:
        logger.warning("Look-alike list failed: %s", exc)
        raise HTTPException(status_code=503, detail=_DOWN) from None


def _fill_status():
    from app.config import get_settings

    settings = get_settings()
    return lookalikes.job_status(_db(), namespace=settings.vector_namespace,
                                 dimension=settings.embedding_dimension)


@router.get("/fill", tags=["CRMIT Fraud"])
async def lookalike_fill_status():
    """The Pipeline page's "Find look-alikes": whether a run is going, how far it got,
    the last finished run, and how many photographs no run has read yet. Declared
    above `/{image_id}`, which would otherwise read "fill" as a photograph."""
    try:
        return await run_in_threadpool(_fill_status)
    except RecordDatabaseError as exc:
        logger.warning("Look-alike fill status failed: %s", exc)
        raise HTTPException(status_code=503, detail=_DOWN) from None


@router.post("/fill", status_code=202, tags=["CRMIT Fraud"])
async def start_lookalike_fill(by: str = Query("", description="Who pressed the button")):
    """Find look-alikes for the photographs embedded since the last run
    (`scripts/fill_lookalikes.py --new`), in the background. No model call, no cost;
    the work is the record database's. 409 while one is already running."""
    from app.config import get_settings

    _db()
    settings = get_settings()
    started = lookalikes.start_new_fill(get_record_db, namespace=settings.vector_namespace,
                                        dimension=settings.embedding_dimension, by=by)
    if not started:
        raise HTTPException(status_code=409, detail="A look-alike run is already going.")
    logger.info("Look-alike fill started%s", f" by {by}" if by else "")
    return await run_in_threadpool(_fill_status)


@router.get("/{image_id}", tags=["CRMIT Fraud"])
async def one_lookalike(
    image_id: str,
    min_similarity: float = Query(lookalikes.MIN_SIMILARITY, ge=0.5, le=1.0),
):
    """One photograph: every visit that filed it, and every photograph like it with its findings."""
    try:
        return await run_in_threadpool(_one, image_id.strip(), min_similarity)
    except RecordDatabaseError as exc:
        logger.warning("Look-alike detail failed for %s: %s", image_id, exc)
        raise HTTPException(status_code=503, detail=_DOWN) from None
