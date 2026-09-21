"""The stage definitions, read and rewritten without a deploy.

    GET  /api/v1/rules/stages            what is in force, the history, the drafts
    POST /api/v1/rules/stages/draft      plain English in, a candidate out (Gemini)
    POST /api/v1/rules/stages/drafts     save a candidate without publishing it
    DELETE /api/v1/rules/stages/drafts/{id}  throw a candidate away
    POST /api/v1/rules/stages            publish a candidate
    POST /api/v1/rules/stages/{v}/activate   roll back to an earlier version
    POST   /api/v1/rules/stages/ladder              add a stage, with its definition
    PATCH  /api/v1/rules/stages/ladder/{id}         rename a stage
    PUT    /api/v1/rules/stages/ladder/{id}/definition   rewrite what one stage means
    DELETE /api/v1/rules/stages/ladder/{id}         delete a stage (its findings stay)
    POST   /api/v1/rules/stages/ladder/{id}/move    move a rung

**Generating and saving are separate presses, and neither is automatic.**
`/stages/draft` spends a Gemini call and returns a candidate; `/stages/drafts`
stores one and spends nothing. A body typed by hand needs no model at all, which
matters: improving the wording must not cost $0.005 a press just to get an
editable starting point. Only `POST /stages` puts anything in front of a
photograph.

**The wording and the stages are edited through different doors.** A body
publish changes what the stages MEAN; the `/stages/ladder` routes change which
stages there are, and each of those rewrites the matching `name:` line in the same
publish, so the list and the definitions never disagree -- see
`app/core/stage_ladder.py`. `stage_prompt.validate()` refuses a body that fails to
define a live stage or appears to define one the ladder does not have, and it runs
on the draft, the publish and every stage edit.

**A publish is live on the next photograph.** `GeminiVisionClient` reads
`build_prompt()` when it is constructed and is cached one per process, so
publishing calls `reset_vision_client()`. Nothing in flight is disturbed: a read
already sent finishes under the prompt it was sent with.

**A draft costs $0.005301, measured; publishing costs whatever is read next.**
No photograph is sent, but the answer is a full two-thousand-character body and
output bills at $2.50/M -- so a draft is about 1.9x a complete 59-field read of
a real photograph. Worth knowing before iterating on the wording five times.
What is expensive is still the consequence: every photograph read afterwards is
$0.002828 under wording nobody has measured, which is why
`stage_prompt_version` goes onto each scene row and why the previous version
stays one activation away.

**There is no measurement gate here, deliberately, and it is a real risk.**
Prompt wording in this service has broken things quietly before: rules added to
the judge prompt dropped duplicate detection from 18/19 to 1-5/19, three times,
with nothing malformed on the way down. The chosen trade is a fast loop with
versions and provenance rather than a forced replay. `scripts/refit_intake_framing.py`
is the pattern for the replay if that trade stops looking good.
"""
import logging
from typing import Optional

from fastapi import APIRouter, Body, Form, HTTPException, Query
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.core import stage_ladder
from app.core.gemini_client import GeminiAPIError
from app.core.image_fields import DEFAULT_STAGE_NOTE, stage_note
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.stage_draft import get_stage_draft_store
from app.core.stage_prompt import get_stage_prompt_store, validate
from app.models.schemas import (
    StageRow,
    StageRuleDraft,
    StageRulesDraftResponse,
    StageRulesResponse,
    StageRuleVersion,
)

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "Rule engine"


def _refresh_vision_client() -> None:
    """Make the next photograph read under the wording just published.

    The client caches its prompt at construction and `get_vision_client()`
    caches the client, so without this a publish would take effect on the next
    deploy. Never fatal: a failure here means the new wording waits for the next
    process rather than the publish being lost.
    """
    try:
        from app.core.vision_client import reset_vision_client

        reset_vision_client()
    except Exception as exc:  # noqa: BLE001 -- a cache drop must not fail a publish
        logger.warning("Published, but the vision client was not refreshed: %s", exc)


def _drafts() -> list:
    """The saved candidates, or none if that table cannot be read.

    Swallowed rather than raised: a draft list is a convenience beside the
    published wording, and failing the whole screen because a workspace table is
    unreachable would hide the thing people actually came to read.
    """
    try:
        return [StageRuleDraft(**row) for row in get_stage_draft_store().drafts()]
    except Exception as exc:  # noqa: BLE001 -- drafts are not load-bearing
        logger.warning("Could not read the saved drafts: %s", exc)
        return []


