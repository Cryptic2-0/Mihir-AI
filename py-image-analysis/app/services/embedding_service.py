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
from app.core.intake_record import get_intake_record_store
from app.core.intake_record import to_row as to_intake_row
from app.core.match_record import get_match_record_store
# The four states this file writes for an upload, and the only four it should,
# plus `corpus` for a photograph read as history (see `ingest_image`). Imported
# rather than spelled again: `app/core/pipeline_record.py` defines the vocabulary
# once because a state name typed twice is a funnel that silently loses a column.
# The five this service does NOT write -- `queued_fraud`, `in_review`, `cleared`,
# `closed` and `staged` -- belong to gates 3, 4 and 5, and nothing here has any
# business claiming a photograph reached somewhere it has not looked.
from app.core.pipeline_record import (
    STATE_CORPUS,
    STATE_DESCRIBED,
    STATE_HELD,
    STATE_REJECTED_LOCAL,
    STATE_RELEASED,
    get_pipeline_store,
)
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
    TamperSummary,
    UsageReport,
)

logger = logging.getLogger(__name__)


class _Sentinel:
    """A distinct not-an-answer, so a failed read stops looking like an empty one.

    Two of them, and the distinction each preserves is load-bearing:

        UNREADABLE     a lookup FAILED. Different from None, which means the
                       lookup succeeded and there was nothing there.
        UNDETERMINED   the laundering guard could not establish whether a
                       photograph with a vector is sitting on a refusal. Neither
                       "it is" nor "it is not", and `ingest_image` answers it by
                       re-asking the door rather than by guessing either way.

    Plain objects rather than an Enum because they are compared with `is` and
    never serialised, and a repr that says what they mean is the whole of what
    they need.
    """

    __slots__ = ("_name",)

    def __init__(self, name: str) -> None:
        self._name = name

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return self._name

    def __bool__(self) -> bool:
        # Falsy on purpose: every `if row is not None` in this file predates
        # these and must keep meaning what it meant, but a bare truthiness test
        # on a non-answer should read as "no answer".
        return False


UNREADABLE = _Sentinel("UNREADABLE")
UNDETERMINED = _Sentinel("UNDETERMINED")

