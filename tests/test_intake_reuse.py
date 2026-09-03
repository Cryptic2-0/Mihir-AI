"""One photograph, one intake check, for ever -- and the door a person can open.

Two things live in `app/core/intake_reuse.py` and they are two halves of the same
argument about money and evidence.

The first is that the check is bought once per photograph. `image_id` is a hash
of the bytes, so the same photograph arriving under a second link is the same
`image_id` -- which in this corpus is not an edge case but the thing the service
exists to find -- and the front door has to answer that second arrival from the
row it already has rather than spending $0.000776 to be told the same thing. The
single most valuable assertion in this file is therefore a CALL COUNT: two
arrivals, one model call. Everything else here is about not getting that saving
by cheating.

The second is that a refusal is evidence and a release is separate from it. A
field executive who says the machine was wrong does not get to edit the verdict
-- 61% of refusals are one policy rule and the disputed ones are the only list
that rule can be re-fitted against -- so the release is a pair of columns on
`image_intake_challenges` and `released_for` is the join that finds it.

Two things this file deliberately does not do. It never makes a live
`generateContent` call: `check_intake` is patched at the name `intake_reuse`
imported it under, which is also what makes the call count assertable. And it
never re-derives a verdict. `stored_result` copies the stored `verdict` column
out as it stands, and the test below is written so that re-running `reasons_for`
over the stored answers would NOT satisfy it -- because three refusal rules have
a settings switch behind them, and a verdict that was re-derived would let a
photograph refused last month come back accepted today because somebody turned
`INTAKE_REQUIRE_WHOLE_BUILDING` off.
"""
from datetime import datetime, timedelta

import pytest

from app.config import get_settings
from app.core.costing import Usage
from app.core.image_id import content_id
from app.core.intake_gate import STAGE_MODEL, IntakeResult
from app.core.intake_model import REUPLOAD, REUPLOAD_RULES, reasons_for, verdict_for
from app.core.intake_record import to_row as intake_to_row
from app.core.intake_reuse import (
    STAGE_REUSED,
    check_intake_once,
    last_check,
    released_for,
    stored_result,
)

from tests.test_intake import answer, detailed_image
from tests.test_intake_challenge import challenges  # noqa: F401 -- a fixture

# The catalogue is the only definition of a refusal message. The stored column
# holds rule NAMES on purpose, so this is what a rebuilt verdict has to say --
# today's wording for a rule reworded since, not a copy of the sentence that was
# current when the photograph arrived.
RULE_MESSAGES = {rule.name: rule.message for rule in REUPLOAD_RULES}


def _result(**overrides):
    """One `IntakeResult` as the gate would have produced it, with a real bill.

    Built from the same `answer()` dictionary the rest of the intake suite
    changes one field of at a time, so a verdict here is the verdict the rules
    actually reach rather than one asserted into place. The usage numbers are the
    measured ones -- 1360 prompt tokens is what an intake check costs -- because
    the whole point of the reuse tests below is that they come back as zero.
    """
    fields = answer(**overrides)
    return IntakeResult(
        status="ok",
        verdict=verdict_for(fields),
        reasons=reasons_for(fields),
        stage=STAGE_MODEL,
        fields=fields,
        quality={"quality_status": "ok", "quality_blur": 812.5, "quality_pixels": "400x400"},
        model="fake-intake",
        usage=Usage(vision_input_tokens=1360, vision_output_tokens=80, estimated=False),
    )


@pytest.fixture()
def reuse_settings():
    """Settings with reuse on, no expiry, and releases honoured.

    A `model_copy` rather than a `monkeypatch.setattr` on `get_settings()`:
    that object is cached and process-wide, so a raw setattr on it leaks into
    every later test in the run -- the hazard `tests/test_intake.py` writes down
    on `intake_reject_selfies`. A copy is passed in explicitly instead, which is
    what every function under test accepts.
    """
    return get_settings().model_copy(update={
        "intake_enabled": True,
        "intake_reuse_checks": True,
        "intake_reuse_max_age_days": 0,
        "intake_challenge_releases": True,
    })


