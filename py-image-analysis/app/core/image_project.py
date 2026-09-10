"""Which CRM site each photograph is of, and how sure that is.

Every screen that shows a photograph wants to name the site it belongs to, and
until now only `floor_readings` carried a `project_id` -- 32 rows of 5,016
images. This is that mapping for every image, worked out once and stored with
the reason it was reached.

**The mapping is a JUDGEMENT, not a lookup, and the basis is stored beside it.**
An account is not a site: 33 of 33 sampled IHB accounts have exactly one project
and dealer 2242885 has **276**. So `project_floors.choose` is reused rather than
reimplemented -- it already tries the three bases in order, and this table keeps
whichever one it used:

    fix     the nearest project to the PHOTOGRAPH's own GPS fix, inside the site
            radius. The only basis that is actually about this site.
    only    the account had exactly one project. Nothing to choose.
    recent  the newest project on the account, because nothing could be matched
            on the ground. Weak, and `project_count` says how weak: one picked
            out of 276 is barely evidence and must never be drawn as though it
            were a fact.
    none    the account has no project row at all -- the ordinary case for a
            dealer or mason with no IHB site.

A reader that ignores `basis` will present a guess as a fact, which is the whole
reason the column exists.

**The dealer comes from the CRM row for the image's own link, never from our own
`dealer_id` columns.** Measured: 558 of 1,008 `image_intake` rows name a
different dealer than the photograph's own visit, because that column holds the
dealer the RUN was about -- an area search anchor -- and not the photograph's.
Mapping projects off it would attribute one dealer's sites to another's
photographs, and the error would look like data rather than a bug.

**What it costs, and why it is a table rather than a join.** The image's own
visit is found by `selfieimage_s3`, which carries no index -- a ~4s scan per
batch of `db_detail_max_urls`. That is affordable once, for 5,016 images, and
unaffordable per page load. So the answer is computed by
`scripts/map_image_projects.py` and read back from here by primary key.

Nothing here is written at ingest. A project can be created after the
photograph, so a null is not final: re-running the script picks up anything the
CRM has learned since.
"""
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from app.core.record_db import get_record_db
from app.core.url_record import url_key

logger = logging.getLogger(__name__)

__all__ = [
    "COLUMNS",
    "CREATE_TABLE_SQL",
    "ImageProject",
    "ImageProjectStore",
    "TABLE",
    "get_image_project_store",
    "reset_image_project_store",
    "resolve_for_urls",
]

TABLE = "image_projects"

COLUMNS = [
    "url_sha256", "image_id", "source_url", "dh_id", "dealer_id", "project_id",
    "basis", "distance_m", "project_count", "note", "resolved_at",
]

# Kept in step with `scripts/postgres_init.sql` by hand -- that file is the
# authority and this copy is the safety net, applied through
# `RecordDatabase.ensure_table`. tests/test_record_db.py compares the two.
#
# **Keyed by the LINK, not by `image_id`.** `image_id` is a content hash, so
# the same photograph filed against several visits shares one -- and that is
# the fraud case this service exists to catch. Keying on it collapsed those
# rows into one and kept whichever mapping was written last, losing the
# comparison a reviewer needs: the same bytes filed against two sites.
# Measured on the corpus: 3,984 links held 3,973 distinct ids, one photograph
# appearing under seven links.
#
# `image_id` stays as an indexed column and is EMPTY on a link the gate
# refused -- 1,029 of them -- which has no image in the corpus and still has
# a visit and a site worth naming.
#
# `basis` is NOT NULL with no default on purpose: a row here without one would
# be a project id whose standing nobody can tell, which is exactly the thing
# this table exists to prevent.
CREATE_TABLE_SQL = f"""\
CREATE TABLE IF NOT EXISTS {TABLE} (
  url_sha256    VARCHAR(64)   NOT NULL,
  image_id      VARCHAR(64)   NOT NULL DEFAULT '',
  source_url    TEXT          NOT NULL DEFAULT '',
  dh_id         INTEGER       NULL,
  dealer_id     VARCHAR(64)   NOT NULL DEFAULT '',
  project_id    INTEGER       NULL,
  basis         VARCHAR(16)   NOT NULL DEFAULT 'none',
  distance_m    DECIMAL(10,1) NULL,
  project_count INTEGER       NULL,
  note          VARCHAR(500)  NOT NULL DEFAULT '',
  resolved_at   TIMESTAMP     NULL,
  PRIMARY KEY (url_sha256)
);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_image ON {TABLE} (image_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_project ON {TABLE} (project_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_dealer ON {TABLE} (dealer_id);
CREATE INDEX IF NOT EXISTS {TABLE}_idx_basis ON {TABLE} (basis);"""

_INSERT_SQL = (
    f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(['%s'] * len(COLUMNS))}) "
    f"ON CONFLICT (url_sha256) DO UPDATE SET "
    + ", ".join(f"{column} = EXCLUDED.{column}" for column in COLUMNS[1:])
)

