"""The verdict rules, read, tried and published without a deploy.

    GET  /api/v1/rules/verdict                 the rules in force, the history, the vocabulary
    POST /api/v1/rules/verdict                 publish a rule set as the next version
    POST /api/v1/rules/verdict/{v}/activate    make an earlier version live again
    POST /api/v1/rules/verdict/try             what a rule set would change, over past verdicts
    GET  /api/v1/rules/verdict/log             the newest verdicts, with the rules that fired

`app/core/verdict_rules.py` says what a rule may be; `verdict_rule_store.py`
keeps the versions. These are the stage-rule routes' twins, on purpose: a
version a person can quote, a rollback that is one press, and nothing live that
was not checked whole first.

**Try before publish, and it is free.** Every verdict is logged with the facts
it was reached on (`image_verdicts`), and those facts are the rule engine's whole
input -- so `/try` reads a rule set over the newest of them and says which
verdicts would change, with no photograph fetched and no model asked.

**A publish is live on the next verdict** in this process, and within thirty
seconds in any other: `active_rule_set` remembers the live set that long.
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.core import verdict_rules
from app.core.judgement import in_force
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.verdict_record import get_verdict_record_store
from app.core.verdict_rule_store import active_rule_set, get_verdict_rule_store
from app.models.schemas import (
    VerdictLogResponse,
    VerdictRulesResponse,
    VerdictRuleTryResponse,
    VerdictRuleVersion,
)

logger = logging.getLogger(__name__)

router = APIRouter()

TAG = "Rule engine"

_NO_DATABASE = "No record database is configured, so no version can be kept."


def _switched_off(rule_set: Dict[str, Any]) -> List[str]:
    """Rules on in this set that an environment setting switches off."""
    held = in_force(rule_set)
    return [
        one.get("id") for one in rule_set.get("rules") or []
        if one.get("enabled", True)
        and not (verdict_rules.rule(held, one.get("id")) or {}).get("enabled", True)
    ]


def _vocabulary() -> Dict[str, Any]:
    return {
        "starting": verdict_rules.STARTING_RULE_SET,
        "facts": verdict_rules.FACTS,
        "operators": {name: list(kinds) for name, kinds in verdict_rules.OPERATORS.items()},
        "outcomes": list(verdict_rules.OUTCOMES),
        "families": list(verdict_rules.FAMILIES),
    }


def _state(limit: int = 50) -> VerdictRulesResponse:
    rule_set, version, gap = active_rule_set()
    versions = get_verdict_rule_store().versions(limit)
    return VerdictRulesResponse(
        rule_set=rule_set,
        version=version,
        versions=[VerdictRuleVersion(**row) for row in versions],
        switched_off=_switched_off(rule_set),
        gap=gap,
        saving=True,
        **_vocabulary(),
    )


def _checked(rules: List[Dict[str, Any]], settings: Dict[str, Any]) -> Dict[str, Any]:
    """The rule set out of a request body, or a 400 listing every problem."""
    rule_set = {"rules": rules, "settings": settings}
    problems = verdict_rules.validate(rule_set)
    if problems:
        raise HTTPException(status_code=400, detail={"problems": problems})
    return rule_set


@router.get("", response_model=VerdictRulesResponse, tags=[TAG])
async def read_verdict_rules(
    limit: int = Query(50, ge=1, le=200, description="How many versions of history"),
):
    """The rules every verdict is decided under right now, and the history."""
    if not record_db_enabled():
        starting = verdict_rules.STARTING_RULE_SET
        return VerdictRulesResponse(
            rule_set=starting,
            version=None,
            versions=[],
            switched_off=_switched_off(starting),
            saving=False,
            message=f"{_NO_DATABASE} The starting rules decide every verdict.",
            **_vocabulary(),
        )
    try:
        return await run_in_threadpool(_state, limit)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("", response_model=VerdictRulesResponse, tags=[TAG])
async def publish_verdict_rules(
    rules: List[Dict[str, Any]] = Body(..., embed=True, description="Every rule, in order"),
    settings: Dict[str, Any] = Body(..., embed=True, description="The rule set's settings"),
    note: Optional[str] = Body(None, embed=True, description="One line on what changed"),
    author: Optional[str] = Body(None, embed=True, description="Who is publishing"),
):
    """Put a rule set live as the next version. 400 with `detail.problems` when it
    does not validate; nothing is written then."""
    rule_set = _checked(rules, settings)
    if not record_db_enabled():
        raise HTTPException(status_code=404, detail=_NO_DATABASE)
    try:
        published = await run_in_threadpool(
            get_verdict_rule_store().publish, rule_set, str(author or ""), str(note or "")
        )
        answer = await run_in_threadpool(_state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"problems": [str(exc)]}) from None
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    answer.message = (
        f"Published as v{published['version']}. Every verdict from now on is decided under "
        f"it; the verdicts already given stand as they were."
    )
    return answer


@router.post("/try", response_model=VerdictRuleTryResponse, tags=[TAG])
async def try_verdict_rules(
    rules: List[Dict[str, Any]] = Body(..., embed=True, description="Every rule, in order"),
    settings: Dict[str, Any] = Body(..., embed=True, description="The rule set's settings"),
    limit: int = Body(500, embed=True, ge=1, le=5000, description="How many past verdicts"),
):
    """What this rule set would have said about the newest verdicts. Spends nothing."""
    rule_set = _checked(rules, settings)
    if not record_db_enabled():
        return VerdictRuleTryResponse(
            message="No record database is configured, so there are no past verdicts to try "
                    "it on."
        )
    try:
        rows = await run_in_threadpool(get_verdict_record_store().recent, limit)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    found = verdict_rules.replay(in_force(rule_set), rows)
    message = (
        f"{found['changed']} of {found['checked']} past verdict(s) would change."
        if found["checked"] else "No verdict has been logged yet, so there is nothing to try it on."
    )
    if found["needs_judge"]:
        message += (
            f" {found['needs_judge']} settled copy(ies) would go to the AI judge instead, and "
            f"are left as they were."
        )
    return VerdictRuleTryResponse(**found, message=message)


@router.post("/{version}/activate", response_model=VerdictRulesResponse, tags=[TAG])
async def activate_verdict_rules(version: int):
    """Make an earlier version live again. The rollback, and it costs nothing."""
    if not record_db_enabled():
        raise HTTPException(status_code=404, detail=_NO_DATABASE)
    try:
        store = get_verdict_rule_store()
        found = await run_in_threadpool(store.get, version)
        if found is None:
            raise HTTPException(status_code=404, detail=f"No version {version}.")
        # Checked again: the rules a version may hold can have narrowed since it
        # was published, and a set that no longer validates must not go live.
        problems = (["its body is not a rule set"] if found["rule_set"] is None
                    else verdict_rules.validate(found["rule_set"]))
        if problems:
            raise HTTPException(status_code=400, detail={"problems": problems})
        await run_in_threadpool(store.activate, version)
        answer = await run_in_threadpool(_state)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    answer.message = f"v{version} is live again."
    return answer


@router.get("/log", response_model=VerdictLogResponse, tags=[TAG])
async def verdict_log(
    limit: int = Query(100, ge=1, le=1000, description="How many verdicts, newest first"),
):
    """The newest verdicts, each with the facts it was reached on and the rules that fired."""
    if not record_db_enabled():
        return VerdictLogResponse(saving=False)
    try:
        store = get_verdict_record_store()
        items = await run_in_threadpool(store.recent, limit)
        counts = await run_in_threadpool(store.counts)
    except RecordDatabaseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return VerdictLogResponse(items=items, counts=counts)