@pytest.fixture()
def counted_check(monkeypatch):
    """Patch the paid call and hand back the list of times it was made.

    Patched at `app.core.intake_reuse.check_intake` -- the name that module
    imported it under -- rather than at `intake_gate`, because that is the name
    `check_intake_once` actually calls and because counting the calls is the
    entire test. `conftest.no_live_clients` already blocks the real client, so
    this is not what stops a live call; it is what makes the saving measurable.
    """
    calls = []

    async def fake_check(image_bytes, mime_type="image/jpeg", settings=None):
        calls.append(mime_type)
        return _result(selfie_framing="selfie")

    monkeypatch.setattr("app.core.intake_reuse.check_intake", fake_check)
    return calls


# --- a stored row, read back as the verdict it was written from ----------------


def test_a_stored_row_rebuilds_the_verdict_it_recorded():
    """The inverse of `intake_record.to_row`, round-tripped through a real row.

    Every part of the answer a person is shown has to survive: the verdict itself,
    the rule that fired, the sentence the catalogue holds for that rule, and the
    model's own answers -- including the two SMALLINT flags, which come back as
    real booleans and not as the 1 and 0 the column stores.

    Note that `intake_reject_selfies` is not touched here and does not need to
    be. The verdict is COPIED out of the stored column, never recomputed, so this
    test would pass with the selfie rule switched off -- which is the behaviour
    being pinned, not an accident of the default.
    """
    original = _result(selfie_framing="selfie")
    assert original.verdict == REUPLOAD, "the fixture has to actually be a refusal"

    row = intake_to_row(original, image_id="img-stored")
    back = stored_result(row)

    assert back is not None
    assert back.verdict == REUPLOAD
    assert back.reupload_required is True
    assert back.primary_reason == "selfie"
    assert [reason["rule"] for reason in back.reasons] == ["selfie"]
    assert back.reasons[0]["message"] == RULE_MESSAGES["selfie"]

    assert back.fields["selfie_framing"] == "selfie"
    assert back.fields["building_framing"] == "whole_building"
    assert back.fields["frame_has_content"] is True
    assert back.fields["shows_construction"] is True
    assert back.confidence == pytest.approx(0.9)
    assert back.quality["quality_status"] == "ok"
    assert back.quality["quality_blur"] == pytest.approx(812.5)
    assert back.model == "fake-intake"


def test_a_reused_verdict_reports_spending_nothing():
    """**The load-bearing zero.**

    A reused verdict that handed back the original's 1440 tokens would have every
    run that reads it double-count money nobody spent: the cost report, the
    budget ceiling that reserves and releases per image, and the per-image
    average that this project's decisions are argued from. The measured intake
    check is $0.000776 and a full ingest $0.002828, so a corpus re-ingested under
    a second set of links would appear to have cost twice what it did.

    `estimated=False` matters as much as the zero. `Usage.__add__` ORs that flag,
    so a zero marked `estimated=True` would silently downgrade a measured total
    to an estimate everywhere it was added in -- a genuine nothing, not a missing
    measurement.
    """
    row = intake_to_row(_result(selfie_framing="selfie"), image_id="img-zero")
    back = stored_result(row)

    assert back.stage == STAGE_REUSED, "not `model` -- no model call was made"
    assert back.usage.total_tokens == 0
    assert back.usage.vision_input_tokens == 0
    assert back.usage.cost_usd() == 0.0
    assert back.usage.estimated is False


def test_a_row_that_is_not_a_check_is_no_verdict_at_all():
    """None rather than a raise, for every shape this cannot speak for.

    The caller is the front door with a photograph in hand, and None is exactly
    the answer it needs -- "there is nothing stored to reuse, pay for the check"
    -- so a row from an older build, or a hand-written one, costs $0.000776 and
    not a failed upload.
    """
    assert stored_result(None) is None
    assert stored_result({}) is None
    assert stored_result({"image_id": "x", "status": "", "verdict": ""}) is None
    # A `reasons` column of a shape no split can be run over must not escape.
    assert stored_result({"status": "ok", "verdict": "accept", "reasons": 17}) is not None


# --- the guarantee: one model call per photograph, ever ------------------------