def _ladder_fields(ladder) -> dict:
    """The stage lists as the response carries them, off one ladder so they agree."""
    return {
        "stages": list(ladder.answers()),
        # Split so the screen can draw a sequence as a sequence. Retired and
        # deleted stages are in neither: a stage nobody may answer with must never
        # be offered as something to define. They are in `stage_rows`, flagged.
        "ladder": list(ladder.names()),
        "off_ladder": list(ladder.off_names()),
        "stage_rows": [StageRow(**row) for row in ladder.rows()],
    }


def _state(store, limit: int = 50) -> StageRulesResponse:
    active = store.active()
    stage_ladder.invalidate()
    return StageRulesResponse(
        **_ladder_fields(stage_ladder.current()),
        default_body=DEFAULT_STAGE_NOTE,
        live_body=stage_note(),
        active=StageRuleVersion(**active) if active else None,
        versions=[StageRuleVersion(**row) for row in store.versions(limit)],
        drafts=_drafts(),
        saving=True,
    )


@router.get("/stages", response_model=StageRulesResponse, tags=[TAG])
async def read_stage_rules(
    limit: int = Query(50, ge=1, le=200, description="How many versions of history"),
):
    """What each rung means right now, what it means in the code, and the history.

    `live_body` is what the next photograph will actually be read under, which is
    the published override when there is one and `default_body` when there is
    not. They are both returned because the difference is the thing a reviewer is
    looking for, and computing it in the browser from two endpoints invites the
    two halves to be a page apart in time.
    """
    if not record_db_enabled():
        # Still answerable, and the honest answer is the wording in the code:
        # with nowhere to store a version, that is what every read uses.
        return StageRulesResponse(
            **_ladder_fields(stage_ladder.seed()),
            default_body=DEFAULT_STAGE_NOTE,
            live_body=DEFAULT_STAGE_NOTE,
            active=None,
            versions=[],
            saving=False,
            message="No record database is configured, so no version can be kept and the "
                    "wording in the code is what every photograph is read under.",
        )
    try:
        return await run_in_threadpool(_state, get_stage_prompt_store(), limit)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/stages/draft", response_model=StageRulesDraftResponse, tags=[TAG])
async def draft_stage_rules(
    rules: str = Form(
        ...,
        description="What should change, in plain English. Contradicting the current "
                    "wording is how you change it -- the note wins.",
    ),
    against: Optional[str] = Form(
        None,
        description="The body to revise. Defaults to what is live. Pass the previous draft "
                    "to iterate on it rather than starting again from what is published.",
    ),
):
    """Turn plain English into a candidate set of definitions.

    **Nothing is stored and nothing goes live.** This spends one text-only call
    -- no photograph, about $0.0053 measured -- and hands back the candidate with
    whatever is wrong with it. Publishing is a separate press.

    `problems` non-empty means it cannot be published as it stands: a rung was
    dropped, one was invented, or the answer was cut off. The body is returned
    anyway, because a reviewer editing it by hand is a perfectly good next step.
    """
    text = str(rules or "").strip()
    if not text:
        raise HTTPException(
            status_code=400,
            detail="Say what should change. An empty note has nothing to fold in.",
        )
    current = str(against or "").strip() or stage_note()
    try:
        from app.core.stage_prompt_writer import get_stage_prompt_client

        drafted = await get_stage_prompt_client().draft(
            text, current, list(stage_ladder.current().answers())
        )
    except GeminiAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return StageRulesDraftResponse(**drafted.to_dict(), against=current)


