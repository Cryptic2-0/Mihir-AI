"""Photos that leave the checking set: refused at intake, or flagged and not cleared.

Soumya, 2026-11-02: a photo the door turned away or the verdict flagged is not a
reference a new upload should be judged against, so `candidates.gather` drops it
from every bucket, copies included. Nothing is deleted; the vector, the print and
the records stay, and the photo comes back the moment it is cleared.

  * **Refused** is per image: `image_pipeline.state` is `held` (the door refused it
    and no challenge released it) or `rejected_local`. A released refusal is in.
  * **Flagged** is per filing, `(image_id, subject)`: `submission_verdicts.fraud` is
    a fraud word and head office has not approved it -- an open review counts as
    not approved -- or head office upheld the review (`decision = 0`).

The same bytes can be filed more than once, and the flag sits on the filing, not
on the file. When a visit refiles an honest photo, the copy is flagged and the
original is not, and both have one image id. So a flagged image stays in while it
has a clean filing on record: a verdict that is not bad, or a link in `image_urls`
other than its bad filings' links (the corpus fill and pre-verdict history have
no verdict rows). Dropping it would hide the original, and the next reuse with it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, Optional, Set, Tuple

from app.core.pipeline_record import STATE_HELD, STATE_REJECTED_LOCAL, TABLE as PIPELINE_TABLE

__all__ = ["FLAGGED", "RuledOut", "RuledOutStore"]

# `fraud_check._FRAUD_WORDS`, which imports this module's caller and so cannot be
# imported here. tests/test_ruled_out.py holds the two equal.
FLAGGED = ("fraud", "suspected")

_REFUSED = (STATE_HELD, STATE_REJECTED_LOCAL)


@dataclass
class RuledOut:
    """What one lookup found, for the image ids it was asked about."""

    refused: Set[str] = field(default_factory=set)
    # image_id -> {(dh_id, source_url)} of each bad filing.
    bad_filings: Dict[str, Set[Tuple[Optional[int], str]]] = field(default_factory=dict)
    # Images with at least one filing that is not bad.
    clean: Set[str] = field(default_factory=set)

    def drops(self, candidate) -> bool:
        """Whether `candidate` leaves the checking set.

        A filing of the upload's own file (`same_image`) is judged as that filing:
        only a bad one leaves. The refusal is not asked of it, because the upload's
        own bytes passed the door to be here.
        """
        image_id = candidate.image_id
        if not image_id:
            return False
        bad = self.bad_filings.get(image_id) or set()
        if candidate.same_image:
            if candidate.dh_id is not None:
                return any(dh_id == candidate.dh_id for dh_id, _ in bad)
            return any(link == candidate.source_url for _, link in bad)
        if image_id in self.refused:
            return True
        return bool(bad) and image_id not in self.clean


class RuledOutStore:
    """Reads `RuledOut` out of the record database. Three queries, all by image id."""

    def __init__(self, db=None):
        self._db = db

    @property
    def db(self):
        from app.core.pipeline_record import PipelineStore
        from app.core.review_record import ReviewStore
        from app.core.submission_verdict import SubmissionVerdictStore
        from app.core.url_record import UrlRecordStore

        if self._db is None:
            from app.core.record_db import get_record_db

            self._db = get_record_db()
        # Each store's `db` creates (and for reviews, migrates) its own table.
        for store in (PipelineStore, ReviewStore, SubmissionVerdictStore, UrlRecordStore):
            store(self._db).db
        return self._db

    def lookup(self, image_ids: Iterable[str]) -> RuledOut:
        ids = sorted({str(one) for one in image_ids if one})
        found = RuledOut()
        if not ids:
            return found
        db = self.db
        found.refused = {
            row["image_id"] for row in db.select(
                f"SELECT image_id FROM {PIPELINE_TABLE} WHERE image_id = ANY(%s) AND state = ANY(%s)",
                (ids, list(_REFUSED)))
        }
        rows = db.select(
            "SELECT v.image_id, v.dh_id, v.source_url, v.fraud, r.decision "
            "FROM submission_verdicts v LEFT JOIN image_reviews r "
            "ON r.image_id = v.image_id AND r.subject = v.subject "
            "WHERE v.image_id = ANY(%s)", (ids,))
        for row in rows:
            decision = row.get("decision")
            flagged = str(row.get("fraud") or "").strip().lower() in FLAGGED
            if (flagged and decision != 1) or decision == 0:
                found.bad_filings.setdefault(row["image_id"], set()).add(
                    (row.get("dh_id"), str(row.get("source_url") or "")))
            else:
                found.clean.add(row["image_id"])
        unsure = sorted(set(found.bad_filings) - found.clean)
        if unsure:
            for row in db.select(
                    "SELECT image_id, source_url FROM image_urls WHERE image_id = ANY(%s)", (unsure,)):
                bad_links = {link for _, link in found.bad_filings[row["image_id"]]}
                if str(row.get("source_url") or "") not in bad_links:
                    found.clean.add(row["image_id"])
        return found