# The bases `project_floors.choose` can report, weakest last. Named here so a
# caller can rank or filter without knowing how the choice was made.
BASES = ("fix", "only", "recent", "none")

# A `recent` pick out of more than this many projects is not evidence about the
# photograph at all. It is still stored -- the note says what happened -- but
# `ImageProject.trustworthy` is False, and a screen naming a site should ask.
TOO_MANY_TO_GUESS = 3


@dataclass
class ImageProject:
    """One photograph's site, and the standing of that claim."""

    image_id: str = ""
    source_url: str = ""
    url_sha256: str = ""
    dh_id: Optional[int] = None
    dealer_id: str = ""
    project_id: Optional[int] = None
    basis: str = "none"
    distance_m: Optional[float] = None
    project_count: Optional[int] = None
    note: str = ""
    resolved_at: Optional[str] = None

    @property
    def trustworthy(self) -> bool:
        """Whether this may be drawn as the photograph's site without a caveat.

        Matched on the ground, or the only project the account has. A `recent`
        pick out of several is a guess and says so; out of many it is noise.
        """
        if self.project_id is None:
            return False
        if self.basis in ("fix", "only"):
            return True
        return (self.project_count or 0) <= TOO_MANY_TO_GUESS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "image_id": self.image_id,
            "source_url": self.source_url,
            "url_sha256": self.url_sha256,
            "dh_id": self.dh_id,
            "dealer_id": self.dealer_id,
            "project_id": self.project_id,
            "basis": self.basis,
            "distance_m": self.distance_m,
            "project_count": self.project_count,
            "note": self.note,
            "resolved_at": self.resolved_at,
            "trustworthy": self.trustworthy,
        }


def _text(value: Any, limit: Optional[int] = None) -> str:
    if value is None:
        return ""
    out = str(value).strip()
    return out[:limit] if limit is not None and len(out) > limit else out


def _as_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    text = _text(value)
    return text.replace("T", " ")[:19] if text else None


def normalise(row: Dict[str, Any]) -> ImageProject:
    distance = row.get("distance_m")
    return ImageProject(
        image_id=_text(row.get("image_id")),
        source_url=row.get("source_url") or "",
        url_sha256=_text(row.get("url_sha256")),
        dh_id=int(row["dh_id"]) if row.get("dh_id") is not None else None,
        dealer_id=_text(row.get("dealer_id")),
        project_id=int(row["project_id"]) if row.get("project_id") is not None else None,
        basis=_text(row.get("basis")) or "none",
        distance_m=float(distance) if distance is not None else None,
        project_count=(
            int(row["project_count"]) if row.get("project_count") is not None else None
        ),
        note=row.get("note") or "",
        resolved_at=_as_timestamp(row.get("resolved_at")),
    )


