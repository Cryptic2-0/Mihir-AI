"""Brand recognition: what the signboards say, counted.

    GET /brands/catalog   the canonical brands, their aliases and where each came from
    GET /brands/rollup    how many images carry each brand, over a window and by month
    GET /brands/dealer    one account's declared brand against its photographed ones

`brands_visible` has been on every ingested image from the start -- the
questionnaire asks the model to transcribe company names verbatim and never to
write one it cannot literally read. What was missing was the counting: read raw,
`SHYAM STEEL`, `Shyam Steel` and `SHYAM` are three brands. See
app/core/brand_catalog.py for how they become one, and why `shyam century` does
not become the same one.

Nothing here spends. The rollup is one local `GROUP BY` over `image_scenes`, so
the catalogue can be extended and every historical image re-counted against it
for free.
"""
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from starlette.concurrency import run_in_threadpool

from app.core.brand_catalog import BRANDS, CATEGORIES, GENERIC, source_mix
from app.core.brand_rollup import dealer_brands, observed_rollup
from app.core.visit_db import VisitDatabaseError, get_visit_db, window_date
from app.models.schemas import (
    BrandCatalogueResponse,
    BrandCatalogueRow,
    BrandCountModel,
    BrandRollupResponse,
    DealerBrandsResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _checked_dates(date_from: Optional[str], date_to: Optional[str]) -> None:
    for value, field in ((date_from, "date_from"), (date_to, "date_to")):
        if value:
            try:
                window_date(value, field)
            except VisitDatabaseError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get(
    "/catalog",
    response_model=BrandCatalogueResponse,
    status_code=status.HTTP_200_OK,
    tags=["Brands"],
)
async def catalog():
    """Every brand this service can name, with its aliases and its provenance.

    `sources` is the number worth reading first. It says how much of the
    catalogue is evidence -- a brand read off an image already held, or written
    into `dealer_master.other_brand` by a field user -- and how much is trade
    knowledge added so a first sighting lands in a named bucket. A row of zeroes
    against a `trade` entry is not a market finding.

    `generic_words` is the other half of the mechanism: words that carry no
    brand on their own. `TMT` has been read by itself off a board whose name was
    illegible, three times in the corpus held today. It is a process, not a
    company, and counting it as one would put it in the top five.
    """
    return BrandCatalogueResponse(
        brands=[
            BrandCatalogueRow(
                key=brand.key,
                display=brand.display,
                category=brand.category,
                source=brand.source,
                phrases=list(brand.phrases),
                tokens=list(brand.tokens),
            )
            for brand in BRANDS
        ],
        categories=list(CATEGORIES),
        sources=source_mix(),
        generic_words=sorted(GENERIC),
    )


@router.get(
    "/rollup",
    response_model=BrandRollupResponse,
    status_code=status.HTTP_200_OK,
    tags=["Brands"],
)
async def rollup(
    date_from: Optional[str] = Query(
        None, description="Earliest ingestion date, YYYY-MM-DD. Filters on when the image was "
                          "read, not on when the visit happened -- `image_scenes` holds no "
                          "visit date."
    ),
    date_to: Optional[str] = Query(None),
    scene: Optional[str] = Query(
        None,
        description="Only images whose `primary_subject` is this, e.g. `dealer_shop_exterior`. "
                    "The one filter worth reaching for: a share-of-voice figure over the whole "
                    "corpus is diluted by the 14% of it that is roads and the 14% that is "
                    "documents.",
    ),
):
    """Every brand the corpus has read, over a window and month by month.

    **`share` is against every image read, not against the images that carried a
    brand.** The other denominator makes a brand look several times commoner
    than it is, because most of this corpus has no legible signboard in it at
    all. `images_with_brand` and `images_with_text` are both reported so the
    other ratio can be computed by anyone who wants it, deliberately.

    **The unmatched tail is a first-class number.** `unmatched` names the
    commonest transcriptions the catalogue could not place, with counts -- which
    is the work list for extending it. A rollup that dropped them would report a
    share of voice computed as though they were not there.

    `own_flag_without_name` and `name_without_own_flag` are the questionnaire
    disagreeing with itself about the same photograph: `own_brand_visible` is a
    dedicated "is Shyam Steel anywhere in this picture" boolean and can be true
    when nothing legible was transcribed -- a logo on a shutter is exactly that.
    Neither count is an error. They are how often the reading is uncertain.
    """
    _checked_dates(date_from, date_to)
    found = await run_in_threadpool(observed_rollup, date_from, date_to, scene)
    data = found.to_dict()
    return BrandRollupResponse(
        **{**data, "brands": [BrandCountModel(**row) for row in data["brands"]]}
    )


@router.get(
    "/dealer",
    response_model=DealerBrandsResponse,
    status_code=status.HTTP_200_OK,
    tags=["Brands"],
)
async def dealer(
    dealer_id: str = Query(..., description="The account number, as `dealerhistory.dealer_id`"),
    date_from: Optional[str] = Query(None, description="Earliest visit date, YYYY-MM-DD"),
    date_to: Optional[str] = Query(None),
):
    """What one account says it carries, beside what its photographs show.

    `dealer_master.other_brand` is a free-text field a field user filled in --
    1,535 accounts say `TATA`, 831 say `Kamdhenu`, 471 say `Durgapur`, and 234
    say `tata then shyam`, which is two brands and an order of preference. It is
    split on the separators people actually used and each fragment matched on its
    own; a fragment that resolves to nothing comes back intact in
    `declared_unmatched` rather than being dropped.

    The three lists are the answer: `agreed`, `declared_not_seen`,
    `seen_not_declared`. **None of them is a finding.** A dealer whose board
    carries a competitor's hoarding is ordinary in this trade, and the declared
    field was filled in once, possibly years ago. What the lists are is the
    accounts worth asking about.

    Handset and consumer brands never appear in any of the three: a `motorola`
    watermark is not a brand this account carries or fails to carry.
    """
    _checked_dates(date_from, date_to)
    try:
        visit_db = get_visit_db()
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    try:
        found = await run_in_threadpool(
            dealer_brands,
            dealer_id,
            date_from=date_from,
            date_to=date_to,
            visit_db=visit_db,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except VisitDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None

    data = found.to_dict()
    return DealerBrandsResponse(
        **{**data, "observed": [BrandCountModel(**row) for row in data["observed"]]}
    )