# "Nobody has looked this up yet", as distinct from "looked, and there is none".
# `_intake` takes a pre-resolved release from `ingest_image` under the reorder,
# and None is a real answer there -- it means no challenge exists -- so None
# cannot also be the default that means the caller did not ask. One object, no
# state, compared with `is`.
_UNRESOLVED = object()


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
        tamper_input_tokens=report.tamper_input_tokens,
        tamper_output_tokens=report.tamper_output_tokens,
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

    The vector store and both record stores are synchronous, so every call into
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

    async def ingest_image(self, image_bytes: bytes, mime_type: str, image_id: Optional[str] = None, metadata: Optional[Dict[str, Any]] = None, with_scene: Optional[bool] = None, with_intake: Optional[bool] = None, history: bool = False) -> EmbedResult:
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

        `history` is a photograph read as history rather than admitted as an
        upload -- a candidate being read, a neighbour the circle buys. It is never
        put through the door, and it never enters the upload funnel: one new to
        the pipeline is filed as `corpus`, one already there keeps its state.
        Without it the circle sent 42 neighbours through the door on stage
        (2026-10-26) and the reads left 52 corpus photographs `described`.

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

        **The intake gate runs first -- or, under INGEST_PROBE_BEFORE_GATE,
        very nearly last.** `with_intake` overrides INTAKE_GATE_INGEST for this
        one image, the same way `with_scene` overrides the probe. Either way a
        refused photograph comes back with `status="refused"`, so this method has
        three outcomes rather than two and a caller counting successes against
        errors will otherwise file a refusal as neither.

        The two orders differ in what a refusal has already cost by the time it
        is refused, and in almost nothing else a caller can see:

            probe_before_gate false  the door, then the money. A refusal has no
                                     vector, no questionnaire and no scene row,
                                     and cost the $0.000776 the check itself
                                     bought. This is the order the gate shipped
                                     in, and it is the fallback if the reorder
                                     turns out to be wrong -- so it is kept
                                     exactly, not approximated. Every line below
                                     that the reorder touches is branched on
                                     `probe_first` rather than rewritten.
            probe_before_gate true   gate 0 (the free local look) alone, then the
                                     embed and the fifty-eight-field probe, then
                                     the door. A refusal costs the full
                                     $0.002828 and KEEPS its vector, its scene
                                     row and its questionnaire. That is the whole
                                     purchase: only accepted photographs were
                                     ever probed under the old order, so the 495
                                     refusals in this corpus have no answers
                                     behind them at all and the intake rules have
                                     never been re-fittable. On a corpus refusing
                                     56.6% of 875 checks the two orders cost
                                     about the same in total -- see
                                     INGEST_PROBE_BEFORE_GATE in app/config.py --
                                     so the money is not the argument. The
                                     evidence is.

        **Under the new order a refusal is remembered in `image_pipeline`, and
        that is not bookkeeping. It is the only thing standing between this
        service and a laundered accept.** See `_standing_refusal`, which runs
        before `_already_held` is believed and carries the longest comment in
        this file for a reason that took a while to see.
        """
        # **Nothing here ever answers `queued`, and that is a boundary and not an
        # omission.** POST /main/ingest defers the embed and the questionnaire onto
        # `image_ingest_queue` and answers as soon as the front door has decided --
        # but that deferral is the ROUTE's decision, taken after this method has
        # returned, and it must never move in here. The watcher's circle and the
        # area fill-in call `ingest_image` and then COMPARE, immediately, in the
        # same breath: a queued photograph has no vector, so the comparison they
        # make next would find nothing and the circle would read as clean. The
        # batch db_check is worse -- it adds each ingested id to the `own` exclude
        # list every later link in the run searches against, so a deferral there
        # silently switches off intra-batch duplicate detection for the rest of the
        # run. This method's contract is three outcomes -- success, error, refused
        # -- and the fourth belongs to the response of whichever route chose to
        # defer. Please do not "fix" this by teaching the service to queue.
        #
        # The reorder does NOT move that boundary either. What it changes is which
        # gate the queue defers past -- the route used to enqueue behind the door
        # and now enqueues behind the questionnaire -- and `image_ingest_queue` is
        # untouched in every other way: one sequential worker, `claim_next` in
        # `queued_at` order, started and stopped with the auto watcher.
        resolved_id = image_id or content_id(image_bytes)
        # The hash of the bytes, and deliberately NOT `resolved_id` -- which a
        # caller is allowed to override with an id of its own. `image_intake`,
        # `image_intake_challenges` and `image_pipeline` are every one of them
        # keyed on `content_id(image_bytes)`, so the hash is the only key under
        # which the door, the challenge and the cursor actually meet. Computed
        # once here rather than four times further down the call chain; it is a
        # SHA over bytes already in memory, so this costs nothing worth naming.
        gate_id = content_id(image_bytes)
        # Kept outside the try so the failure path can report it. Google bills
        # for a call that answered, whatever happened to the ingest afterwards,
        # and an error result that says nothing about what it spent is how a
        # run of nothing but failures reports itself as free.
        usage = Usage(estimated=False)
        if history:
            # History is never admitted, so the door has nothing to rule on.
            with_intake = False
        # Which of the two orders this ingest runs in, read ONCE, at the top.
        # Not re-read at each branch: a setting reloaded mid-request would
        # otherwise be able to embed under one order and gate under the other,
        # which is the single arrangement that pays for the probe and then throws
        # the answers away.
        probe_first = bool(getattr(self.settings, "ingest_probe_before_gate", False))
        link = str((metadata or {}).get("source_url") or "").strip()
        # Resolved at most once per ingest and then shared by the cursor and the
        # intake row. `_visit_identity` can cost one unindexed scan of 3.3M rows
        # for a link this process has not seen before -- `selfieimage_s3` carries
        # no index and that scan measures about four seconds -- so resolving it
        # separately for the pipeline mark and again inside `_record_intake`
        # would pay for it twice on every refusal.
        identity: Optional[Dict[str, Any]] = None
        try:
            validate_image_id(resolved_id)
            want_scene = with_scene is not False and bool(self.settings.scene_analysis_enabled)
            held, stored_scene = await self._already_held(resolved_id, want_scene)

            # A vector may precede an errored or disabled gate. Only an accepted
            # intake verdict (or a release below) permits the reuse shortcut.
            must_rule = self.settings.intake_enabled and self._gate_applies(with_intake) and held is not None and (
                held.get("intake_verdict") != "accept"
            )

            # ---- the laundering guard ----------------------------------------
            #
            # **Read this before touching anything below it.** Under the old
            # order the two lines after this block were sound on their own: a
            # photograph holding a vector had been embedded, only accepted
            # photographs were ever embedded, therefore a vector meant "past the
            # door" and answering out of `_reused` was both correct and free.
            #
            # The reorder destroys that inference and nothing else in this file
            # notices. A photograph REFUSED at gate 2 now has a vector, because
            # keeping its questionnaire was the entire point -- so re-POSTing a
            # refused link a second time finds the vector, falls into `_reused`,
            # and comes back `status="success"`. The refusal is laundered into an
            # accept, silently, on the second try; and the challenge mechanism,
            # which is the one place in this service where a person is supposed
            # to overrule the machine, becomes a formality anybody can skip by
            # submitting twice. This is not a race and not an edge case. It is
            # what the ordinary retry button does.
            #
            # So presence in the vector store is NO LONGER the gate bypass. The
            # pipeline state is. `_standing_refusal` reads `image_pipeline` --
            # and, where that table has nothing to say about a photograph that
            # nevertheless has a vector, the stored verdict in `image_intake` --
            # and hands back the refusal that already exists, having spent
            # nothing to do it. It runs BEFORE `_already_held`'s answer is acted
            # on, which is the whole of why it lives here and not inside
            # `_intake`, where every other gate decision in this file lives.
            #
            # A release is looked for first and separately, because a released
            # photograph is past the door on the only authority that outranks the
            # gate and must never be handed back its own overruled refusal.
            release: Optional[Dict[str, Any]] = None
            if probe_first and self._gate_applies(with_intake):
                release = await run_in_threadpool(self._release, gate_id)
                if release is not None:
                    must_rule = False
                    # The cursor is moved here rather than only at gate 2,
                    # because a released photograph whose vector is already held
                    # returns out of `_reused` two lines below and never reaches
                    # gate 2 at all. Without this it would sit at `held` for ever
                    # while being, in fact, through -- and `held` is the state the
                    # guard immediately above refuses on.
                    if self._cursor_on():
                        if identity is None:
                            identity = await run_in_threadpool(self._visit_identity, metadata, link)
                        await self._mark(
                            gate_id, STATE_RELEASED, released=1, source_url=link,
                            intake_id=str(release.get("intake_id") or ""), **identity,
                        )
                else:
                    standing = await self._standing_refusal(
                        gate_id, embedded=held is not None, link=link
                    )
                    if standing is UNDETERMINED:
                        # The guard could not find out whether this photograph is
                        # held, and it has a vector -- so the vector must not be
                        # allowed to answer. Put the bytes back through the door
                        # and let it rule. Gate 0 first, because it is free.
                        #
                        # `must_rule` suppresses the `_reused` shortcut two lines
                        # below; nothing else changes, so the embed and the probe
                        # are still skipped for a photograph the corpus holds and
                        # the extra spend is one intake check and no more.
                        must_rule = True
                    elif standing is not None:
                        return self._refused(resolved_id, standing, usage)

            if held is not None and (
                stored_scene is not None or not want_scene
            ):
                result = self._reused(resolved_id, held, stored_scene, want_scene)
                if not must_rule:
                    return result
                # Gate 1 is already paid for. Retry only the missing admission,
                # retaining the original scene, vector and their recorded cost.
                intake, intake_key = await self._intake(
                    image_bytes, mime_type, with_intake, new=True, metadata=metadata,
                    release=release if probe_first else _UNRESOLVED, identity=identity,
                )
                if intake is not None:
                    usage = usage + intake.usage
                tamper = None
                if intake is None or (intake.status != "error" and not intake.reupload_required):
                    tamper, spent = await self._tamper(
                        image_bytes, mime_type, gate_id, link, new=False,
                    )
                    usage = usage + spent
                await self._refresh_cached_intake(resolved_id, held, stored_scene, usage, intake)
                if intake is not None and intake.status == "error":
                    return self._intake_error(resolved_id, intake, usage)
                if intake is not None and intake.reupload_required:
                    if probe_first:
                        await self._mark(gate_id, STATE_HELD, intake_id=intake_key or "")
                    return self._refused(resolved_id, intake, usage)
                if probe_first and self._cursor_on():
                    if identity is None:
                        identity = await run_in_threadpool(self._visit_identity, metadata, link)
                    await self._mark(
                        gate_id, STATE_DESCRIBED, source_url=link,
                        intake_id=intake_key or "", **identity,
                    )
                result.usage = usage_report(usage, self.settings)
                result.tamper = self._tamper_summary(tamper)
                return result

            # ---- gate 0: the free local look, and an auto reject --------------
            #
            # Only under the new order. Under the old one this same check still
            # runs -- as layer 0 INSIDE `check_intake`, a few lines further down,
            # which is where it has always been.
            #
            # `check_intake` is deliberately not what is called here: it runs
            # layer 0 and layer 1 together and layer 1 costs $0.000776. Gate 0 is
            # the free half on its own, about four milliseconds of local
            # arithmetic on a 512-pixel grey copy, and a photograph it refuses is
            # an AUTO REJECT that never reaches an embedding -- so the reorder
            # does not make junk frames more expensive than they already were.
            #
            # The wording comes from `intake_gate.LOCAL_RULE` and `LOCAL_MESSAGE`
            # rather than being written again, and the whole refusal is assembled
            # into the same `IntakeResult` `check_intake` would have returned for
            # the same picture. Two things follow and both are the point: the row
            # `_record_intake` writes is indistinguishable from the one the old
            # order wrote, so the refusal rate and the cost report read off
            # `image_intake` stay comparable across the switch; and the person
            # retaking the photograph still cannot tell which layer refused them,
            # which is why those two messages were made identical to begin with.
            gate_zero: Optional[QualityCheck] = None
            if probe_first and release is None and self._gate_applies(with_intake):
                gate_zero = await run_in_threadpool(self._local_gate, image_bytes)
                if gate_zero is not None and gate_zero.status == "reject":
                    refusal = self._local_refusal(gate_zero)
                    if identity is None:
                        identity = await run_in_threadpool(self._visit_identity, metadata, link)
                    intake_key = await run_in_threadpool(
                        self._record_intake,
                        refusal, image_bytes, mime_type, metadata, identity=identity
                    )
                    await self._mark(
                        gate_id, STATE_REJECTED_LOCAL, source_url=link,
                        intake_id=intake_key or "", **identity,
                    )
                    # A genuine zero and not a rounding of one: nothing was sent.
                    # `usage` is still the empty `Usage` built at the top.
                    return self._refused(resolved_id, refusal, usage)

            intake = None
            intake_key = ""
            if not probe_first:
                # A stored vector alone is not evidence that the door succeeded.
                # check_intake_once reuses a successful stored verdict for free.
                intake, intake_key = await self._intake(
                    image_bytes, mime_type, with_intake, new=True, metadata=metadata
                )
                if intake is not None:
                    # A reused verdict adds a genuine zero: `stored_result` hands back
                    # `Usage(estimated=False)` because nothing was sent, and `Usage.__add__`
                    # ORs `estimated`, so adding it neither inflates the bill nor
                    # downgrades a measured total to an estimated one. The line is
                    # therefore right unchanged for both kinds of answer, which is why
                    # it is still one line.
                    usage = usage + intake.usage
                    if intake.status == "error":
                        return self._intake_error(resolved_id, intake, usage)
                    if intake.reupload_required:
                        return self._refused(resolved_id, intake, usage)

            # ---- upright: which way round the models should see it ------------
            #
            # A new photograph only. One the corpus already holds a vector for was
            # embedded as it was filed, and reading its missing questionnaire off a
            # turned copy would leave the two halves of one record looking at two
            # different pictures. See app/core/upright.py.
            model_bytes, model_mime, upright_turn = image_bytes, mime_type, None
            if held is None and bool(getattr(self.settings, "upright_enabled", False)):
                model_bytes, model_mime, upright_turn, spent = await self._upright(
                    image_bytes, mime_type, resolved_id
                )
                usage = usage + spent

            # ---- gate 1: the embed and the questionnaire ----------------------
            embedding, scene, scene_error, burned, embed_error, quality = await self._embed_and_probe(
                model_bytes,
                model_mime,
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

            # ---- the tamper check, under the OLD order --------------------------
            #
            # Under the old order the door ruled before anything was embedded and
            # a refusal returned above, so a photograph reaching this line is one
            # it let through. Asked ahead of the writes below so they carry what
            # it cost. Under the new order the door has not been asked yet, and
            # the same call is made after gate 2 instead.
            tamper: Optional[Dict[str, Any]] = None
            if not probe_first:
                tamper, spent = await self._tamper(
                    image_bytes, mime_type, gate_id, link, new=held is None
                )
                usage = usage + spent

            meta = sanitize_metadata(dict(metadata or {}))
            # Admission evidence is written only by this service's gate. A
            # caller's metadata must not turn a failed intake into a reusable
            # acceptance on the next request.
            meta.pop("intake_verdict", None)
            meta["mime_type"] = mime_type
            meta["content_sha256"] = content_id(image_bytes, prefix="sha")[4:]
            meta["size_bytes"] = len(image_bytes)
            if embedding is not None:
                meta["dimensions"] = len(embedding)
            elif isinstance(held, dict) and held.get("dimensions"):
                meta["dimensions"] = held["dimensions"]
            meta["ingested_at"] = sql_timestamp()
            if upright_turn is not None:
                # Degrees clockwise the filed photograph was turned before the
                # models saw it. 0 is "checked, already upright"; absent is "never
                # checked", which the screen treats differently.
                meta["upright_turn"] = upright_turn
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
                # Under the OLD order only an ACCEPTED photograph reaches this
                # line -- a refusal returned above and never got a vector. Under
                # the new one `intake` is still None here, because gate 2 has not
                # been asked yet, and the same update is made by `_settle` a few
                # lines further down. `to_metadata` is empty for anything but an
                # accept, so neither path can write a refusal onto an image.
                meta.update(sanitize_metadata(intake.to_metadata()))

            if embedding is not None:
                await run_in_threadpool(
                    self.store.upsert, ids=[resolved_id], embeddings=[embedding], metadatas=[meta]
                )
            await self._record_scene(resolved_id, scene, report, usage, meta)
            # Off the bytes as filed, not `model_bytes`: see near_copy.fingerprint.
            await self._record_print(resolved_id, image_bytes, str(meta.get("source_url") or ""))

            if not probe_first:
                return EmbedResult(
                    image_id=resolved_id,
                    status="success",
                    embedded=held is None,
                    dimensions=meta.get("dimensions"),
                    scene=report,
                    tamper=self._tamper_summary(tamper),
                    usage=usage_report(usage, self.settings),
                )

            # Gate 1 is complete and, under this order, IRREVERSIBLE: the vector
            # and the scene row are written before anybody has ruled on the
            # photograph, and they stay written whatever gate 2 says next. That
            # is the reorder, in two statements.
            #
            # `released` rather than `described` for a challenged photograph,
            # because the two say different things to gate 4. `described` is
            # waiting on the door; `released` is through it on a person's word
            # and bound for head office whatever the fraud check concludes.
            settled_state = STATE_RELEASED if release is not None else STATE_DESCRIBED
            if history:
                await self._file_with_corpus(gate_id, link)
            elif self._cursor_on():
                if identity is None:
                    identity = await run_in_threadpool(self._visit_identity, metadata, link)
                await self._mark(gate_id, settled_state, source_url=link, **identity)

            # ---- gate 2: the door, with the money already spent ---------------
            #
            # `new=True`, and not `new=held is None`, and that difference is the
            # laundering bug wearing its other hat. `_intake` skips the check
            # entirely for a photograph the corpus already holds -- on exactly
            # the inference the guard at the top of this method had to throw
            # away, because a refused photograph now holds a vector. Anything
            # reaching this line has already been shown by `_standing_refusal`
            # not to be sitting at the door, so asking is the correct thing to
            # do; and asking is very nearly free, because `check_intake_once`
            # answers a photograph it has checked before out of `image_intake`
            # for nothing.
            intake, intake_key = await self._intake(
                image_bytes, mime_type, with_intake, new=True, metadata=metadata,
                release=release, identity=identity,
            )
            if intake is not None:
                usage = usage + intake.usage
                if intake.status == "error":
                    # Keep paid gate-1 work and its bill, but do not run tamper
                    # or report an admission without a successful gate.
                    await self._settle(resolved_id, embedding, meta, scene, report, usage, intake)
                    return self._intake_error(resolved_id, intake, usage)

            # ---- the tamper check: only a photograph the door let through ------
            #
            # After gate 2 and not beside gate 1, because the door sends back more
            # than half of what it is shown and a refused photograph is going
            # nowhere a tamper finding could matter -- asking first would pay for
            # the question on every one of them. Before `_settle`, so the one
            # rewrite of the two stored records carries this cost as well.
            if intake is None or not intake.reupload_required:
                tamper, spent = await self._tamper(
                    image_bytes, mime_type, gate_id, link, new=held is None
                )
                usage = usage + spent

            if intake is not None or tamper is not None:
                await self._settle(resolved_id, embedding, meta, scene, report, usage, intake)
            if intake is not None:
                if intake.reupload_required:
                    # HELD. The vector and the scene row are left exactly where
                    # gate 1 put them: deleting them would mean spending the
                    # $0.002828 all over again the moment somebody challenges,
                    # which is precisely the double payment this reorder exists
                    # to stop making.
                    await self._mark(gate_id, STATE_HELD, intake_id=intake_key or "")
                    return self._refused(resolved_id, intake, usage)
                if intake_key:
                    await self._mark(gate_id, settled_state, intake_id=intake_key)

            return EmbedResult(
                image_id=resolved_id,
                status="success",
                embedded=held is None,
                dimensions=meta.get("dimensions"),
                scene=report,
                tamper=self._tamper_summary(tamper),
                usage=usage_report(usage, self.settings),
            )
        except Exception as exc:
            logger.exception("Failed to ingest image_id=%s", resolved_id)
            return EmbedResult(
                image_id=resolved_id,
                status="error",
                message=str(exc),
                # A 429 that outlasted the client's own retries. The error carries no
                # Retry-After, so a caller that waits picks its own default.
                rate_limited=getattr(exc, "status_code", None) == 429,
                # Whatever had been billed by the time this fell over. Zero when
                # it failed before any call went out, which is the honest answer
                # in that case rather than a missing one.
                usage=usage_report(usage, self.settings),
            )

    # --- the gate in front of the corpus --------------------------------------

    async def _intake(self, image_bytes: bytes, mime_type: str,
                      with_intake: Optional[bool], new: bool,
                      metadata: Optional[Dict[str, Any]] = None,
                      release: Any = _UNRESOLVED,
                      identity: Optional[Dict[str, Any]] = None):
        """Run the intake check, or None when it does not apply to this image.

        Returns `(result, intake_id)`. The second half is the key of the
        `image_intake` row this call wrote, or `''` when it wrote none -- a
        reused verdict, the log switched off, or a write that failed and was
        swallowed. It exists because `image_pipeline.intake_id` is what joins a
        held photograph back to the refusal it is held on, and this method is
        the only place in the service that has ever known that key: it used to
        be computed inside `_record_intake` and dropped on the floor. A caller
        under the old order ignores it and nothing changes for it.

        None for four separate reasons, and they are worth keeping apart: the
        gate is off, the caller switched it off for this image, the image is
        already in the corpus and is therefore past the door already, or the
        image was refused and a person at the site released it anyway.

        **The fourth is the only one a person decides.** A refused photograph is
        not queued for embedding -- it waits, and what it waits for is a field
        executive saying the machine was wrong. `image_intake_challenges.released`
        is that objection acted on, and once it exists this photograph is as
        firmly past the door as one already holding a vector. Re-checking it
        would spend $0.000776 to be handed back the refusal the person has just
        overruled, and then return `status="refused"` for the very image the
        argument was won about -- so the release is looked for BEFORE anything is
        bought, and a live one returns None exactly the way the other three do.
        It is logged at info, with the challenger and the `intake_id` on the
        line: money is about to be spent because a named person said so, and
        this log is the only place that is recorded. Neither the verdict nor the
        row is touched here; the refusal stays as the gate wrote it, because it
        is the evidence a re-fit of the rules reads.

        The lookup is never allowed to break an ingest. A release table that
        cannot be read -- the migration adding the two columns has not run, the
        login is not a member of the owning role, the database is away -- falls
        through to the ordinary check, logged at debug and no higher because the
        read failing is not news about the photograph. Unreadable must not turn
        into a refused photograph, and it equally must not turn into a free pass:
        the check is paid for and the gate decides, which is precisely what would
        have happened before this path existed.

        **The check itself is bought once per photograph, ever.**
        `intake_reuse.check_intake_once` stands where `check_intake` used to. The
        same bytes arriving under a second link resolve to the same `image_id` --
        in this corpus not an edge case but the thing the service exists to find
        -- and that second arrival is answered out of the `image_intake` row the
        first one wrote, for nothing. A reused verdict comes back with
        `stage="reused"` and a genuinely zero `Usage`, so the ingest's bill stays
        honest with nothing here subtracting anything, and the `reused` flag is
        threaded into `_record_intake` so that no second row is written for a
        call that never went out.

        A check that fails is not a refusal -- see `app/core/intake_gate.py`.
        The result comes back with `status="error"`, `reupload_required` false
        and whatever the failed call was billed, and the ingest carries on. An
        outage must not be recorded as a corpus of bad photography. A stored
        error row is not reused either: `check_intake_once` passes over it and
        pays again, because the alternative is freezing one transient 503 into a
        permanent non-verdict for that photograph, which is what an append-only
        table with nothing ever superseding a row would otherwise mean.

        **`release` and `identity` are answers the caller may already hold.**
        Both default to "go and look it up", which is what every call under the
        old order does and is why that path is unchanged. Under the new one
        `ingest_image` has had to read the release BEFORE this method is reached
        -- the laundering guard cannot decide whether a held photograph is
        genuinely held without it -- and re-reading `image_intake_challenges`
        here would be a second query for a fact already in hand, with the added
        hazard that the two reads could disagree if a challenge were filed
        between them and only one of the two halves of this method then acted on
        it. `_UNRESOLVED` is the sentinel rather than None because None is a real
        answer here and means "no release exists"; a plain default of None would
        make "nobody asked" and "asked, and there is none" the same argument.
        `identity` is passed for cost and not for correctness: see
        `_record_intake`.
        """
        if with_intake is False or not new:
            return None, ""
        if with_intake is None and not self.settings.intake_gate_ingest:
            return None, ""

        # Imported inside the method, the same way `intake_photo` below and
        # `visit_db` in `_visit_identity` are: these are the log-and-release
        # tables rather than the pipeline, this service is constructed at import
        # time by callers that have no database at all, and a module-level import
        # would make the record layer a hard dependency of embedding an image.
        from app.core import intake_reuse

        # `content_id(image_bytes)`, and NOT `ingest_image`'s `resolved_id`, which
        # a caller is allowed to override with an id of its own. The release is
        # joined through `image_intake.image_id`, and that column is written from
        # `content_id(image_bytes)` by `_record_intake` below -- so the hash of
        # the bytes is the only key under which the two tables actually meet.
        image_id = content_id(image_bytes)
        released = (
            await run_in_threadpool(self._release, image_id)
            if release is _UNRESOLVED else release
        )
        if released:
            logger.info(
                "Ingesting a refused image_id=%s on the challenge by %s "
                "(intake_id=%s, released_at=%s)",
                image_id,
                released.get("challenger") or "an unnamed challenger",
                released.get("intake_id") or "",
                released.get("released_at") or "",
            )
            return None, ""

        result, reused = await intake_reuse.check_intake_once(
            image_bytes, mime_type, self.settings, image_id=image_id
        )
        if result.status == "disabled":
            return None, ""
        key = await run_in_threadpool(
            self._record_intake, result, image_bytes, mime_type, metadata,
            reused=reused, identity=identity,
        )
        return result, key

    def _record_intake(self, result, image_bytes: bytes, mime_type: str = "",
                       metadata: Optional[Dict[str, Any]] = None,
                       reused: bool = False,
                       identity: Optional[Dict[str, Any]] = None) -> str:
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

        **A reused verdict writes nothing at all -- neither the row nor the
        photograph.** `reused` is true when `check_intake_once` answered out of
        the row an earlier arrival of the same bytes had already written, and
        this table counts CHECKS: it is append-only on purpose, one row per call
        that actually went out, and a second row repeating an answer for a call
        that never happened would inflate both the refusal rate and the cost
        report read off it -- which are the two numbers the gate is judged by.
        The photograph is skipped for that reason and for one more:
        `image_intake_photos` is keyed on the `intake_id` of the row that was NOT
        written, so a naive copy would either orphan itself under an id no check
        owns or, re-keyed onto the stored row, overwrite the first arrival's
        original with bytes that are -- by the definition of `image_id` --
        identical to it. Nothing is gained either way, and one of the two loses
        the only copy a refused upload has.

        **`identity` given is used as given.** It is the same dict this method
        would have resolved for itself, handed down by a caller that has already
        needed it for the pipeline cursor. That is a cost argument and not a
        correctness one: `_visit_identity` falls through to
        `VisitDatabase.details_for_urls`, and on a link the process has not seen
        before that is a full scan of 3.3M rows -- `selfieimage_s3` carries no
        index -- which measures about four seconds. The per-process cache makes
        the second call free anyway, so nothing is broken by passing None here;
        it is one fewer thing depending on a cache staying warm.

        **Returns the `intake_id` of the row it wrote, or `''`.** Blank covers
        every reason there is no row -- a reused verdict, the log switched off, a
        write that failed and was swallowed -- and they are deliberately not told
        apart, because the caller's question is only "is there a row to point
        `image_pipeline.intake_id` at". The key used to be computed here and
        discarded, which left a held photograph with no recorded way back to the
        refusal it was being held on.

        Never fatal, and never the caller's problem: an ingest that fell over
        because a log was unreachable would be a worse failure than a missing row.
        """
        if reused:
            return ""
        if not self.settings.intake_log_enabled:
            return ""
        link = str((metadata or {}).get("source_url") or "").strip()
        image_id = content_id(image_bytes)
        try:
            row = to_intake_row(result, image_id=image_id, source_url=link,
                                identity=identity if identity is not None
                                else self._visit_identity(metadata, link),
                                settings=self.settings)
            key = get_intake_record_store().put(row)
        except Exception as exc:  # noqa: BLE001 -- a log must not fail an ingest
            logger.warning("Could not record the intake check: %s", exc)
            return ""

        # And the photograph itself, on the same terms the endpoint keeps it: a
        # link can expire or be re-signed, and nothing else in this service ever
        # holds the bytes -- the S3 link is the copy. The reorder does not change
        # that. A refused photograph now keeps a vector and a questionnaire, but
        # neither of those is a picture: `image_intake_photos` is still the only
        # place a refusal's actual image survives a re-signed link, and it is
        # still what the Turned away screen renders.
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
        return key or ""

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

    def _intake_error(self, image_id: str, intake, usage: Usage) -> EmbedResult:
        """An unavailable gate is retryable work, never an accepted photograph."""
        return EmbedResult(
            image_id=image_id, status="error", embedded=False,
            message=intake.message or "The intake check could not be completed",
            rate_limited=getattr(intake, "rate_limited", False),
            usage=usage_report(usage, self.settings),
        )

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

    # --- gate 0, and the two facts the reorder has to read before it ----------

    def _gate_applies(self, with_intake: Optional[bool]) -> bool:
        """Whether there is a door in front of this photograph at all.

        The first two of the four reasons `_intake` answers None, lifted out
        because the reorder now has to know them EARLIER than `_intake` is
        called: gate 0 must not auto-reject a photograph nothing was going to
        gate, and the laundering guard must not hand back a standing refusal
        decided by a door that is currently switched off.

        The other two reasons stay inside `_intake`, and they are the ones that
        depend on the photograph rather than the deployment -- the release, and
        whether the corpus already holds it.

        **A switched-off gate really is off, historically as well as now.**
        `check_intake_once` makes the same argument about a stored verdict and it
        is worth repeating here: with the gate disabled, handing back a `reupload`
        decided while it was enabled would refuse a photograph that nothing is
        currently judging, which is the one behaviour a switch marked off must
        not have. So `INTAKE_GATE_INGEST=false` gives a corpus with no held
        photographs in it, not a corpus of photographs held by a gate nobody can
        see any more.
        """
        if with_intake is False:
            return False
        if with_intake is None and not self.settings.intake_gate_ingest:
            return False
        return True

    def _release(self, image_id: str) -> Optional[Dict[str, Any]]:
        """The challenge, if any, that has released this photograph past the door.

        One read of `image_intake_challenges`, wrapped so it can never fail an
        ingest. Lifted out of `_intake` unchanged -- including the deliberate
        `debug` rather than `warning`, because `released_for` already warns about
        anything it could not read and a second line here would be the belt to
        that braces: an import failure, or a store that raised on construction,
        neither of which is a finding about this photograph.

        Unreadable answers None, and None must be read as "no release is
        recorded" and never as "this photograph was never challenged". The two
        are the same at this call site by luck rather than by argument: the
        expensive end of the mistake is paying $0.000776 for a check somebody had
        already won an argument about, and the cheap end is a released photograph
        being refused again, which is visible and complainable-about. That is the
        right way round, but only just, and it is the reason the release lookup
        is never allowed to be the thing an ingest waits on.
        """
        try:
            from app.core import intake_reuse

            return intake_reuse.released_for(image_id, self.settings)
        except Exception as exc:  # noqa: BLE001 -- a release must not fail an ingest
            logger.debug("Could not read the intake release for %s: %s", image_id, exc)
            return None

    def _local_gate(self, image_bytes: bytes) -> Optional[QualityCheck]:
        """Gate 0: the free local look, on its own, in front of the embed.

        The twin of `intake_gate._local_check`, and the two must stay identical
        in every particular -- which is why this one is four lines and does
        nothing clever. Under INGEST_PROBE_BEFORE_GATE this runs here, before a
        single byte is sent anywhere; with the flag off, the same check runs a
        few hundred microseconds later as layer 0 inside `check_intake`. The same
        picture must get the same answer either way or the two orders stop being
        comparable, and the whole reason the reorder is a flag is that somebody
        will want to compare them.

        Two things are copied across deliberately and neither is obvious:

          * `INTAKE_LOCAL_GATE` is the switch, and NOT `QUALITY_GATE_ENABLED`.
            The two guard different spends -- the second stands in front of the
            $0.0025 questionnaire on the ingest path, this one in front of the
            door -- and neither should be able to switch the other off by
            accident.
          * `quality_gate_enabled` is forced ON for the call. Without that
            override `inspect_image` answers `status="off"` and gate 0 silently
            does nothing wherever QUALITY_GATE_ENABLED=false is set -- which is
            the case in this repo's own `.env`, so this is not a hypothetical.
            Every junk frame would then be embedded AND probed AND checked, which
            under the new order is $0.002828 for a photograph of a pocket.

        Returns None when the switch is off, which the caller reads as "no
        opinion" and not as a pass. `QualityCheck.usable` is not used here on
        purpose: it is False only for `reject`, but it is also False-adjacent in
        a reader's head, and the caller must act on `reject` alone. An
        `undecodable` abstention -- Pillow reads fewer formats than Gemini does --
        has to go through, because a HEIC thrown away here is a good photograph
        lost to save four milliseconds.
        """
        if not self.settings.intake_local_gate:
            return None
        return inspect_image(
            image_bytes, self.settings.model_copy(update={"quality_gate_enabled": True})
        )

    @staticmethod
    def _local_refusal(quality: QualityCheck):
        """Gate 0's finding, in the shape the rest of the pipeline already reads.

        Assembled to be indistinguishable from what `check_intake` returns for a
        layer-0 refusal, field for field, because everything downstream of it was
        written against that shape: `to_intake_row` writes the `image_intake`
        row, `_refused` builds the `IntakeSummary` the API answers with, and the
        Turned away screen renders both. A second spelling of the same refusal
        would show up as a new rule nobody added and a new stage nobody wrote.

        `LOCAL_RULE` and `LOCAL_MESSAGE` are imported rather than retyped for the
        same reason they were made identical to the model's `unreadable` wording
        in the first place: the person retaking the photograph is not supposed to
        be able to tell which layer refused them, because it makes no difference
        to what they have to do differently. Retyping the sentence here is how
        that stops being true one careless edit later.
        """
        from app.core.intake_gate import LOCAL_MESSAGE, LOCAL_RULE, STAGE_LOCAL, IntakeResult
        from app.core.intake_model import REUPLOAD

        return IntakeResult(
            status="ok",
            verdict=REUPLOAD,
            reasons=[{"rule": LOCAL_RULE, "message": LOCAL_MESSAGE}],
            stage=STAGE_LOCAL,
            quality=quality.to_metadata(),
            message=quality.reason,
        )

    async def _standing_refusal(self, image_id: str, embedded: bool, link: str = ""):
        """The refusal this photograph is already sitting on, or None. Costs nothing.

        **This method is the fix for the one bug the reorder introduces, and it
        is worth the length.** With the probe moved in front of the door, a
        refused photograph has a vector. `_already_held` finds that vector and
        `ingest_image` used to treat the find as proof that the photograph was
        past the door -- an inference that was sound for exactly as long as
        nothing but an accepted image was ever embedded, and that the reorder
        quietly falsifies. Left alone, the second POST of a refused link returns
        `status="success"`, the refusal is laundered into an accept, and the
        challenge mechanism -- the one place a person is meant to overrule the
        machine -- is bypassed by anybody who presses retry.

        So the vector is no longer what says "past the door". The pipeline state
        is, and this is where it is read.

            state `held`      the photograph was refused and nobody has
                              challenged it. The stored verdict comes back and
                              nothing is bought. This is the whole point.
            any other state   through, or on its way through, or never refused.
                              `released`, `in_review`, `cleared`, `staged` and
                              `closed` all mean the door is behind it, and
                              `rejected_local` and `described` mean it never
                              reached one. None of them is this method's business.
            no row at all     see below.

        **`closed` is deliberately not refused here**, and it is the one that
        looks wrong. A closed photograph is one head office looked at and upheld
        a FRAUD flag on -- that is gate 4's verdict about a comparison, not the
        door's verdict about the picture, and refusing it at intake would report
        "there is nothing in this photograph to read" for a photograph that was
        read perfectly well and found to be a duplicate. Gate 4's ruling is
        enforced where gate 4 lives.

        **No row is not the same as never refused**, which is `PipelineStore.get`'s
        own warning and the laundering bug wearing a third hat. A photograph
        ingested before `image_pipeline` existed has no row; so does one whose
        `mark` was swallowed by an unreachable database, which is a thing that
        write is explicitly allowed to do. For those, the stored verdict in
        `image_intake` is asked instead -- but ONLY when the photograph already
        has a vector, because that combination is precisely the one the reorder
        creates and nothing else. With no vector there is nothing to launder, the
        ordinary path re-asks the door, `check_intake_once` answers out of the
        same stored row for nothing if it is fresh and buys a new check if it is
        stale, and today's behaviour is preserved exactly. Narrowing the
        fallback to `embedded` is what keeps this method from quietly becoming a
        second, ageless intake cache with different rules from the first.

        A stored verdict that is old is still the answer for a HELD photograph,
        and that is a departure from `check_intake_once`'s age rule made on
        purpose. `INTAKE_REUSE_MAX_AGE_DAYS` exists because a verdict decided
        against an older question set may not answer today's question -- a fair
        worry for a photograph passing through. A held photograph is not passing
        through: the refusal is the thing it is being held on and the thing a
        challenge would dispute, and re-buying it could only produce a second
        opinion nobody asked for, at $0.000776, on a photograph already parked.

        Never raises. Every read here answers None on failure and None means
        "nothing to go on", which sends the photograph down the ordinary path --
        the expensive mistake rather than the unrecoverable one. Note honestly
        what that costs: with `image_pipeline` unreachable AND `image_intake`
        unreachable, the laundering bug is back, because both records of the
        refusal are gone and a vector is all that is left. There is no third
        place to look, and inventing a refusal from the absence of evidence would
        turn a database outage into a corpus of refused photographs.
        """
        state = ""
        row = await self._pipeline_row(image_id)
        cursor_unreadable = row is UNREADABLE
        if row is not None and not cursor_unreadable:
            state = str(row.get("state") or "")
        if state and state != STATE_HELD:
            return None
        if not state and not embedded:
            # Nothing recorded and nothing embedded: this is an ordinary new
            # photograph, or an old one from before the cursor existed that never
            # got past the door either. Either way there is no laundering to
            # prevent, so the ordinary path runs and pays for what it uses.
            return None

        stored = await self._stored_verdict(image_id)
        if stored is UNREADABLE:
            # **Neither record could be read, and the photograph has a vector.**
            # This is the one case the vector alone would decide, and deciding it
            # that way is the laundering bug: `_reused` would answer `success` on
            # a photograph that may be sitting on a refusal nobody can currently
            # see.
            #
            # Refusing instead is no better -- it would turn a database outage
            # into a corpus of refused photographs, which is why this method used
            # to give up here and let the ordinary path run.
            #
            # So neither. `UNDETERMINED` tells `ingest_image` to stop trusting
            # the vector as proof of passage and put the bytes back through the
            # door: one check, $0.000776, and a verdict that is actually about
            # this photograph rather than inherited from the fact that somebody
            # once embedded it. Nothing is laundered and nothing is invented.
            if cursor_unreadable:
                logger.warning(
                    "Neither the pipeline cursor nor the intake log could be read for "
                    "%s, which already has a vector -- re-asking the door rather than "
                    "treating the vector as proof it got past one",
                    image_id,
                )
            return UNDETERMINED
        if stored is None or not stored.reupload_required:
            # A held row whose verdict has gone -- the intake log switched off,
            # the row purged, the table unreadable -- is a state with no evidence
            # behind it. The photograph must go down the ordinary path so the
            # door rules again, which will re-refuse it if it is still refusable
            # and is the only way a wrong `held` ever gets corrected.
            #
            # **`None` is the wrong way to say that and was a bug.** None sends
            # this method's caller on to the two lines that answer out of
            # `_reused` -- so a photograph the cursor calls `held` whose verdict
            # cannot be produced came back `success`, which is the laundering bug
            # arriving by the one door this method exists to shut. The paragraph
            # above described the intended behaviour correctly and the return
            # value did not deliver it.
            #
            # UNDETERMINED is how it is said instead: forfeit the reuse shortcut,
            # keep the vector, and let gate 2 rule on the bytes. One check,
            # $0.000776, a verdict that is actually about this photograph.
            if stored is UNREADABLE or state == STATE_HELD:
                return UNDETERMINED
            return None

        logger.info(
            "image_id=%s is held at the intake gate (%s); answering from the stored verdict "
            "and spending nothing",
            image_id,
            stored.primary_reason or "no reason recorded",
        )
        if not state:
            # The cursor had no row and the intake log did. Writing it now is
            # what makes the NEXT submission of this photograph one indexed read
            # instead of two, and it is the only chance this service gets to
            # repair a row that an outage lost.
            await self._mark(image_id, STATE_HELD, source_url=link)
        return stored

    async def _stored_verdict(self, image_id: str):
        """The newest intake verdict on record for these bytes, or None.

        `last_check` plus `stored_result`, which between them are the faithful
        inverse of the row `_record_intake` wrote -- including the SMALLINT
        booleans and the semicolon-joined lists as the table holds them. Both are
        synchronous database work, so both go to a worker thread; running them
        inline would block the event loop for the whole of an indexed select on a
        remote Postgres, which is small but is not nothing when it happens on
        every ingest.

        Never raises: `last_check` warns and answers None on any read it could
        not make, and `stored_result` answers None for a row it cannot rebuild.
        The Usage on anything it returns is a genuine zero, because nothing was
        sent.
        """
        def _read():
            from app.core import intake_reuse

            row = intake_reuse.last_check(image_id)
            if row is None:
                return None
            return intake_reuse.stored_result(row, self.settings)

        try:
            return await run_in_threadpool(_read)
        except Exception as exc:  # noqa: BLE001 -- a stored verdict must not fail an ingest
            logger.warning("Could not read the stored intake verdict for %s: %s", image_id, exc)
            return UNREADABLE

    async def _settle(self, image_id: str, embedding: Optional[List[float]],
                      meta: Dict[str, Any], scene, report: SceneReport,
                      usage: Usage, intake) -> None:
        """Write the door's verdict onto records that were stored before it ruled.

        The reorder's one piece of untidiness, and it is cheaper to pay for than
        to argue away. Under the old order the vector and the scene row were
        written after the gate, so they carried the intake verdict and the whole
        ingest's bill as a matter of course. Under the new one they are written
        BEFORE the gate is asked -- which is the point, since a refusal has to
        keep them -- and at that moment two facts are still missing: what the
        door decided, and the $0.000776 it spent deciding.

        So both records are rewritten once, here, with the finished numbers.
        Neither rewrite sends anything to a model: `store.upsert` is one row of
        local SQL (one INSERT into `image_vectors`, which is a
        write and not a read and so does not touch the exhausted egress cap), and
        `SceneRecordStore.put` replaces the row for the same id by definition.
        The alternative was to leave the two records reporting the gate-1 spend
        and let `EmbedResult.usage` alone be right, which would mean the cost
        column on `image_scenes` quietly meant something different depending on
        which order the ingest ran under. A cost column that means two things is
        worse than a second local write.

        Skipped entirely when there is nothing to add: a reused verdict spent
        nothing and a refusal has no metadata -- `IntakeResult.to_metadata` is
        empty for anything but an accept, deliberately, so a refusal can never be
        written onto an image. A photograph refused by a reused verdict therefore
        gets no second write at all, which is the common case on a re-POST.

        Never fatal. `_record_scene` already swallows its own failures; the
        upsert is wrapped here on the same terms, because by this point the
        answer the caller asked for exists and a metadata refresh is not worth
        losing it over.
        """
        # `intake` is None when the door does not apply to this ingest and the
        # tamper check alone is what added to the bill.
        extra = sanitize_metadata(intake.to_metadata()) if intake is not None else {}
        if not extra and not usage.total_tokens:
            return
        meta.update(self._ingest_metadata(report, usage))
        meta.update(extra)
        if embedding is not None:
            try:
                await run_in_threadpool(
                    self.store.upsert, ids=[image_id], embeddings=[embedding], metadatas=[meta]
                )
            except Exception as exc:  # noqa: BLE001 -- a refresh must not fail an ingest
                logger.warning(
                    "Could not refresh the vector metadata for image_id=%s: %s", image_id, exc
                )
        await self._record_scene(image_id, scene, report, usage, meta)

    async def _refresh_cached_intake(self, image_id: str, held: Dict[str, Any],
                                     stored_scene: Optional[Dict[str, Any]],
                                     usage: Usage, intake) -> None:
        """Add retry spend and admission evidence without rewriting scene answers.

        Results report only this attempt's spend. Stored totals retain the paid
        embedding/probe and earlier failed gates, plus what this attempt spent.
        """
        extra = sanitize_metadata(intake.to_metadata()) if intake is not None else {}
        if not extra and not usage.total_tokens:
            return
        spent = usage.to_dict(self.settings)

        def updated(row):
            row = dict(row)
            for name, amount in spent.items():
                if name.endswith("_tokens"):
                    row[name] = int(row.get(name) or 0) + amount
            row["cost_usd"] = round(float(row.get("cost_usd") or 0) + spent["cost_usd"], 8)
            return row

        try:
            embedding = await self._stored_vector(image_id)
            if embedding is not None:
                meta = updated(held)
                meta.update(extra)
                await run_in_threadpool(
                    self.store.upsert, ids=[image_id], embeddings=[embedding], metadatas=[meta],
                )
        except Exception as exc:
            logger.warning("Could not refresh cached intake for image_id=%s: %s", image_id, exc)
        if self.settings.scene_log_enabled and stored_scene is not None:
            try:
                await run_in_threadpool(lambda: self.records.put(updated(stored_scene)))
            except Exception as exc:
                logger.warning("Could not add intake retry cost for image_id=%s: %s", image_id, exc)

    # --- the pipeline cursor --------------------------------------------------

    def _cursor_on(self) -> bool:
        """Whether a pipeline row is going to be written at all.

        Asked before anything is resolved FOR the cursor -- the identity in
        particular, which can cost one four-second scan of `dealerhistory` on a
        link this process has not seen. `_mark` checks the same two conditions
        itself and would be harmless without this, but harmless is not free: it
        would be harmless after the four seconds had already been spent on a
        deployment that keeps no cursor.

        Two conditions, and they are separate on purpose. PIPELINE_STATE_ENABLED
        is the policy -- somebody deciding this deployment does not track a
        photograph through the gates -- and `record_db_enabled` is the plumbing,
        a service with no RECORD_DB_HOST at all, which is how the test suite and
        every vector-only install run. Without the second check every ingest in
        those would log one warning about a database nobody configured.
        """
        if not getattr(self.settings, "pipeline_state_enabled", False):
            return False
        try:
            from app.core.record_db import record_db_enabled

            return bool(record_db_enabled(self.settings))
        except Exception as exc:  # noqa: BLE001 -- never fatal, see `_mark`
            logger.debug("Could not tell whether the record database is configured: %s", exc)
            return False

    async def _file_with_corpus(self, image_id: str, link: str) -> None:
        """A photograph read as history: `corpus` when the pipeline has no row for
        it, left as it is when it has one. Never fatal, like `_mark`."""
        if not self._cursor_on():
            return
        try:
            row = await run_in_threadpool(lambda: get_pipeline_store().get(image_id))
        except Exception as exc:  # noqa: BLE001 -- a cursor must not fail an ingest
            logger.warning("Could not read the pipeline row of %s: %s", image_id, exc)
            return
        if row is None:
            await self._mark(image_id, STATE_CORPUS, source_url=link)

    async def _record_print(self, image_id: str, image_bytes: bytes, source_url: str) -> None:
        """The near-copy check's print of this photograph. Best effort, like the scene row.

        A few milliseconds and no call: a perceptual hash and a greyscale
        thumbnail, so the next upload can be lined up against this one without
        downloading it. A photograph that could not be printed is only a
        photograph the check will fetch later -- see `candidates._check_frames`
        -- so nothing here may fail an ingest.
        """
        if not getattr(self.settings, "near_copy_enabled", False):
            return
        try:
            from app.core.record_db import record_db_enabled

            if not record_db_enabled(self.settings):
                return
            from app.core.near_copy import fingerprint
            from app.core.print_record import get_print_record_store

            found = await run_in_threadpool(
                fingerprint, image_bytes, int(getattr(self.settings, "near_copy_thumb_px", 640))
            )
            if found is not None:
                await run_in_threadpool(lambda: get_print_record_store().put(image_id, source_url, found))
        except Exception as exc:  # noqa: BLE001 -- never fatal, see above
            logger.warning("Could not keep the print of %s: %s", image_id, exc)

    async def _mark(self, image_id: str, state: str, **fields: Any) -> None:
        """Move one photograph to a pipeline state. Never fatal, ever.

        `PipelineStore.mark` already swallows a database failure, a blank
        `image_id` and a state outside `STATES`, and it is wrapped again here for
        the two failures it cannot swallow itself: the store raising on
        construction, and `get_record_db` raising because no host is configured.
        Both are import-time and deployment-time problems rather than facts about
        this photograph, so both are logged at warning and dropped.

        The house rule about log writes applies here more strongly than anywhere
        else in this file, and the reason is worth stating rather than assumed.
        The cursor is a note ABOUT work that is happening regardless: the vector
        is the thing worth having, the verdict is the thing the caller asked for,
        and a row saying where the photograph got to must never be the reason
        either is lost. That cuts both ways and the cost of the rule is real --
        a swallowed `mark` into `held` is precisely the row `_standing_refusal`
        will not find on the next submission, which is why that method has a
        second place to look.

        Synchronous work, so it goes to a worker thread. Nothing waits on the
        answer: `mark` returns the row it wrote and no caller in this file has
        any use for it.
        """
        if not self._cursor_on():
            return
        try:
            await run_in_threadpool(lambda: get_pipeline_store().mark(image_id, state, **fields))
        except Exception as exc:  # noqa: BLE001 -- a cursor must not fail an ingest
            logger.warning("Could not move %s to %s in the pipeline: %s", image_id, state, exc)

    async def _pipeline_row(self, image_id: str):
        """Where this photograph has got to, or None when nothing is recorded.

        Answers `UNREADABLE` -- not None -- when the read itself failed, because
        "nothing is recorded" and "I could not find out" are different facts and
        collapsing them is the laundering bug wearing its last hat. See
        `_standing_refusal`, the only caller, for what it does with the
        difference.

        **None means "nothing recorded" and must never be read as "never
        refused".** That misreading is the laundering bug in a third place, and
        `PipelineStore.get` says so in its own docstring; `_standing_refusal` is
        the only caller and it handles the distinction explicitly rather than
        letting a falsy row decide anything.

        A read that fails answers None too, for the same reason every other
        lookup in this file does: a cursor that cannot be read must not become a
        refused photograph. What it becomes instead is an ordinary ingest, and
        the fallback in `_standing_refusal` is what keeps that from being a free
        pass.
        """
        if not self._cursor_on():
            return None
        try:
            return await run_in_threadpool(lambda: get_pipeline_store().get(image_id))
        except Exception as exc:  # noqa: BLE001 -- a cursor must not fail an ingest
            logger.warning("Could not read the pipeline row for %s: %s", image_id, exc)
            return UNREADABLE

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
            row = await run_in_threadpool(lambda: self.records.get(image_id))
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
        report = None
        if want_scene:
            report = self._merge_scenes(
                scene_report_from_record(stored_scene) if self.settings.scene_log_enabled else None,
                self._scene_from_metadata(held),
            )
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
        cost. Written so the vector row is a complete record of the ingest rather than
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

    async def upright_copy(self, image_bytes: bytes, mime_type: str) -> Tuple[bytes, str]:
        """The bytes a QUERY embedding should be taken from.

        For the paths that embed a photograph to search with rather than to store
        -- the corpus is embedded upright, and a query that is not would miss it.
        As filed when the check is off or cannot answer.
        """
        if not bool(getattr(self.settings, "upright_enabled", False)):
            return image_bytes, mime_type
        turned_bytes, turned_mime, _, _ = await self._upright(
            image_bytes, mime_type, content_id(image_bytes)
        )
        return turned_bytes, turned_mime

    async def _upright(
        self, image_bytes: bytes, mime_type: str, image_id: str
    ) -> Tuple[bytes, str, Optional[int], Usage]:
        """The bytes the models should see, the turn applied, and what asking cost.

        Never raises. Any failure -- the call, the answer, the re-encode -- hands
        back the photograph as filed and no turn, which is exactly what ingest did
        before this step existed. The cost is returned whatever happened: a call
        that answered badly was still billed.
        """
        from app.core.upright import get_upright_client, turned

        found = await get_upright_client().find(image_bytes)
        if found.turn is None:
            logger.warning("Upright check skipped for %s: %s", image_id, found.error)
            return image_bytes, mime_type, None, found.usage
        if found.turn == 0:
            return image_bytes, mime_type, 0, found.usage
        try:
            rotated, rotated_mime = turned(image_bytes, found.turn)
        except Exception as exc:  # noqa: BLE001 -- read it as filed rather than lose it
            logger.warning("Could not turn %s by %d: %s", image_id, found.turn, exc)
            return image_bytes, mime_type, None, found.usage
        logger.info("Turned %s %d degrees clockwise before reading it", image_id, found.turn)
        return rotated, rotated_mime, found.turn, found.usage

    async def _tamper(
        self, image_bytes: bytes, mime_type: str, image_id: str, link: str = "",
        new: bool = True,
    ) -> Tuple[Optional[Dict[str, Any]], Usage]:
        """Ask the tamper check of one photograph, once. Never raises.

        Hands back the finding as `tamper_record.normalise` shapes it -- None
        when the check did not run -- and what asking cost.

        **Two halves.** The shape of the picture is read off the bytes for
        nothing, always. The model is asked only with TAMPER_ASK_MODEL on, which
        is not the default: it found none of six AI edits. A photograph with a
        camera's shape and no model answer leaves no row -- there is nothing to
        say about it that its stored width and height do not already say.

        **Nothing is bought twice.** A photograph the corpus has never seen
        cannot have been asked, so it is asked without looking. One it already
        holds is looked up first, and an answered row under the current
        `PROMPT_VERSION` is handed back for nothing.

        **Only with a record database.** The finding is acted on by the fraud
        check's worker reading `image_tamper_checks`, so an install with nowhere
        to write it would be paying for an answer nobody can use.

        **This method raises no flag and moves no state.** It writes the row and
        returns. Putting a flagged photograph in front of head office is gate 3's
        job -- `ingest_worker._run_one` reads the row and adds the ground -- for
        the reason given at the top of this file: nothing here may claim a
        photograph reached somewhere it has not looked.
        """
        nothing = Usage(estimated=False)
        if not bool(getattr(self.settings, "tamper_check_enabled", False)):
            return None, nothing
        try:
            from dataclasses import replace

            from app.core.record_db import record_db_enabled
            from app.core.tamper_check import (
                PROMPT_VERSION,
                TamperFinding,
                get_tamper_client,
                shape_of,
            )
            from app.core.tamper_record import get_tamper_record_store, normalise, to_row

            if not record_db_enabled(self.settings):
                return None, nothing
            ask = bool(getattr(self.settings, "tamper_ask_model", False))
            store = await run_in_threadpool(get_tamper_record_store)
            if not new:
                earlier = await run_in_threadpool(store.latest, image_id)
                # A row kept for the shape alone does not stand in for an answer
                # once the model is being asked.
                if (earlier is not None and earlier["answered"]
                        and earlier["prompt_version"] == PROMPT_VERSION
                        and (earlier["asked"] or not ask)):
                    return earlier, nothing
            shape = shape_of(image_bytes)
            if ask:
                found = replace(
                    await get_tamper_client().check(image_bytes, mime_type), shape=shape
                )
            elif shape:
                found = TamperFinding(asked=False, shape=shape)
            else:
                return None, nothing
        except Exception as exc:  # noqa: BLE001 -- never fatal to an ingest
            logger.warning("Tamper check skipped for %s: %s", image_id, exc)
            return None, nothing

        spent = costing.from_tamper(found)
        if not found.answered:
            logger.warning("Tamper check could not be made for %s: %s", image_id, found.error)
        # Shaped before it is saved, so a failed write loses the row and not the
        # answer this ingest goes on to report.
        row = normalise(to_row(image_id, found, self.settings, source_url=link))
        try:
            await run_in_threadpool(store.save, image_id, found, self.settings, link)
        except Exception as exc:  # noqa: BLE001 -- a log write must not fail an ingest
            logger.warning("Could not log the tamper check for %s: %s", image_id, exc)
        if row["flagged"]:
            logger.info("Tamper check flagged %s: %s", image_id, "; ".join(row["flags"]))
        return row, spent

    @staticmethod
    def _tamper_summary(row: Optional[Dict[str, Any]]) -> Optional[TamperSummary]:
        """A stored tamper row as the response model, or None when there is none."""
        if not row:
            return None
        return TamperSummary(
            flagged=bool(row.get("flagged")),
            flags=list(row.get("flags") or []),
            labels=list(row.get("labels") or []),
            levels=dict(row.get("levels") or {}),
            evidence=row.get("evidence") or "",
            answered=bool(row.get("answered")),
            checked_at=row.get("checked_at"),
            model=row.get("model") or "",
        )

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
            # Which published stage definitions read this photograph. NULL is the
            # built-in wording. Recorded here rather than inferred later: the
            # definitions can be republished at any time, and a rung that starts
            # drifting is otherwise unattributable -- the readings look fine and
            # nothing on the row says which prose produced them.
            # Through the `vision` property, not `_vision`: the raw attribute is
            # None until first use, and `getattr(None, ...)` would quietly record
            # every row as the built-in wording. The property is also None when
            # scene analysis is off -- and then there is no scene to write.
            "stage_prompt_version": getattr(self.vision, "stage_prompt_version", None),
            # How far the photograph was turned before it was read. Here as well as
            # on the vector because the questionnaire answered about the TURNED copy
            # -- its `image_orientation` now says upright -- and this is the only
            # record that the filed photograph is not.
            "upright_turn": image_meta.get("upright_turn"),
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
            await run_in_threadpool(lambda: self.records.put(row))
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
            await run_in_threadpool(lambda: self.urls.put(row))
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
        # The corpus is embedded upright, so the query has to be too: a sideways
        # query against upright vectors scores as a different photograph.
        image_bytes, mime_type = await self.upright_copy(image_bytes, mime_type)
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
