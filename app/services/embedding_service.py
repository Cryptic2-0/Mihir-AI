"""Business logic for image ingestion, matching and search."""
import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core import costing, scene_match
from app.core.costing import Usage
from app.core.gemini_client import GeminiAPIError, get_gemini_client
from app.core.image_id import content_id, validate_image_id
from app.core.image_quality import QualityCheck, inspect_image
from app.core.intake_gate import check_intake
from app.core.intake_record import get_intake_record_store
from app.core.intake_record import to_row as to_intake_row
from app.core.match_record import get_match_record_store
from app.core.scene_record import get_scene_record_store
from app.core.uploads import sanitize_metadata
from app.core.url_record import get_url_record_store
from app.core.vector_store import get_vector_store
from app.core.vision_client import SceneAnalysis, get_vision_client
from app.models.schemas import (
    EmbedResult,
    IntakeReason,
    IntakeSummary,
    SceneReport,
    SearchResultItem,
    UsageReport,
)

logger = logging.getLogger(__name__)


def sql_timestamp() -> str:
    """Now, as a `TIMESTAMP` literal.

    One spelling everywhere -- vector metadata, the URL log, the match log, the
    scene log -- so a row written to the database and the same value read back
    off a vector are the same string. ISO 8601's `T` and `+00:00` are rejected
    by `TIMESTAMP`.
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def usage_report(usage: Usage, settings=None) -> UsageReport:
    return UsageReport(**usage.to_dict(settings))


def _usage_from_report(report: Optional[UsageReport]) -> Usage:
    """The inverse, so an ingest's usage can be added to a caller's running total."""
    if report is None:
        return Usage(estimated=False)
    return Usage(
        vision_input_tokens=report.vision_input_tokens,
        vision_output_tokens=report.vision_output_tokens,
        vision_thought_tokens=report.vision_thought_tokens,
        image_embed_tokens=report.image_embed_tokens,
        estimated=report.estimated,
    )


def scene_report_from_analysis(scene: SceneAnalysis) -> SceneReport:
    """The probe's answers in the shape the API reports them."""
    return SceneReport(
        status="success",
        people_count=scene.people_count,
        scene=scene.scene,
        construction_state=scene.construction_state,
        summary=scene.summary,
        equipment=list(scene.equipment),
        materials=list(scene.materials),
        activity_level=scene.activity_level,
        ppe_observed=scene.ppe_observed,
        model=scene.model or None,
        scene_text=scene.to_text(),
        fields=dict(scene.fields),
    )


def scene_report_from_record(record: Optional[Dict[str, Any]]) -> Optional[SceneReport]:
    """Turn a CSV row back into the report shape the API already returns.

    Same model as the one ingestion hands back, so a caller reading a search
    hit's scene does not have to special-case where it came from.
    """
    if not record:
        return None
    from app.core.image_fields import MODEL_FIELDS

    return SceneReport(
        status="success",
        # Only the names the record actually carries: a row written before a
        # field existed should read as silent on it, not as null-answered.
        fields={name: record[name] for name in MODEL_FIELDS if name in record},
        people_count=record.get("people_count"),
        scene=record.get("scene"),
        construction_state=record.get("construction_state"),
        summary=record.get("summary"),
        equipment=list(record.get("equipment") or []),
        materials=list(record.get("materials") or []),
        activity_level=record.get("activity_level"),
        ppe_observed=list(record.get("ppe_observed") or []),
        model=record.get("vision_model"),
        scene_text=record.get("scene_text"),
        recorded=True,
    )


@dataclass
class StoredImage:
    """Outcome of persisting a query image during a match request.

    Carries the ingest's scene answers when there were any, so a /match that
    indexed its upload is not billed for a second probe of the same picture.

    `indexed` is the only kind of persistence there is now. The bytes are never
    kept -- the S3 link an image came from is the copy -- so `image_id` is what
    the picture *would* be filed under, and is what it IS filed under when the
    caller asked for the query to be indexed.
    """

    image_id: str
    indexed: bool
    scene: Optional[SceneReport] = None
    usage: Usage = field(default_factory=lambda: Usage(estimated=False))