async def test_the_check_is_paid_for_once_per_photograph(intake_records, reuse_settings,
                                                         counted_check):
    """**The single most valuable assertion in this change.**

    Two arrivals of the same bytes, one model call. The row is written between
    them by hand because that is exactly what happens in production -- the door
    calls `check_intake_once` and then `_record_intake` writes the row it
    returned -- so this exercises the real sequence rather than a store
    pre-loaded into a shape the pipeline never produces.

    The second answer has to be the same verdict, and it has to say where it came
    from: `stage='reused'` reaches the vector's metadata through
    `IntakeResult.to_metadata()`, so a second arrival that claimed `model` would
    put a vector in the corpus asserting a call that never went out.
    """
    image = detailed_image()
    key = content_id(image)

    first, reused = await check_intake_once(
        image, "image/png", reuse_settings, store=intake_records
    )
    assert reused is False
    assert len(counted_check) == 1
    assert first.verdict == REUPLOAD

    # What the front door does next: one row in `image_intake`, append-only.
    assert intake_records.put(intake_to_row(first, image_id=key))

    second, reused_again = await check_intake_once(
        image, "image/png", reuse_settings, store=intake_records
    )
    assert len(counted_check) == 1, "the second arrival must not buy the check again"
    assert reused_again is True
    assert second.verdict == first.verdict
    assert second.reupload_required is True
    assert second.primary_reason == "selfie"
    assert second.stage == STAGE_REUSED
    assert second.usage.total_tokens == 0


async def test_a_failed_check_is_not_a_verdict(intake_records, reuse_settings,
                                               counted_check):
    """A transient 503 must not become this photograph's permanent answer.

    `image_intake` is append-only and nothing ever supersedes a row, so reusing
    an `error` row would freeze one outage into a non-verdict for that photograph
    for the life of the corpus -- and the shape of the whole pipeline is that a
    failed check lets the image through rather than refusing it, which means the
    error row is not even a decision to be preserved.
    """
    image = detailed_image()
    key = content_id(image)
    failed = IntakeResult(status="error", message="Gemini API returned 503")
    assert intake_records.put(intake_to_row(failed, image_id=key))

    stored = last_check(key, store=intake_records)
    assert stored is not None and stored["status"] == "error", "the row really is there"

    result, reused = await check_intake_once(
        image, "image/png", reuse_settings, store=intake_records
    )
    assert reused is False, "an error row is not a verdict to be reused"
    assert len(counted_check) == 1
    assert result.verdict == REUPLOAD


async def test_a_verdict_older_than_the_limit_is_bought_again(intake_records,
                                                              reuse_settings,
                                                              counted_check):
    """And zero means never expire, which is the default and the right one.

    The limit exists for one case: the question set changed. The rules have
    already been reworded once, and setting the age to the age of the current
    questionnaire is what re-buys the rows written against the old one, once each.
    An expiry nobody asked for silently re-buys the whole corpus at $0.000776 a
    photograph, so the shipped default has to be off -- and both halves are
    asserted against the same stored row, or the test would only prove that some
    setting had an effect.
    """
    image = detailed_image()
    key = content_id(image)
    assert intake_records.put(intake_to_row(
        _result(selfie_framing="selfie"),
        image_id=key,
        checked_at=datetime.now() - timedelta(days=40),
    ))

    expiring = reuse_settings.model_copy(update={"intake_reuse_max_age_days": 30})
    _result_a, reused = await check_intake_once(
        image, "image/png", expiring, store=intake_records
    )
    assert reused is False, "a verdict past the limit is not an answer to today's rules"
    assert len(counted_check) == 1

    _result_b, reused_again = await check_intake_once(
        image, "image/png", reuse_settings, store=intake_records
    )
    assert reused_again is True, "zero means never expire"
    assert len(counted_check) == 1


async def test_a_gate_that_is_switched_off_reuses_nothing(intake_records, reuse_settings,
                                                          counted_check):
    """The one behaviour a switch marked off must not have.

    With `INTAKE_ENABLED` false nothing is currently judging photographs, so
    handing back a stored `reupload` from when the gate was on would refuse an
    image on the authority of a check the deployment has withdrawn. The same goes
    for `INTAKE_REUSE_CHECKS` itself: turning reuse off has to mean the stored row
    is not consulted, or the switch is decoration.
    """
    image = detailed_image()
    key = content_id(image)
    assert intake_records.put(intake_to_row(_result(selfie_framing="selfie"), image_id=key))

    off = reuse_settings.model_copy(update={"intake_enabled": False})
    _answer, reused = await check_intake_once(image, "image/png", off, store=intake_records)
    assert reused is False
    assert len(counted_check) == 1

    no_reuse = reuse_settings.model_copy(update={"intake_reuse_checks": False})
    _again, reused_again = await check_intake_once(
        image, "image/png", no_reuse, store=intake_records
    )
    assert reused_again is False
    assert len(counted_check) == 2