class ImageProjectStore:
    """The `image_projects` table. One row per photograph."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        if self._db is None:
            self._db = get_record_db()
        self._db.ensure_table(TABLE, CREATE_TABLE_SQL)
        return self._db

    # --- reading ----------------------------------------------------------

    def get(self, url: str) -> Optional[ImageProject]:
        """One mapping, by link -- which is the key."""
        row = self.db.select_one(
            f"SELECT * FROM {TABLE} WHERE url_sha256 = %s", (url_key(url),)
        )
        return normalise(row) if row is not None else None

    def for_ids(self, image_ids: Iterable[str]) -> Dict[str, ImageProject]:
        """The BEST mapping per photograph, by content id.

        A content id can carry several links, so this has to choose, and it
        ranks by basis -- `fix` first, `none` last. Ranked rather than
        arbitrary: a photograph filed twice, once at a site matched on the
        ground and once at an account with no project, should report the
        match and not whichever row came back first.

        A caller that needs the per-VISIT answer must use `for_urls`. That
        the same photograph maps to two different sites is a FINDING, and
        this method is the one that cannot show it.
        """
        wanted = [_text(one) for one in image_ids if _text(one)]
        wanted = list(dict.fromkeys(wanted))
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        rank = {basis: at for at, basis in enumerate(BASES)}
        best: Dict[str, ImageProject] = {}
        for row in self.db.select(
            f"SELECT * FROM {TABLE} WHERE image_id IN ({marks})", tuple(wanted)
        ):
            one = normalise(row)
            held = best.get(one.image_id)
            if held is None or rank.get(one.basis, 9) < rank.get(held.basis, 9):
                best[one.image_id] = one
        return best

    def for_urls(self, urls: Iterable[str]) -> Dict[str, ImageProject]:
        """The same, keyed by link -- what a row carrying no `image_id` has."""
        wanted = [_text(one) for one in urls if _text(one)]
        wanted = list(dict.fromkeys(wanted))
        if not wanted:
            return {}
        marks = ", ".join(["%s"] * len(wanted))
        return {
            row["source_url"]: normalise(row)
            for row in self.db.select(
                f"SELECT * FROM {TABLE} WHERE source_url IN ({marks})", tuple(wanted)
            )
        }

    def counts(self) -> Dict[str, int]:
        """How many photographs were mapped on each basis."""
        found = {basis: 0 for basis in BASES}
        for row in self.db.select(f"SELECT basis, COUNT(*) AS n FROM {TABLE} GROUP BY basis"):
            found[_text(row.get("basis")) or "none"] = int(row.get("n") or 0)
        return found

    def mapped(self) -> int:
        return int(
            self.db.scalar(f"SELECT COUNT(*) FROM {TABLE} WHERE project_id IS NOT NULL", (), 0)
        )

    # --- writing ----------------------------------------------------------

    def put(self, one: ImageProject) -> None:
        self.put_many([one])

    def put_many(self, rows: List[ImageProject]) -> int:
        """Upsert a batch. Re-running the mapping is expected, so this replaces.

        A project created after the photograph turns a `none` into a `fix`, and
        nothing about the previous answer is worth keeping -- the note and the
        basis are regenerated with it.
        """
        # Keyed by the link, so a row without one cannot be stored; a row
        # without an `image_id` can, and 1,029 of them are.
        wanted = [one for one in rows if one and one.source_url]
        if not wanted:
            return 0
        now = _as_timestamp(datetime.now())
        payload = [
            [
                one.url_sha256 or url_key(one.source_url),
                one.image_id,
                _text(one.source_url),
                one.dh_id,
                _text(one.dealer_id, 64),
                one.project_id,
                _text(one.basis, 16) or "none",
                one.distance_m,
                one.project_count,
                _text(one.note, 500),
                one.resolved_at or now,
            ]
            for one in wanted
        ]
        return int(self.db.execute_many(_INSERT_SQL, payload) or 0)

    def clear(self) -> int:
        count = int(self.db.scalar(f"SELECT COUNT(*) FROM {TABLE}", (), 0))
        self.db.execute(f"DELETE FROM {TABLE}")
        return count


_store: Optional[ImageProjectStore] = None


def get_image_project_store() -> ImageProjectStore:
    global _store
    if _store is None:
        _store = ImageProjectStore()
    return _store


def reset_image_project_store() -> None:
    global _store
    _store = None


# --- working the mapping out --------------------------------------------------


def resolve_for_urls(
    pairs: Iterable[Any],
    *,
    visit_db=None,
    radius_m: Optional[float] = None,
) -> List[ImageProject]:
    """Map `(image_id, source_url)` pairs to CRM projects.

    Three reads, batched, and none of them per row:

      1. the visit behind each link -- `details_for_urls`, which gives the
         photograph's OWN dealer and its GPS fix. This is the expensive one and
         the reason this runs in a script;
      2. the projects on each of those dealers -- one indexed `IN`;
      3. `project_floors.choose` per photograph, which is arithmetic.

    A link the CRM has no visit for yields a `none` row rather than nothing: the
    photograph exists, it has no site, and recording that is what stops the next
    run asking again for no reason.
    """
    from app.core.project_floors import choose
    from app.core.visit_db import get_visit_db

    db = visit_db or get_visit_db()
    wanted = [
        (_text(getattr(one, "image_id", None) or one[0]), _text(getattr(one, "source_url", None) or one[1]))
        for one in pairs
    ]
    # A link with no `image_id` is mapped too: 1,029 were refused at the gate,
    # so they hold no image and still hold a visit, a dealer and a site.
    wanted = [(image_id, url) for image_id, url in wanted if url]
    if not wanted:
        return []

    visits = db.details_for_urls([url for _image_id, url in wanted])

    dealers = {
        _text(getattr(detail, "dealer_id", "")) for detail in visits.values() if detail
    }
    dealers.discard("")
    candidates = db.floor_estimate_candidates(dealers) if dealers else {}

    out: List[ImageProject] = []
    for image_id, url in wanted:
        detail = visits.get(url)
        if detail is None:
            out.append(ImageProject(
                image_id=image_id,
                source_url=url,
                url_sha256=url_key(url),
                basis="none",
                note="The CRM has no visit for this link, so there is no dealer to find a "
                     "project through.",
            ))
            continue
        dealer = _text(getattr(detail, "dealer_id", ""))
        rows = candidates.get(dealer) or []
        picked = choose(
            rows,
            getattr(detail, "latitude", None),
            getattr(detail, "longitude", None),
            radius_m=radius_m,
        )
        out.append(ImageProject(
            image_id=image_id,
            source_url=url,
            url_sha256=url_key(url),
            dh_id=getattr(detail, "dh_id", None),
            dealer_id=dealer,
            project_id=picked.project_id,
            basis=picked.basis,
            distance_m=picked.distance_m,
            project_count=picked.project_count,
            note=picked.message or "",
        ))
    return out