@router.post("/stages/drafts", response_model=StageRuleDraft, tags=[TAG])
async def save_stage_draft(
    body: str = Body(..., embed=True, description="The candidate definitions to keep"),
    author: Optional[str] = Body(None, embed=True, description="Who is saving it"),
    summary: Optional[str] = Body(
        None, embed=True, description="One line on what it changes"
    ),
    notes: Optional[str] = Body(
        None, embed=True,
        description="The plain English behind it, kept so it can be regenerated later",
    ),
    based_on: Optional[int] = Body(
        None, embed=True,
        description="The version it was written against. Null means the wording in the code.",
    ),
    model: Optional[str] = Body(
        None, embed=True, description="The model that produced it; omit for a hand-written one"
    ),
    cost_usd: Optional[float] = Body(
        None, embed=True, description="What generating it cost, if a model produced it"
    ),
    draft_id: Optional[int] = Body(
        None, embed=True,
        description="Overwrite this draft instead of creating one. A draft is a workspace, so "
                    "refining a candidate keeps its id rather than leaving a trail of rows.",
    ),
):
    """Keep a candidate without putting it live. **No model call, no cost.**

    This is the button that was missing: before it, a generated candidate lived
    in a browser tab and the only way to keep one was to publish it -- which put
    it in front of every photograph read afterwards. A person who wanted to sleep
    on a wording had no move.

    **An invalid body is saved and its problems are reported.** Half-written is
    the normal state of a draft, and the check that matters runs on publish. What
    is refused is an empty one, which is not a draft.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so a draft cannot be kept.",
        )
    try:
        saved = await run_in_threadpool(
            get_stage_draft_store().save,
            body, str(author or ""), str(summary or ""), str(notes or ""),
            based_on, str(model or ""), cost_usd, draft_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return StageRuleDraft(**saved)


@router.delete("/stages/drafts/{draft_id}", response_model=StageRulesResponse, tags=[TAG])
async def delete_stage_draft(draft_id: int):
    """Throw a candidate away. Published versions are untouched -- those are kept."""
    if not record_db_enabled():
        raise HTTPException(status_code=404, detail="No record database is configured.")
    try:
        gone = await run_in_threadpool(get_stage_draft_store().delete, draft_id)
        if not gone:
            raise HTTPException(status_code=404, detail=f"No draft {draft_id}.")
        answer = await run_in_threadpool(_state, get_stage_prompt_store())
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    answer.message = f"Draft {draft_id} deleted."
    return answer


@router.post("/stages", response_model=StageRulesResponse, tags=[TAG])
async def publish_stage_rules(
    body: str = Body(..., embed=True, description="The definitions to put live"),
    author: Optional[str] = Body(None, embed=True, description="Who is publishing"),
    summary: Optional[str] = Body(
        None, embed=True, description="One line on what changed, for the history"
    ),
    from_draft: Optional[int] = Body(
        None, embed=True,
        description="The draft this body came from. It is deleted once the version exists, so "
                    "a candidate does not linger in the workspace as a copy of something now "
                    "published.",
    ),
):
    """Put a set of definitions live, as a new version.

    Validated again here rather than trusting the draft: this route also takes a
    hand-edited body, and the check is what keeps the rung vocabulary fixed
    however the text arrived.

    Live on the next photograph. The version before it stays one activation away.
    """
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so a version cannot be kept.",
        )
    problems = validate(body)
    if problems:
        raise HTTPException(status_code=400, detail=" ".join(problems))
    try:
        store = get_stage_prompt_store()
        published = await run_in_threadpool(
            store.publish, body, str(author or ""), str(summary or "")
        )
        # Each sentence onto the stage it defines. The version keeps the whole body
        # for the history; the rows are what the next photograph is read under.
        await run_in_threadpool(stage_ladder.apply_body, body, str(author or ""))
        _refresh_vision_client()
        if from_draft:
            # After the version exists, never before: a delete that ran first
            # would lose the candidate if the publish then failed. A failure here
            # leaves a draft identical to a published version, which is untidy
            # and costs nothing.
            try:
                await run_in_threadpool(get_stage_draft_store().delete, int(from_draft))
            except Exception as exc:  # noqa: BLE001 -- the publish already succeeded
                logger.warning("Published, but draft %s was not removed: %s", from_draft, exc)
        answer = await run_in_threadpool(_state, store)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    answer.message = (
        f"Published as v{published['version']}. Every photograph read from now on uses it; "
        f"the readings already stored were read under whatever was live at the time."
    )
    return answer


@router.post("/stages/{version}/activate", response_model=StageRulesResponse, tags=[TAG])
async def activate_stage_rules(version: int):
    """Make an earlier version live again. The rollback, and it costs nothing."""
    if not record_db_enabled():
        raise HTTPException(
            status_code=404, detail="No record database is configured."
        )
    try:
        store = get_stage_prompt_store()
        found = await run_in_threadpool(store.activate, version)
        if found is None:
            raise HTTPException(status_code=404, detail=f"No version {version}.")
        # The stage rows go back with the wording. A rollback that restored the
        # definitions and left the live stages where they were would leave the two
        # describing different ladders.
        await run_in_threadpool(stage_ladder.restore_version, version)
        _refresh_vision_client()
        answer = await run_in_threadpool(_state, store)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    answer.message = f"v{version} is live again."
    return answer



# --- the stages themselves ---------------------------------------------------------
#
# Each edit publishes a new version carrying the changed ladder AND the matching
# definitions, so everything above -- history, rollback, the version on every scene
# row -- covers stage edits with no extra machinery. A stage is never removed from
# the registry: a delete is a version without it, and the findings citing it stay.


async def _edit(action, success: str) -> StageRulesResponse:
    if not record_db_enabled():
        raise HTTPException(
            status_code=404,
            detail="No record database is configured, so the stages cannot be changed.",
        )
    try:
        result = await run_in_threadpool(action)
    except stage_ladder.StageNameTaken as exc:
        # 409 with the free name alongside, so the screen can warn and offer it
        # rather than make the person guess the next suffix.
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "name": exc.name, "proposed": exc.proposed},
        )
    except stage_ladder.LadderEditError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    _refresh_vision_client()
    try:
        answer = await run_in_threadpool(_state, get_stage_prompt_store())
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    version = (result.get("version") or {}).get("version")
    answer.warnings = list(result.get("warnings") or [])
    answer.message = f"{success} Published as v{version}; the next photograph reads under it."
    return answer


@router.post("/stages/ladder", response_model=StageRulesResponse, tags=[TAG])
async def add_stage(
    name: str = Body(..., embed=True, description="The new stage's name. Saved as snake_case."),
    definition: str = Body(
        ..., embed=True, description="What the stage looks like in a photograph. One line."
    ),
    position: Optional[int] = Body(
        None, embed=True,
        description="Where on the ladder it goes, 0 first. Omit to add it as the last rung.",
    ),
    kind: str = Body(
        "ladder", embed=True,
        description="`ladder` for a position in the sequence of works, `off_ladder` for an "
                    "answer with no position.",
    ),
    author: Optional[str] = Body(None, embed=True, description="Who is adding it"),
):
    """Add a stage, with its definition, as a new version.

    **409 when the name has ever been used** -- by a live stage, a deleted one, or
    one renamed away from it. A name is never given to a second stage, because a
    finding holding that word would then point at the wrong one. The response
    carries `proposed`, the next free `_v1`, `_v2`; sending that name succeeds.
    """
    clean = stage_ladder.normalise_name(name)
    return await _edit(
        lambda: stage_ladder.add_stage(
            name, definition, position=position, kind=kind, author=str(author or ""),
        ),
        f"Added `{clean}`.",
    )


@router.patch("/stages/ladder/{stage_id}", response_model=StageRulesResponse, tags=[TAG])
async def rename_stage(
    stage_id: int,
    name: str = Body(..., embed=True, description="The new name. Saved as snake_case."),
    author: Optional[str] = Body(None, embed=True, description="Who is renaming it"),
):
    """Rename a live stage. Its definition line is renamed in the same version.

    Findings read under the old name keep pointing at this stage: the old name is
    kept on it, and resolves to it for good. 409 as for an add when the new name has
    ever belonged to another stage.
    """
    clean = stage_ladder.normalise_name(name)
    return await _edit(
        lambda: stage_ladder.rename_stage(stage_id, name, author=str(author or "")),
        f"Renamed to `{clean}`.",
    )


@router.put("/stages/ladder/{stage_id}/definition", response_model=StageRulesResponse,
            tags=[TAG])
async def define_stage(
    stage_id: int,
    definition: str = Body(..., embed=True, description="What the stage looks like. One line."),
    author: Optional[str] = Body(None, embed=True, description="Who is rewriting it"),
):
    """Rewrite one stage's definition, on its own row.

    The whole-note publish does every stage at once; this does one, and is how a
    stage published with a blank definition gets filled in.
    """
    return await _edit(
        lambda: stage_ladder.define_stage(stage_id, definition, author=str(author or "")),
        "Definition rewritten.",
    )


@router.delete("/stages/ladder/{stage_id}", response_model=StageRulesResponse, tags=[TAG])
async def delete_stage(
    stage_id: int,
    author: Optional[str] = Query(None, description="Who is deleting it"),
):
    """Take a stage off the ladder, as a new version. **Nothing is erased.**

    The stage stays in the registry and every finding that cites it still resolves
    to it; it is simply no longer offered to the model. Rolling back to the version
    before brings it back. The fallback stage cannot be deleted.
    """
    return await _edit(
        lambda: stage_ladder.delete_stage(stage_id, author=str(author or "")),
        "Stage deleted; its findings are kept.",
    )


@router.post("/stages/ladder/{stage_id}/move", response_model=StageRulesResponse, tags=[TAG])
async def move_stage(
    stage_id: int,
    position: int = Body(..., embed=True, description="The rung's new position, 0 first"),
    author: Optional[str] = Body(None, embed=True, description="Who is moving it"),
):
    """Move a rung. Progress between photographs read either side of the move is not
    compared across the stretch that changed -- see `stage_ladder.comparable`."""
    return await _edit(
        lambda: stage_ladder.move_stage(stage_id, position, author=str(author or "")),
        "Stage moved.",
    )