# --- the release, found by the photograph rather than by the check -------------


def _refused_check(intake_records, image_id):
    """A refusal on record, and the `intake_id` an objection would be filed at."""
    key = intake_records.put(intake_to_row(
        _result(selfie_framing="selfie"), image_id=image_id
    ))
    assert key, "the refusal has to be stored for the join to have two sides"
    return key


def test_a_released_objection_is_found_by_the_photograph(intake_records, challenges,
                                                         reuse_settings, monkeypatch):
    """The join `released_for` exists to be.

    Keyed by `image_id` and not by `intake_id`, deliberately: `intake_id` is a
    hash of (image_id, checked_at, source_url), so it differs for every arrival of
    the same photograph and a caller holding bytes has none of the three. The
    question being asked is about a photograph; the objection was filed against a
    check; the join is the whole function.

    The store is patched in rather than resolved, because `released_for` reaches
    the singleton -- which on a working checkout points at the LIVE database, and
    this test writes rows.
    """
    monkeypatch.setattr(
        "app.core.intake_reuse.get_intake_challenge_store", lambda: challenges
    )
    intake_id = _refused_check(intake_records, "img-released")
    challenges.put({
        "intake_id": intake_id,
        "challenged": True,
        "challenger": "a field executive",
        "reason": "Foundation stage. There is no whole building yet to be whole.",
    })

    assert released_for("img-released", reuse_settings) is None, (
        "an objection on its own releases nothing -- filing and releasing are "
        "two decisions"
    )

    assert challenges.release(intake_id) is not None
    found = released_for("img-released", reuse_settings)
    assert found is not None
    assert found["released"] is True
    assert found["released_at"]
    assert found["intake_id"] == intake_id
    assert "Foundation stage" in found["reason"]


def test_the_verdict_behind_a_release_is_still_the_refusal(intake_records, challenges,
                                                           reuse_settings, monkeypatch):
    """The release does not touch the finding, and this is what checks it.

    The refusal is the evidence a re-fit reads. A release that had edited it would
    leave the log a record of what people wanted rather than of what the pipeline
    did, and the disputed refusals -- the only list the policy rules can be
    corrected against -- would be exactly the rows that had been erased.
    """
    monkeypatch.setattr(
        "app.core.intake_reuse.get_intake_challenge_store", lambda: challenges
    )
    intake_id = _refused_check(intake_records, "img-untouched")
    challenges.put({"intake_id": intake_id, "challenged": True, "reason": "the machine is wrong"})
    challenges.release(intake_id)

    assert released_for("img-untouched", reuse_settings) is not None
    row = intake_records.get(intake_id)
    assert row["verdict"] == REUPLOAD
    assert row["reupload_required"] == 1
    assert row["primary_reason"] == "selfie"


def test_a_release_nobody_is_honouring_answers_nothing(intake_records, challenges,
                                                       reuse_settings, monkeypatch):
    """`INTAKE_CHALLENGE_RELEASES` off, and every other kind of nothing.

    Four different absences come back as the same None -- the switch off, no such
    photograph, an objection filed but not released, a database that could not be
    read -- and the caller neither can nor needs to tell them apart. All four
    mean "this photograph is not through the door", which is the only thing the
    front door does with the answer.
    """
    monkeypatch.setattr(
        "app.core.intake_reuse.get_intake_challenge_store", lambda: challenges
    )
    intake_id = _refused_check(intake_records, "img-switched-off")
    challenges.put({"intake_id": intake_id, "challenged": True, "reason": "objecting"})
    challenges.release(intake_id)

    off = reuse_settings.model_copy(update={"intake_challenge_releases": False})
    assert released_for("img-switched-off", off) is None
    assert released_for("", reuse_settings) is None
    assert released_for("img-never-submitted", reuse_settings) is None