class EmbeddingService:
    """Coordinates the embedding provider, the vector index and the file store.

    Pinecone's client and both record stores are synchronous, so every call into
    them is dispatched to a worker thread; running them inline would block the
    event loop and stall all other in-flight requests.
    """

    def __init__(self, gemini_client=None, vector_store=None, vision_client=None, record_store=None, url_store=None, match_store=None):
        self.settings = get_settings()
        self.gemini = gemini_client or get_gemini_client()
        self.store = vector_store or get_vector_store()
        # Resolved on first use: an instance that only serves searches has no
        # reason to open the vision endpoint.
        self._vision = vision_client
        self._records = record_store
        self._urls = url_store
        self._matches = match_store

    @property
    def vision(self):
        """The vision probe, or None when scene analysis is switched off."""
        if not self.settings.scene_analysis_enabled:
            return None
        if self._vision is None:
            self._vision = get_vision_client()
        return self._vision

    @property
    def records(self):
        """The `image_scenes` table -- the readable copy of the scene answers."""
        if self._records is None:
            self._records = get_scene_record_store()
        return self._records

    @property
    def urls(self):
        """The `image_urls` table -- submitted links, keyed by the URL itself."""
        if self._urls is None:
            self._urls = get_url_record_store()
        return self._urls

    @property
    def matches(self):
        """The `image_matches` table -- one row per candidate considered."""
        if self._matches is None:
            self._matches = get_match_record_store()
        return self._matches

    # --- ingestion ----------------------------------------------------------

    async def ingest_image(self, image_bytes: bytes, mime_type: str, image_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None, with_scene: Optional[bool] = None, with_intake: Optional[bool] = None) -> EmbedResult:
        """Embed an image, read its scene, and index the one vector.

        One vector, and only one: the image. The scene answers ride along as
        metadata on it and as a row in `image_scenes`, but nothing embeds them --
        a second `embedContent` call per image doubled the spend against the
        free tier's 1,000-a-day ceiling to buy a cosine between two pieces of
        the same model's prose.

        Returns a per-item result rather than raising, so batch callers get a
        partial success instead of an all-or-nothing failure. Only the image
        embedding is load-bearing: a failed scene probe is reported on the
        result and the image is still indexed.

        The bytes are not kept. Every image reaching this service came from an
        S3 link, that link is recorded on the vector and in `image_urls`, and it
        is where the picture actually lives -- so a second copy on this disk was
        66 MB of duplicate that nothing read and that grew with every run.

        `with_scene` overrides SCENE_ANALYSIS_ENABLED for this one image. None
        follows the setting; False is the vector-only path, which is the
        difference between $0.002828 and $0.000181 an image and so is worth
        being a per-request decision rather than a deployment-wide one. It can
        only ever switch the probe *off*: a run cannot turn on a vision client
        the install was started without.

        **Nothing is ever bought twice.** `image_id` is a hash of the bytes, so
        the same photograph arriving under a second link resolves to the same id
        -- and in this corpus that is not an edge case, it is the thing the
        service exists to find. `_already_held` asks the two stores what is
        there before anything is sent, and the answer decides what runs:

            vector + scene   nothing is called. The stored row comes back with
                             `reused` set and a zero bill.
            vector, no scene the probe runs and the embedding does NOT. Half an
                             ingest is completed for the price of its missing
                             half, instead of paying for both again.
            neither          the ordinary path.

        A store that cannot be asked is treated as holding nothing: an ingest
        that runs twice costs money, but one skipped on a failed lookup loses
        the image, and only the second is unrecoverable.

        **The intake gate runs first, on images new to the corpus.**
        `with_intake` overrides INTAKE_GATE_INGEST for this one image, the same
        way `with_scene` overrides the probe. A refused photograph comes back
        with `status="refused"`, nothing embedded and nothing probed -- so this
        method has three outcomes rather than two, and a caller counting
        successes against errors will otherwise file a refusal as neither.
        """
        resolved_id = image_id or content_id(image_bytes)
        # Kept outside the try so the failure path can report it. Google bills
        # for a call that answered, whatever happened to the ingest afterwards,
        # and an error result that says nothing about what it spent is how a
        # run of nothing but failures reports itself as free.
        usage = Usage(estimated=False)
        try:
            validate_image_id(resolved_id)
            want_scene = with_scene is not False and bool(self.settings.scene_analysis_enabled)
            held, stored_scene = await self._already_held(resolved_id, want_scene)
            if held is not None and (stored_scene is not None or not want_scene):
                return self._reused(resolved_id, held, stored_scene, want_scene)

            # The gate in front of the corpus. Only for an image that is NEW to
            # it: a photograph already holding a vector is past this door, and
            # re-checking it would spend $0.000582 to be told what the corpus
            # already acted on. A refusal stops here -- nothing is embedded,
            # nothing is probed, and the only trace is the row in `image_intake`.
            intake = await self._intake(
                image_bytes, mime_type, with_intake, new=held is None, metadata=metadata
            )
            if intake is not None:
                usage = usage + intake.usage
                if intake.reupload_required:
                    return self._refused(resolved_id, intake, usage)

            embedding, scene, scene_error, burned, embed_error, quality = await self._embed_and_probe(
                image_bytes,
                mime_type,
                with_scene=with_scene,
                # The vector is already here. Re-deriving it would return the
                # same numbers for the same money.
                skip_embed=held is not None,
            )
            # Counted before the embed's failure is raised: the probe ran
            # alongside it and is billed whether or not the embed survived.
            # Added to, not assigned: the intake check above already spent, and
            # an ingest that reports only the probe understates what it cost.
            usage = usage + costing.from_scene(scene) + costing.from_usage_metadata(burned)
            if embed_error is not None:
                raise embed_error
            if embedding is not None:
                usage = usage + Usage(image_embed_tokens=costing.IMAGE_EMBED_TOKENS)
            else:
                # Nothing was embedded because the vector was already here. Its
                # values are read back so the metadata below can be refreshed
                # with the scene that was missing; a backend that cannot return
                # them leaves the vector alone and the scene row is written on
                # its own, which is what every reader of the questionnaire uses.
                embedding = await self._stored_vector(resolved_id)

            meta = sanitize_metadata(dict(metadata or {}))
            meta["mime_type"] = mime_type
            meta["content_sha256"] = content_id(image_bytes, prefix="sha")[4:]
            meta["size_bytes"] = len(image_bytes)
            if embedding is not None:
                meta["dimensions"] = len(embedding)
            elif isinstance(held, dict) and held.get("dimensions"):
                meta["dimensions"] = held["dimensions"]
            meta["ingested_at"] = sql_timestamp()
            if scene is not None:
                # On the image vector too, so /images/{id} and every search hit
                # carry the scene without a second lookup.
                meta.update(sanitize_metadata(scene.to_metadata()))

            report = self._scene_report(scene, scene_error, with_scene=with_scene, quality=quality)
            meta.update(self._ingest_metadata(report, usage))
            if quality is not None:
                # Written on passes as well as skips: the thresholds are only
                # re-fittable, and a skip only arguable, if the numbers behind
                # the images that went through were kept too.
                meta.update(sanitize_metadata(quality.to_metadata()))
            if intake is not None:
                # Only an ACCEPTED photograph reaches this line -- a refusal
                # returned above and never got a vector. `to_metadata` is empty
                # for anything but an accept, so this cannot write a refusal onto
                # an image even if the order above ever changes.
                meta.update(sanitize_metadata(intake.to_metadata()))

            if embedding is not None:
                await run_in_threadpool(
                    self.store.upsert, ids=[resolved_id], embeddings=[embedding], metadatas=[meta]
                )
            await self._record_scene(resolved_id, scene, report, usage, meta)
            return EmbedResult(
                image_id=resolved_id,
                status="success",
                embedded=held is None,
                dimensions=meta.get("dimensions"),
                scene=report,
                usage=usage_report(usage, self.settings),
            )
        except Exception as exc:
            logger.exception("Failed to ingest image_id=%s", resolved_id)
            return EmbedResult(
                image_id=resolved_id,
                status="error",
                message=str(exc),
                # Whatever had been billed by the time this fell over. Zero when
                # it failed before any call went out, which is the honest answer
                # in that case rather than a missing one.
                usage=usage_report(usage, self.settings),
            )

    # --- the gate in front of the corpus --------------------------------------

    async def _intake(self, image_bytes: bytes, mime_type: str,
                      with_intake: Optional[bool], new: bool,
                      metadata: Optional[Dict[str, Any]] = None):
        """Run the intake check, or None when it does not apply to this image.

        None for three separate reasons, and they are worth keeping apart:
        the gate is off, the caller switched it off for this image, or the image
        is already in the corpus and is therefore past the door already.

        A check that fails is not a refusal -- see `app/core/intake_gate.py`.
        The result comes back with `status="error"`, `reupload_required` false
        and whatever the failed call was billed, and the ingest carries on. An
        outage must not be recorded as a corpus of bad photography.
        """
        if with_intake is False or not new:
            return None
        if with_intake is None and not self.settings.intake_gate_ingest:
            return None

        result = await check_intake(image_bytes, mime_type, self.settings)
        if result.status == "disabled":
            return None
        self._record_intake(result, image_bytes, mime_type, metadata)
        return result

    def _record_intake(self, result, image_bytes: bytes, mime_type: str = "",
                       metadata: Optional[Dict[str, Any]] = None) -> None:
        """One row in `image_intake`, for accepts as much as for refusals.

        **The link goes on the row.** Every URL-driven caller of `ingest_image`
        already puts `source_url` on the metadata it passes -- the ingest, the
        area fill, the watcher's circle -- so the row can carry where the
        photograph came from, and the Turned away screen can show the picture a
        refusal is about. It used to be left empty on the reasoning that
        "ingestion knows the link, not the field officer": the second half is
        true and the first half was simply not passed down, which left every row
        written by this path with no way back to its photograph.

        **The dealer comes from the CRM, by the link.** Ingestion is not told who
        filed the visit -- but the link it already has IS the join: the visit
        table is keyed on `selfieimage_s3`, so the dealer, the visit id and the
        field user can all be read back from it rather than invented. That
        lookup is `details_for_urls`, which batches and caches per process,
        misses included; the watcher and the area fill have almost always
        resolved the same link moments earlier, so this is normally free. On a
        genuine miss it is one unindexed scan, paid once for that link and never
        again -- see `VisitDatabase.details_for_urls`.

        A caller that already knows the identity passes it on the metadata and is
        believed without asking; nothing here overwrites what it was told. With
        no link and no identity the three fields stay empty, which remains the
        honest answer -- inventing one would be worse than a null.

        Never fatal, and never the caller's problem: an ingest that fell over
        because a log was unreachable would be a worse failure than a missing row.
        """
        if not self.settings.intake_log_enabled:
            return
        link = str((metadata or {}).get("source_url") or "").strip()
        image_id = content_id(image_bytes)
        try:
            row = to_intake_row(result, image_id=image_id, source_url=link,
                                identity=self._visit_identity(metadata, link),
                                settings=self.settings)
            key = get_intake_record_store().put(row)
        except Exception as exc:  # noqa: BLE001 -- a log must not fail an ingest
            logger.warning("Could not record the intake check: %s", exc)
            return

        # And the photograph itself, on the same terms the endpoint keeps it: a
        # link can expire or be re-signed, and a refused image is never ingested
        # so nothing else in this service will ever hold a copy of it.
        if key and getattr(self.settings, "intake_photo_enabled", False):
            try:
                from app.core.intake_photo import get_intake_photo_store

                get_intake_photo_store().put(
                    key, image_bytes, image_id=image_id, mime_type=mime_type,
                    longest_edge=int(getattr(self.settings, "intake_photo_px", 320) or 320),
                    keep_original=bool(getattr(self.settings, "intake_keep_original", False)),
                )
            except Exception as exc:  # noqa: BLE001 -- a picture must not fail an ingest
                logger.warning("Could not store the intake photograph: %s", exc)

    def _visit_identity(self, metadata: Optional[Dict[str, Any]], link: str) -> Dict[str, Any]:
        """Who filed the photograph: what the caller said, else what the link says.

        The caller wins where it answered. A watcher run holds the `VisitDetail`
        it is working from and can say so outright, and re-deriving that from the
        database would be slower and no more true.

        Never raises and never blocks the check: a gate that failed because the
        CRM was unreachable would refuse photographs for a reason that has
        nothing to do with them.
        """
        meta = metadata or {}
        given = meta.get("identity") or {}

        # Two shapes, because two callers grew them separately: the routes pass a
        # nested `identity={...}`, and `area_embed._embed_one` puts `dealer_id`
        # flat on the metadata beside `source_url`. The nested one wins where
        # both answer. Reading only the first is what left every photograph
        # embedded for a circle -- and every decoy -- with a blank dealer on the
        # Turned away screen, findable by nothing.
        def _pick(name):
            for value in (given.get(name), meta.get(name)):
                if str(value or "").strip():
                    return value
            return None

        known = {
            "dh_id": _pick("dh_id"),
            "dealer_id": _pick("dealer_id"),
            "post_user": _pick("post_user"),
            "visit_date": _pick("visit_date"),
        }
        if any(known.values()) or not link:
            return known

        try:
            from app.core.visit_db import get_visit_db

            found = get_visit_db().details_for_urls([link]).get(link)
        except Exception as exc:  # noqa: BLE001 -- the CRM must not fail a check
            logger.debug("Could not read the visit behind %s: %s", link, exc)
            return known
        if found is None:
            return known
        return {
            "dh_id": getattr(found, "dh_id", None),
            "dealer_id": getattr(found, "dealer_id", None),
            "post_user": getattr(found, "post_user", None),
            "visit_date": getattr(found, "visit_date", None),
        }

    def _refused(self, image_id: str, intake, usage: Usage) -> EmbedResult:
        """The third outcome: the photograph was not allowed into the corpus.

        Deliberately not an error. Nothing went wrong -- the check ran, answered,
        and the answer was no. `message` is the sentence written for whoever has
        to take the photograph again, because that is the only part of this a
        person acts on.
        """
        logger.info("Intake refused image_id=%s (%s)", image_id, intake.primary_reason)
        return EmbedResult(
            image_id=image_id,
            status="refused",
            embedded=False,
            message=intake.reasons[0]["message"] if intake.reasons else None,
            intake=IntakeSummary(
                verdict=intake.verdict,
                stage=intake.stage,
                reasons=[IntakeReason(**reason) for reason in intake.reasons],
                primary_reason=intake.primary_reason,
                note=intake.note,
                confidence=intake.confidence,
            ),
            usage=usage_report(usage, self.settings),
        )

    # --- what is already here -----------------------------------------------

    async def _already_held(
        self, image_id: str, want_scene: bool
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        """What the corpus already holds for these bytes: the vector, the scene.

        Two cheap local lookups in front of two paid remote ones. `image_id` is
        a content hash, so this is not a cache -- it is the same photograph,
        and re-deriving a vector or a questionnaire from identical bytes is
        guaranteed to return what is already stored.

        Returns `(vector_metadata, scene_row)`, either or both None. A lookup
        that *fails* returns None rather than propagating: the cost of being
        wrong that way is one duplicate ingest, and the cost of being wrong the
        other way is an image silently never indexed.

        With no `image_scenes` table to consult -- `SCENE_LOG_ENABLED` off --
        the vector's own metadata is the only record of the probe, so
        `scene_status` on it stands in for the row.
        """
        try:
            held = await run_in_threadpool(self.store.get, image_id)
        except Exception as exc:
            logger.warning("Could not ask the index about image_id=%s: %s", image_id, exc)
            return None, None
        if held is None:
            return None, None
        held = dict(held)
        if not want_scene:
            return held, None
        if not self.settings.scene_log_enabled:
            # Nowhere to read a row back from. The vector says whether the probe
            # ever answered, and that is the whole of what is knowable here.
            return held, (held if held.get("scene_status") == "success" else None)
        try:
            row = await run_in_threadpool(self.records.get, image_id)
        except Exception as exc:
            logger.warning("Could not read the scene row for image_id=%s: %s", image_id, exc)
            return held, None
        return held, (dict(row) if row else None)

    def _reused(
        self,
        image_id: str,
        held: Dict[str, Any],
        stored_scene: Optional[Dict[str, Any]],
        want_scene: bool,
    ) -> EmbedResult:
        """The answer for an image the corpus already holds. Costs nothing.

        `status` is still "success" -- the image *is* in the index, which is
        what every caller of this method is asking for -- and `reused` is how a
        caller tells that apart from work having been done. The usage is a
        genuine zero, not an omission.
        """
        report = scene_report_from_record(stored_scene) if stored_scene else None
        if report is not None:
            report.status = "reused"
        elif not want_scene:
            report = SceneReport(status="disabled")
        logger.info("image_id=%s is already indexed; nothing was embedded or probed", image_id)
        return EmbedResult(
            image_id=image_id,
            status="success",
            reused=True,
            embedded=False,
            dimensions=held.get("dimensions"),
            scene=report,
            usage=usage_report(Usage(estimated=False), self.settings),
        )

    async def _stored_vector(self, image_id: str) -> Optional[List[float]]:
        """The vector already in the index, when this backend can hand it back.

        Only `PgVectorStore` carries `get_vector` -- see its docstring on why
        the interface does not. Absent, the caller skips the upsert rather than
        paying `embedContent` to reconstruct something already stored.
        """
        reader = getattr(self.store, "get_vector", None)
        if reader is None:
            return None
        try:
            return await run_in_threadpool(reader, image_id)
        except Exception as exc:
            logger.warning("Could not read the stored vector for image_id=%s: %s", image_id, exc)
            return None

    def _ingest_metadata(self, report: SceneReport, usage: Usage) -> Dict[str, Any]:
        """The rest of the ingest record, for the image vector's metadata.

        Everything `image_scenes` holds that the scene answers alone do not:
        whether the probe answered, what it wrote, and what the whole ingest
        cost. Written so Pinecone is a complete record of the ingest rather than
        a pointer to one -- a match hit carries the tokens and dollars its image
        was indexed for, with no table lookup involved.
        """
        return sanitize_metadata(
            {
                "scene_status": report.status,
                "scene_text": report.scene_text,
                "vision_input_tokens": usage.vision_input_tokens,
                "vision_output_tokens": usage.vision_output_tokens,
                "vision_thought_tokens": usage.vision_thought_tokens,
                "image_embed_tokens": usage.image_embed_tokens,
                "total_tokens": usage.total_tokens,
                "cost_usd": round(usage.cost_usd(self.settings), 8),
            }
        )

    # --- scene analysis -----------------------------------------------------

    async def _embed_and_probe(self, image_bytes: bytes, mime_type: str, with_scene: Optional[bool] = None, skip_embed: bool = False) -> Tuple[Optional[List[float]], Optional[SceneAnalysis], Optional[str], Dict[str, Any], Optional[Exception], Optional[QualityCheck]]:
        """Embed the image and read its scene concurrently.

        Two different endpoints and neither result feeds the other, so running
        them in sequence would only add the slower one's latency to every
        ingest.

        `skip_embed` is the half-ingested image: the vector is already in the
        index and only the questionnaire is missing. The first return value is
        then None and no `embedContent` goes out, which is the difference
        between $0.002828 and $0.002647 for an image the corpus half-holds --
        and, against a free tier that allows 1,000 embeddings a day, the
        difference between one of them and none.

        The fourth return value is what a *failed* probe was billed for, which
        is zero on success and on a failure that never reached the model.

        The fifth is the embed's own failure, **returned rather than raised**.
        The two calls run together, so an embed that fails does so alongside a
        probe that may well have succeeded and been billed for it -- and
        letting the embed's exception out of the gather would discard that
        answer along with its cost. The caller raises it a moment later, once
        the probe's spend has been counted.

        The sixth is the local quality gate's finding, or None when no probe was
        going to run anyway and there was therefore nothing to gate.
        """
        # None follows the setting; False switches the probe off for this image.
        # Never the other way round -- `self.vision` is already None when the
        # install has no vision client, and a request cannot conjure one.
        vision = None if with_scene is False else self.vision
        if skip_embed and vision is None:
            # Nothing left to do: the vector is held and no probe was wanted.
            # Reached only if a caller asks for work that `ingest_image` would
            # already have answered from the store.
            return None, None, None, {}, None, None
        if skip_embed:
            scene, error, burned, quality = await self._gated_probe(vision, image_bytes, mime_type)
            return None, scene, error, burned, None, quality

        embed = self.gemini.embed_image(
            image_bytes=image_bytes, mime_type=mime_type, task_type="RETRIEVAL_DOCUMENT"
        )
        if vision is None:
            try:
                return await embed, None, None, {}, None, None
            except Exception as exc:
                # No probe ran, so nothing was spent that needs preserving --
                # but the shape of the answer stays the same either way.
                return None, None, None, {}, exc, None

        embedding, probe = await asyncio.gather(
            embed, self._gated_probe(vision, image_bytes, mime_type), return_exceptions=True
        )
        if isinstance(probe, BaseException):
            # _gated_probe does not raise, so this is belt-and-braces.
            scene, error, burned, quality = None, str(probe), {}, None
        else:
            scene, error, burned, quality = probe

        if isinstance(embedding, BaseException):
            if not isinstance(embedding, Exception):
                # Cancellation is the run being torn down, not an ingest that
                # failed; it has to keep propagating.
                raise embedding
            return None, scene, error, burned, embedding, quality
        return embedding, scene, error, burned, None, quality

    async def _gated_probe(self, vision, image_bytes: bytes, mime_type: str) -> Tuple[Optional[SceneAnalysis], Optional[str], Dict[str, Any], Optional[QualityCheck]]:
        """Look at the picture locally first, and only then pay to have it read.

        The gate is the cheap half of this pair by a factor of about 50,000:
        8.7 ms of CPU, which is $0.00000005 of the t4g.medium this runs on,
        against $0.0026 of vision. It sits deliberately inside this coroutine
        rather than in front of the gather -- run before the two calls are
        launched it would add its own latency to every ingest, where here it
        overlaps the embedding call that was going to happen regardless.

        A refusal returns no scene, no error and no spend. It is not a failure:
        `_scene_report` renders it as "skipped", which is the difference between
        "the answers are missing and something should go and get them" and "the
        answers were never worth buying for this image".
        """
        quality = await run_in_threadpool(inspect_image, image_bytes, self.settings)
        if not quality.usable:
            logger.info("Vision probe skipped: %s", quality.reason)
            return None, None, {}, quality
        scene, error, burned = await self._probe(vision, image_bytes, mime_type)
        return scene, error, burned, quality

    @staticmethod
    async def _probe(vision, image_bytes: bytes, mime_type: str) -> Tuple[Optional[SceneAnalysis], Optional[str], Dict[str, Any]]:
        """Run the vision probe. Never raises.

        The probe is an extra, and the free tier rate-limits it hard enough
        that failures are expected; losing the image's embedding over one would
        be the wrong trade.
        """
        try:
            scene = await vision.analyse_image(image_bytes=image_bytes, mime_type=mime_type)
            return scene, None, {}
        except GeminiAPIError as exc:
            logger.warning("Scene analysis failed: %s", exc)
            return None, str(exc), exc.usage
        except Exception as exc:
            logger.warning("Scene analysis failed: %s", exc)
            return None, str(exc), {}

    def _scene_report(self, scene: Optional[SceneAnalysis], error: Optional[str], with_scene: Optional[bool] = None, quality: Optional[QualityCheck] = None) -> SceneReport:
        """The probe's outcome, in the shape the API reports it.

        No model call and nothing stored: the answers travel as metadata on the
        image vector and as a row in `image_scenes`, both written by the caller.
        This used to embed the description as a vector of its own -- hence a
        coroutine returning a `Usage` -- and no longer does.

        A probe that was never asked to run reports "disabled", not "error" --
        whether it was switched off by the setting or by this one request. The
        difference matters downstream: an error means a scene is missing that
        should be there, and something should go and get it.

        "skipped" is that same distinction drawn one step finer: the probe was
        enabled and was not run, because the local gate found nothing on the
        picture worth paying to have read. The reason travels with it, so the
        decision can be argued with afterwards.
        """
        if with_scene is False or not self.settings.scene_analysis_enabled:
            return SceneReport(status="disabled")
        if quality is not None and not quality.usable:
            return SceneReport(status="skipped", message=quality.reason)
        if scene is None:
            return SceneReport(
                status="error", message=error or "The vision probe returned nothing"
            )
        return scene_report_from_analysis(scene)

    async def _record_scene(self, image_id: str, scene: Optional[SceneAnalysis], report: SceneReport, usage: Usage, image_meta: Dict[str, Any]) -> None:
        """Write the readable row that the vector is joined to.

        Best effort, and deliberately last: the vectors are the working index,
        and a disk that will not take a CSV row is not a reason to fail an
        ingest that has already succeeded everywhere else.
        """
        if not self.settings.scene_log_enabled or scene is None:
            return
        row = {
            # The questionnaire first, so the eight names below -- which are
            # aliases into it -- win on the keys the two share.
            **scene.to_row(),
            "image_id": image_id,
            "created_at": sql_timestamp(),
            "people_count": scene.people_count,
            "scene": scene.scene,
            "construction_state": scene.construction_state,
            "summary": scene.summary,
            "equipment": list(scene.equipment),
            "materials": list(scene.materials),
            "activity_level": scene.activity_level,
            "ppe_observed": scene.ppe_observed,
            "scene_text": scene.to_text(),
            "vision_model": scene.model,
            "answer_temperature": scene.answer_temperature,
            "scene_truncated": scene.truncated,
            "vision_input_tokens": usage.vision_input_tokens,
            "vision_output_tokens": usage.vision_output_tokens,
            "vision_thought_tokens": usage.vision_thought_tokens,
            "image_embed_tokens": usage.image_embed_tokens,
            "total_tokens": usage.total_tokens,
            "cost_usd": round(usage.cost_usd(self.settings), 8),
            "filename": image_meta.get("filename"),
            "mime_type": image_meta.get("mime_type"),
            "content_sha256": image_meta.get("content_sha256"),
        }
        try:
            await run_in_threadpool(self.records.put, row)
            report.recorded = True
        except Exception as exc:
            logger.warning("Could not write the scene record for image_id=%s: %s", image_id, exc)

    # --- the URL log --------------------------------------------------------

    async def record_url(self, source_url: str, result: Optional[EmbedResult] = None, message: Optional[str] = None, size_bytes: int = 0, mime_type: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Log one submitted URL and what became of it.

        Called for failures as well as successes -- a link that would not
        download is the single most useful thing this file records, and it is
        the one outcome that never reaches `ingest_image` at all.

        Best effort, and deliberately last: the vectors are the working index,
        and a database that will not take a row is not a reason to fail an
        ingest that has already succeeded everywhere else.
        """
        if not self.settings.url_log_enabled or not source_url:
            return
        usage = result.usage if result is not None else None
        row = {
            "source_url": source_url,
            "image_id": result.image_id if result is not None and result.status == "success" else "",
            "ingested_at": sql_timestamp(),
            "status": result.status if result is not None else "error",
            "message": message or (result.message if result is not None else None),
            "mime_type": mime_type,
            "content_sha256": (metadata or {}).get("content_sha256"),
            "size_bytes": size_bytes,
            "vector_indexed": result is not None and result.status == "success",
            "dimensions": result.dimensions if result is not None else 0,
            "total_tokens": usage.total_tokens if usage is not None else 0,
            "cost_usd": usage.cost_usd if usage is not None else 0.0,
            "metadata_json": json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
        }
        try:
            await run_in_threadpool(self.urls.put, row)
        except Exception as exc:
            logger.warning("Could not write the URL record for %s: %s", source_url, exc)

    async def url_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        image_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """One page of the URL log, filtered in SQL.

        The filter and the window both go to the database. They used to be
        applied in Python to a full read of the CSV, which was free when the
        whole log was already in memory and is not free now -- "read a million
        rows to show fifty" is the mistake the table exists to avoid.
        """
        if not self.settings.url_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.urls.all, limit, offset, status, image_id)
        except Exception as exc:
            logger.warning("Could not read the URL records: %s", exc)
            return []

    async def url_record(self, source_url: str) -> Optional[Dict[str, Any]]:
        if not self.settings.url_log_enabled:
            return None
        return await run_in_threadpool(self.urls.get, source_url)

    async def known_urls(self, urls: List[str]) -> Set[str]:
        """Which of these links the log has already seen, in one query.

        An empty set when the log is off or unreadable, which is the safe
        direction: a caller using this to skip work will do the work rather than
        skip something it could not confirm.
        """
        if not self.settings.url_log_enabled or not urls:
            return set()
        try:
            return await run_in_threadpool(self.urls.known, urls)
        except Exception as exc:
            logger.warning("Could not check which URLs are already logged: %s", exc)
            return set()

    async def recorded_match(self, url: str) -> List[Dict[str, Any]]:
        """The most recent check of this link, or an empty list.

        Empty when the log is off or unreadable, which is the safe direction: a
        caller using this to avoid a model call will make the call rather than
        serve an answer it could not confirm.
        """
        if not self.settings.match_log_enabled or not url:
            return []
        try:
            return await run_in_threadpool(self.matches.latest_for_query_url, url)
        except Exception as exc:
            logger.warning("Could not look up an earlier check of %s: %s", url, exc)
            return []

    async def urls_for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every link that resolved to one image, joined by image_id."""
        if not self.settings.url_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.urls.for_image, image_id)
        except Exception as exc:
            logger.warning("Could not read the URL records for image_id=%s: %s", image_id, exc)
            return []

    async def url_count(self, status: Optional[str] = None, image_id: Optional[str] = None) -> int:
        if not self.settings.url_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.urls.count, status, image_id)
        except Exception as exc:
            logger.warning("Could not count the URL records: %s", exc)
            return 0

    async def url_totals(self) -> Dict[str, Any]:
        empty = {
            "urls": 0, "indexed": 0, "failed": 0, "images": 0,
            "total_tokens": 0, "total_cost_usd": 0.0,
        }
        if not self.settings.url_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.urls.totals)
        except Exception as exc:
            logger.warning("Could not total the URL records: %s", exc)
            return empty

    # --- the match log ------------------------------------------------------

    async def record_match(self, query_image_id: str, query_url: str, candidates: List[Dict[str, Any]], threshold: float, primary_match_found: bool, primary_image_id: Optional[str] = None, ranked_by: str = "image", message: str = "", query_scene: Optional[SceneReport] = None, usage: Optional[UsageReport] = None, metadata: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """Log one match check: one row per candidate, sharing a `match_id`.

        `candidates` are already in rank order, each a dict of the fields this
        module needs -- image_id, url, score, the scene comparison and the
        candidate's own scene answers.

        `is_primary` marks the candidate the caller reported as the match, which
        is why `primary_image_id` is passed in rather than assumed to be rank 0.
        Rank is *display* order, and once the scene evidence has re-ranked a list
        the winner on the image score is somewhere else in it -- so "rank 0, if
        anything passed" marked the wrong row on exactly the checks where it
        mattered. Falls back to rank 0 when the caller names nobody, which is what
        every row written before this meant.

        A check that returned nothing still writes one row, so an empty corpus
        or an over-tight filter leaves a trace rather than a gap.

        Returns the `match_id`, or None when logging is off or the write failed.
        Best effort throughout: the answer has already been computed by the time
        this runs, and a database that will not take a row is not a reason to
        withhold it.
        """
        if not self.settings.match_log_enabled:
            return None
        from app.core.match_record import match_id_for, row_key

        checked_at = sql_timestamp()
        match_id = match_id_for(query_image_id, checked_at, query_url)
        shared = {
            "match_id": match_id,
            "checked_at": checked_at,
            "query_image_id": query_image_id,
            "query_url": query_url,
            "query_scene": query_scene.scene if query_scene else None,
            "query_construction_state": query_scene.construction_state if query_scene else None,
            "threshold": threshold,
            "primary_match_found": primary_match_found,
            "verdict": "match" if primary_match_found else "no_match",
            "ranked_by": ranked_by,
            "total_candidates": len(candidates),
            "total_tokens": usage.total_tokens if usage else 0,
            "cost_usd": usage.cost_usd if usage else 0.0,
            "message": message,
            "metadata_json": json.dumps(metadata or {}, sort_keys=True, separators=(",", ":")),
        }

        rows: List[Dict[str, Any]] = []
        for rank, candidate in enumerate(candidates or [{}]):
            comparison = candidate.get("comparison") or {}
            scene = candidate.get("scene") or {}
            ingest = candidate.get("ingest") or {}
            rows.append(
                {
                    **shared,
                    "match_row_id": row_key(match_id, rank),
                    "candidate_rank": rank,
                    # The named winner, or rank 0 when nobody was named.
                    "is_primary": bool(
                        primary_match_found
                        and (
                            candidate.get("image_id") == primary_image_id
                            if primary_image_id
                            else rank == 0
                        )
                    ),
                    "candidate_image_id": candidate.get("image_id"),
                    "candidate_url": candidate.get("url"),
                    "candidate_scene": scene.get("scene"),
                    "candidate_construction_state": scene.get("construction_state"),
                    "candidate_ingested_at": candidate.get("ingested_at") or ingest.get("ingested_at"),
                    "image_score": candidate.get("score"),
                    "agreement": comparison.get("agreement"),
                    # Falls back to the image score, which is what the ranking
                    # used when there was no scene evidence to blend in.
                    "combined_score": comparison.get("combined_score", candidate.get("score")),
                    "matched_fields": comparison.get("matched_fields"),
                    "differing_fields": comparison.get("differing_fields"),
                }
            )

        try:
            await run_in_threadpool(self.matches.put_many, rows)
        except Exception as exc:
            logger.warning("Could not write the match record for %s: %s", query_image_id, exc)
            return None
        return match_id

    async def match_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """One page of the match log, filtered in SQL -- see `url_records`."""
        if not self.settings.match_log_enabled:
            return []
        try:
            return await run_in_threadpool(
                self.matches.all, limit, offset, match_id, candidate_image_id, verdict, primary_only
            )
        except Exception as exc:
            logger.warning("Could not read the match records: %s", exc)
            return []

    async def match_record_group(self, match_id: str) -> List[Dict[str, Any]]:
        """Every row of one check, in rank order."""
        if not self.settings.match_log_enabled:
            return []
        return await run_in_threadpool(self.matches.for_match, match_id)

    async def matches_for_image(self, image_id: str) -> List[Dict[str, Any]]:
        """Every check this ingested image was ever a candidate in."""
        if not self.settings.match_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.matches.for_candidate, image_id)
        except Exception as exc:
            logger.warning("Could not read the match records for image_id=%s: %s", image_id, exc)
            return []

    async def match_count(
        self,
        match_id: Optional[str] = None,
        candidate_image_id: Optional[str] = None,
        verdict: Optional[str] = None,
        primary_only: bool = False,
    ) -> int:
        if not self.settings.match_log_enabled:
            return 0
        try:
            return await run_in_threadpool(
                self.matches.count, match_id, candidate_image_id, verdict, primary_only
            )
        except Exception as exc:
            logger.warning("Could not count the match records: %s", exc)
            return 0

    async def match_totals(self) -> Dict[str, Any]:
        empty = {
            "rows": 0, "checks": 0, "matched": 0, "unmatched": 0,
            "candidates_considered": 0, "total_tokens": 0, "total_cost_usd": 0.0,
        }
        if not self.settings.match_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.matches.totals)
        except Exception as exc:
            logger.warning("Could not total the match records: %s", exc)
            return empty

    # --- matching / search --------------------------------------------------

    async def find_similar(self, image_bytes: bytes, mime_type: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None, exclude_ids: Optional[List[str]] = None) -> List[SearchResultItem]:
        """Return the closest indexed images to the supplied image.

        `exclude_ids` drops named rows -- in practice, the query image itself
        when the caller has just indexed it. Identical bytes stored under some
        *other* id are left in and score 1.0; a perfect hit is the answer, not
        noise.
        """
        _, hits = await self.search_with_embedding(
            image_bytes, mime_type, top_k, filter_metadata, exclude_ids
        )
        return hits

    async def search_with_embedding(self, image_bytes: bytes, mime_type: str, top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None, exclude_ids: Optional[List[str]] = None) -> Tuple[List[float], List[SearchResultItem]]:
        """`find_similar`, and the query's own embedding alongside the hits.

        The vector is already computed here, and a caller that needs to compare
        the query against something the index does not hold would otherwise have
        to pay `embedContent` a second time for the same bytes. The batch check
        needs exactly that: every image in a run has to be compared against the
        others in the same run, and none of them is indexed.
        """
        exclude = set(exclude_ids or [])
        # Over-fetch so the exclusions cannot empty out the result set.
        fetch_k = top_k + len(exclude)
        query_embedding = await self.gemini.embed_image(
            image_bytes=image_bytes, mime_type=mime_type, task_type="RETRIEVAL_QUERY"
        )
        hits = await self._search(query_embedding, fetch_k, filter_metadata)
        kept = [hit for hit in hits if hit.image_id not in exclude]
        return query_embedding, kept[:top_k]

    async def search_by_image(self, image_bytes: bytes, mime_type: str = "image/jpeg", top_k: int = 5, filter_metadata: Optional[Dict[str, Any]] = None) -> List[SearchResultItem]:
        return await self.find_similar(image_bytes, mime_type, top_k, filter_metadata)

    # An image is the only thing this service embeds, so an image is the only
    # thing it can be searched by. `search_by_text` (words against the image
    # vectors, across modalities) and `search_scenes` (words against a vector of
    # each description) both went with `embed_text`. To find images by what is in
    # them, filter `image_scenes` -- the questionnaire is columns in SQL, which
    # answers "brick, no people" exactly rather than approximately.

    async def _search(self, query_embedding: List[float], top_k: int, filter_metadata: Optional[Dict[str, Any]]) -> List[SearchResultItem]:
        results = await run_in_threadpool(
            self.store.search,
            query_embedding=query_embedding,
            top_k=top_k,
            filter_metadata=filter_metadata,
        )
        items = [
            SearchResultItem(image_id=doc_id, score=score, metadata=metadata)
            for doc_id, score, metadata in results
        ]
        return await self.attach_scenes(items)

    async def attach_scenes(self, items: List[SearchResultItem]) -> List[SearchResultItem]:
        """Join each hit back to its scene answers, by image_id.

        Two sources, merged rather than chosen between, because they are written
        from the same ingest and each covers for the other:

          * the **vector's own metadata**, already in hand -- no lookup at all,
            and the only source that survives the CSV being deleted or the index
            being read by a different deployment;
          * the **CSV row**, which is authoritative where it is richer (an
            untruncated summary) and is what a person opens and exports.

        Whichever has a value for a field wins; the CSV first where both do.
        """
        if not items:
            return items
        found: Dict[str, Dict[str, Any]] = {}
        if self.settings.scene_log_enabled:
            try:
                found = await run_in_threadpool(
                    self.records.get_many, [item.image_id for item in items]
                )
            except Exception as exc:
                logger.warning("Could not read scene records for the search hits: %s", exc)
        for item in items:
            item.scene = self._merge_scenes(
                scene_report_from_record(found.get(item.image_id)),
                self._scene_from_metadata(item.metadata),
            )
        return items

    @staticmethod
    def _merge_scenes(preferred: Optional[SceneReport], fallback: Optional[SceneReport]) -> Optional[SceneReport]:
        """Fill the gaps in one report from the other. Neither is discarded.

        Only absent values are filled -- a blank field on the preferred report,
        never a differing one -- so this cannot invent an answer, only recover
        one that a shorter record left out.
        """
        if preferred is None:
            return fallback
        if fallback is None:
            return preferred
        for name in SceneReport.model_fields:
            value = getattr(preferred, name)
            other = getattr(fallback, name, None)
            if name == "recorded":
                # A fact about where the record was written, not about the image:
                # it means "there is a row in `image_scenes`", and only that row
                # can attest it.
                continue
            if value in (None, "", [], {}) and other not in (None, "", [], {}):
                setattr(preferred, name, other)
        return preferred

    @staticmethod
    def _scene_from_metadata(metadata: Optional[Dict[str, Any]]) -> Optional[SceneReport]:
        """The scene answers as the vector itself records them.

        Complete from the release that started writing `scene_text` onto the
        image vector; older vectors yield whatever they carried.
        """
        fields = scene_match.record_from_metadata(metadata)
        if fields is None:
            return None
        report = scene_report_from_record({**fields, "vision_model": (metadata or {}).get("scene_model")})
        if report is not None:
            # "Written to the CSV" is not something a vector can attest to.
            report.recorded = False
        return report

    # --- scene-aware matching ------------------------------------------------

    async def analyse(self, image_bytes: bytes, mime_type: str) -> Tuple[Optional[SceneReport], Usage]:
        """Run the vision probe on an image that is not being ingested.

        Used by /match to read the upload, so its answers can be compared with
        the answers already recorded for the candidates. Never raises: a match
        without scene evidence is still a match.

        Gated by the same local check as ingestion, and it matters more here:
        this call is made on every /match, and an upload with nothing on it
        would be paid for and then produce a field-by-field comparison against
        candidates that is noise. A skip returns no report, which is exactly
        what both callers already do the right thing with -- the image score
        ranks the hits on its own.
        """
        vision = self.vision
        if vision is None:
            return None, Usage(estimated=False)
        quality = await run_in_threadpool(inspect_image, image_bytes, self.settings)
        if not quality.usable:
            logger.info("Vision probe skipped for the /match upload: %s", quality.reason)
            return None, Usage(estimated=False)
        scene, _error, burned = await self._probe(vision, image_bytes, mime_type)
        if scene is None:
            # Nothing to compare against, but a probe that ran to the output cap
            # and was discarded is still on the bill.
            return None, costing.from_usage_metadata(burned)
        return scene_report_from_analysis(scene), costing.from_scene(scene)

    async def compare_to_scene(self, query: SceneReport, items: List[SearchResultItem]) -> List[Tuple[SearchResultItem, scene_match.SceneComparison]]:
        """Score each candidate against the query image's own scene answers.

        The candidates are whatever the image search returned -- the scene
        evidence re-ranks that list, it does not widen it. Widening would
        change what /match means, and the fraud thresholds are calibrated on
        image-to-image scores.

        Free, and it did not used to be: this also embedded the query's
        description and queried the scene namespace with it, which is why it
        returned a `Usage` alongside the ranking. The comparison is now the
        structured fields alone -- read off records already in hand -- so there
        is no second call to bill and nothing to report.
        """
        items = await self.attach_scenes(items)
        query_fields = query.model_dump()
        weight = self.settings.match_scene_weight

        compared = []
        for item in items:
            candidate = item.scene.model_dump() if item.scene is not None else None
            comparison = scene_match.compare_fields(query_fields, candidate)
            comparison.image_score = item.score
            comparison.combined_score = scene_match.combined_score(
                item.score, comparison, weight
            )
            compared.append((item, comparison))

        compared.sort(key=lambda row: row[1].combined_score, reverse=True)
        return compared

    # --- query-image persistence -------------------------------------------

    async def persist_query_image(self, image_bytes: bytes, mime_type: str, index_vector: bool, metadata: Optional[Dict[str, Any]] = None) -> StoredImage:
        """Add the image submitted to /match to the corpus, if asked to.

        The only kind of persistence left. The bytes are never kept -- see
        `ingest_image` -- so a query that is not indexed leaves nothing behind
        but its content id, which is what it *would* have been filed under.
        """
        image_id = content_id(image_bytes)
        if not index_vector:
            return StoredImage(image_id=image_id, indexed=False)

        result = await self.ingest_image(
            image_bytes=image_bytes, mime_type=mime_type, image_id=image_id, metadata=metadata,
            # A search input is not a submission. `/match` is asking the corpus
            # what a photograph looks like -- often a selfie, often a bad one,
            # because that is what a fraud check is FOR -- and refusing to index
            # it would make the query fail on the grounds of being the thing
            # being investigated. Images enter the corpus through the gate at
            # `/main/ingest`; this door is for looking, not for filing.
            with_intake=False,
        )
        indexed = result.status == "success"
        return StoredImage(
            image_id=image_id,
            indexed=indexed,
            scene=result.scene if (result.scene and result.scene.status == "success") else None,
            usage=_usage_from_report(result.usage),
        )

    # --- management ---------------------------------------------------------

    async def get_metadata(self, image_id: str) -> Optional[Dict[str, Any]]:
        return await run_in_threadpool(self.store.get, image_id)

    async def scene_record(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The CSV row for one image, or None."""
        if not self.settings.scene_log_enabled:
            return None
        return await run_in_threadpool(self.records.get, image_id)

    async def scene_records(
        self,
        limit: Optional[int] = None,
        offset: int = 0,
        scene: Optional[str] = None,
        construction_state: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self.settings.scene_log_enabled:
            return []
        return await run_in_threadpool(
            self.records.all, limit, offset, scene, construction_state
        )

    async def scene_record_count(
        self, scene: Optional[str] = None, construction_state: Optional[str] = None
    ) -> int:
        if not self.settings.scene_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.records.count, scene, construction_state)
        except Exception as exc:
            logger.warning("Could not count the scene records: %s", exc)
            return 0

    async def scene_subject_mix(self) -> List[Dict[str, Any]]:
        """The `primary_subject` histogram, counted in the database."""
        if not self.settings.scene_log_enabled:
            return []
        try:
            return await run_in_threadpool(self.records.subject_mix)
        except Exception as exc:
            logger.warning("Could not read the subject mix: %s", exc)
            return []

    async def scene_usage_totals(self) -> Dict[str, int]:
        """The four billable token lines, summed in the database."""
        empty = {
            "vision_input_tokens": 0, "vision_output_tokens": 0,
            "vision_thought_tokens": 0, "image_embed_tokens": 0,
            "images": 0,
        }
        if not self.settings.scene_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.records.usage_totals)
        except Exception as exc:
            logger.warning("Could not total the scene usage: %s", exc)
            return empty

    async def scene_totals(self) -> Dict[str, Any]:
        """Tokens and dollars across everything ingested so far."""
        empty = {
            "images": 0, "total_tokens": 0, "total_cost_usd": 0.0,
            "avg_tokens_per_image": 0.0, "avg_cost_per_image_usd": 0.0,
        }
        if not self.settings.scene_log_enabled:
            return empty
        try:
            return await run_in_threadpool(self.records.totals)
        except Exception as exc:
            logger.warning("Could not total the scene records: %s", exc)
            return empty

    async def scene_csv(self) -> str:
        if not self.settings.scene_log_enabled:
            return ""
        return await run_in_threadpool(self.records.to_csv)

    async def delete(self, image_id: str) -> None:
        """Remove an image everywhere it is described.

        The match log is deliberately left alone: a check that ran, ran, and its
        row records what the corpus held *at the time*. Rewriting history to
        match the present is the opposite of what an audit log is for. A full
        `clear()` does wipe it, because that is a stated wipe.
        """
        await run_in_threadpool(self.store.delete, ids=[image_id])
        await self._delete_record(image_id)
        await self._delete_urls(image_id)

    async def _delete_urls(self, image_id: str) -> None:
        """Drop the URL rows that pointed at this image, so the log cannot lie."""
        if not self.settings.url_log_enabled:
            return
        try:
            await run_in_threadpool(self.urls.delete_by_image_id, image_id)
        except Exception as exc:
            logger.warning("Could not delete the URL records for image_id=%s: %s", image_id, exc)

    async def _delete_record(self, image_id: str) -> None:
        """Drop the readable row alongside the vector, so the two cannot drift."""
        if not self.settings.scene_log_enabled:
            return
        try:
            await run_in_threadpool(self.records.delete, image_id)
        except Exception as exc:
            logger.warning("Could not delete the scene record for image_id=%s: %s", image_id, exc)

    async def clear(self) -> Dict[str, int]:
        """Empty the index and all three logs.

        One namespace to empty, not two: the scene vectors are gone. There is no
        file store to clear alongside them either -- the bytes were never this
        service's copy, and the S3 links this wipes are the record of where they
        are.
        """
        counted = await self.count()
        await run_in_threadpool(self.store.clear)
        records_counted = await self._clear_records()
        urls_counted = await self._clear_urls()
        matches_counted = await self._clear_matches()
        logger.warning(
            "Cleared the database: %d embeddings, %d scene records, "
            "%d URL records, %d match records",
            counted, records_counted, urls_counted, matches_counted,
        )
        return {
            "deleted_embeddings": counted,
            "deleted_scene_records": records_counted,
            "deleted_url_records": urls_counted,
            "deleted_match_records": matches_counted,
        }

    async def _clear_matches(self) -> int:
        if not self.settings.match_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.matches.clear)
        except Exception as exc:
            logger.warning("Could not clear the match records: %s", exc)
            return 0

    async def _clear_records(self) -> int:
        if not self.settings.scene_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.records.clear)
        except Exception as exc:
            logger.warning("Could not clear the scene records: %s", exc)
            return 0

    async def _clear_urls(self) -> int:
        if not self.settings.url_log_enabled:
            return 0
        try:
            return await run_in_threadpool(self.urls.clear)
        except Exception as exc:
            logger.warning("Could not clear the URL records: %s", exc)
            return 0

    async def exists(self, image_id: str) -> bool:
        return await run_in_threadpool(self.store.exists, image_id)

    async def count(self) -> int:
        return await run_in_threadpool(self.store.count)

    async def corpus_size(self) -> Optional[int]:
        """`count`, but None instead of raising when the index will not say.

        Used to decide whether a recorded answer is still current. None is the
        honest "could not confirm", and every caller treats it as a reason to do
        the work rather than to serve something unverified -- so an index that is
        rate-limited or unreachable costs freshness, never correctness.
        """
        try:
            return await run_in_threadpool(self.store.count)
        except Exception as exc:
            logger.warning("Could not read the corpus size: %s", exc)
            return None


def get_embedding_service() -> EmbeddingService:
    return EmbeddingService()
