"""The auto watcher, over fakes.

No visit database, no S3, no model. What is worth pinning down here is not that
the pipeline works -- `tests/test_area.py` and `tests/test_comparison_api.py`
already do that -- but the handful of decisions that are *only* the watcher's,
and every one of them is about money or about not losing a finding:

  * the circle is centred on the upload's own fix, not the dealer's median;
  * the watermark advances only past an upload that was accounted for;
  * a poll that fails does not advance it at all;
  * an upload with no fix is a recorded `no_circle`, not a silent skip;
  * **one `generateContent` per upload, however many candidates there are** --
    it used to be one per neighbour, and that is where the money went;
  * only the candidate the model named is `decided_by: judgement`; the rest keep
    the band their own cosine reached, for nothing;
  * the ceiling refuses the verdict and says so.
"""
import asyncio

import pytest

from app.config import Settings
from app.core.auto_watch import AutoWatcher
from app.core.comparison import Comparison
from app.core.dealer_area import AreaCandidate, AreaReport
from app.core.visit_db import VisitDetail


def upload(dh_id, url="s3://new.jpg", lat=22.5726, lon=88.3639, dealer="D1"):
    return VisitDetail(
        source_url=url,
        visit_date="2026-08-24",
        entry_timestamp="2026-08-24 10:00:00",
        latitude=lat,
        longitude=lon,
        dealer_id=dealer,
        post_user="U1",
        location="Kolkata",
        dh_id=dh_id,
    )


def candidate(url, distance=50.0, image_id=None, score=0.8, reference=False):
    found = AreaCandidate(
        visit=VisitDetail(source_url=url, latitude=22.5, longitude=88.3, dealer_id="D2"),
        distance_m=distance,
        image_id=image_id or f"img-{url[-6:]}",
        score=score,
        is_reference=reference,
    )
    return found


class FakeJudgement:
    """What `judge_upload` hands back, as much of it as the watcher reads.

    ONE of these per upload now, not one per neighbour. `candidate` is which of
    them it named -- the only pair that gets `decided_by: judgement`.
    """

    def __init__(self, fraud="no_evidence", answered=True, stage="foundation", candidate=1):
        self.answered = answered
        self.unavailable = ""
        self.fraud = fraud
        # What the model called the pair. `apply_judgement` reads it to overwrite
        # the band's verdict -- see app/core/comparison.py.
        self.pair = "same_place"
        self.model = "fake-judge"
        self.cost_usd = 0.0027
        self.elapsed_ms = 12.0
        self.truncated = False
        self.gaps = []
        self.images_sent = 0
        self.neighbours_read = 2
        self.candidate = candidate
        self.dropped_unread = 0
        self.by_identity = False
        self.fields = {"stage": stage, "fraud": fraud}
        from app.core.costing import Usage

        self.usage = Usage(vision_input_tokens=8600, vision_output_tokens=60)

    @property
    def flagged(self):
        return self.fraud in ("fraud", "suspected")

    def get(self, name, default=None):
        return self.fields.get(name, default)


def picked(url, index, image_id=None, similarity=0.93, buckets=("nearest_place",)):
    from app.core.candidates import Candidate

    return Candidate(
        index=index,
        source_url=url,
        image_id=image_id or f"img-{url[-6:]}",
        buckets=list(buckets),
        similarity=similarity,
        distance_m=40.0 * index,
        days_apart=index,
        same_dealer=False,
        visit_date="2026-08-20",
        dealer_id="D2",
        fields={"image_usable": True, "primary_subject": "shop_exterior"},
    )


@pytest.fixture
def watcher(monkeypatch):
    """A watcher whose every collaborator is a fake, and a place to see them.

    `seen` records what each step was asked, which is what most of these tests
    assert on: the watcher's job is to call the existing pipeline with the right
    arguments, so the arguments are the behaviour.
    """
    import app.core.auto_watch as module
    from app.core.candidates import Candidate, CandidateSet

    seen = {
        "plans": [], "compared": [], "judged": 0, "saved": [], "recorded": [],
        "embedded": [], "gathered": [],
    }

    settings = Settings(
        auto_watcher_radius_m=300.0,
        auto_watcher_poll_interval_s=0.01,
        auto_watcher_max_neighbours=15,
        auto_watcher_max_cost_per_upload=1.0,
        auto_watcher_judge=True,
    )

    def fake_plan(dealer_id, radius, top_k, **kwargs):
        seen["plans"].append({"dealer_id": dealer_id, "radius": radius, **kwargs})
        report = AreaReport(dealer_id=dealer_id, radius_m=radius, top_k=top_k)
        report.in_radius = 3
        report.scored = 3
        report.reference_image_id = "img-new.jpg"
        report.matches = [
            candidate("s3://new.jpg", 0.0, reference=True),
            candidate("s3://a.jpg", 40.0),
            candidate("s3://b.jpg", 90.0),
        ]
        report.candidates = list(report.matches)
        return report

    def fake_gather(link, image_id, **kwargs):
        seen["gathered"].append({"link": link, "image_id": image_id, **kwargs})
        return CandidateSet(
            upload=Candidate(
                index=0, source_url=link, image_id=image_id or "",
                visit_date="2026-08-24", dealer_id="D1",
                fields={"image_usable": True},
            ),
            candidates=[picked("s3://a.jpg", 1), picked("s3://b.jpg", 2)],
        )

    def fake_compare(left, right, dealer_id=None, **kwargs):
        seen["compared"].append((left, right))
        return Comparison(
            left_url=left, right_url=right, similarity=0.93, verdict="same_place",
            band="same_place", dealer_id=dealer_id, compared_at="2026-08-24 10:00:00",
        )

    async def fake_judge(found, **kwargs):
        seen["judged"] += 1
        return FakeJudgement()

    def fake_save(result, reviewer=None, note=None):
        seen["saved"].append((result.left_url, result.right_url, reviewer))
        return {}

    class FakeStore:
        def put(self, record):
            seen["recorded"].append(record)
            return record

    monkeypatch.setattr(module, "plan_area", fake_plan)
    monkeypatch.setattr(module, "score_candidates", lambda report: report)
    monkeypatch.setattr(module, "rank_area", lambda report: report)
    monkeypatch.setattr(module, "gather", fake_gather)
    monkeypatch.setattr(module, "compare_pair", fake_compare)
    monkeypatch.setattr(module, "judge_upload", fake_judge)
    monkeypatch.setattr(module, "judge_enabled", lambda s=None: True)
    monkeypatch.setattr(module, "save_comparison", fake_save)
    monkeypatch.setattr(module, "record_db_enabled", lambda s=None: True)
    monkeypatch.setattr(module, "get_auto_run_store", lambda: FakeStore())
    monkeypatch.setattr(module, "worst_case_cost", lambda s=None, candidates=1: 0.0027)

    watcher = AutoWatcher(settings=settings)
    watcher._radius = 300.0
    return watcher, seen


# --- the circle -----------------------------------------------------------------


async def test_the_circle_is_centred_on_the_uploads_own_fix(watcher):
    """Not the dealer's median, and this is the whole reason the watcher passes
    coordinates at all. A visit logged 30 km from where this dealer usually works
    is exactly the one worth looking at, and the median would draw the circle
    around the usual place instead."""
    watch, seen = watcher
    await watch._handle(upload(101, lat=19.0760, lon=72.8777))

    plan = seen["plans"][0]
    assert plan["latitude"] == 19.0760
    assert plan["longitude"] == 72.8777
    assert plan["radius"] == 300.0
    # The upload itself is the reference: everything else is scored against the
    # photograph that just arrived.
    assert plan["reference_url"] == "s3://new.jpg"
    # And it must be allowed to plan an ingest, or a circle the corpus has never
    # seen is a refusal instead of a job.
    assert plan["allow_embed"] is True


async def test_the_upload_is_not_compared_with_itself(watcher):
    """It is the reference, found again inside its own circle. Comparing it with
    itself would score 1.0 and report the same photograph as a duplicate of
    itself on every single upload."""
    watch, seen = watcher
    await watch._handle(upload(102))

    pairs = seen["compared"]
    assert ("s3://new.jpg", "s3://new.jpg") not in pairs
    assert pairs == [("s3://new.jpg", "s3://a.jpg"), ("s3://new.jpg", "s3://b.jpg")]


async def test_a_visit_with_no_fix_is_recorded_rather_than_skipped(watcher):
    """There is genuinely no circle to draw, and that is not a failure -- but it
    has to leave a row, or an upload nobody could check is indistinguishable from
    one that was never seen."""
    watch, seen = watcher
    await watch._handle(upload(103, lat=None, lon=None))

    assert seen["plans"] == []
    assert seen["compared"] == []
    row = seen["recorded"][0]
    assert row["status"] == "no_circle"
    assert row["dh_id"] == 103
    assert "without a GPS fix" in row["message"]


async def test_the_verdicts_are_saved_as_the_watchers_own(watcher):
    """`reviewer` is `auto`, so a verdict nobody has looked at is distinguishable
    from one somebody signed off."""
    watch, seen = watcher
    await watch._handle(upload(104))

    assert [r for _, _, r in seen["saved"]] == ["auto", "auto"]


async def test_a_flagged_upload_is_counted_and_summarised(watcher, monkeypatch):
    """One verdict per upload, so one flag per upload -- not one per neighbour.

    The finding is copied onto the upload's row so a worklist can be ordered
    without reading every verdict of every upload back first.
    """
    import app.core.auto_watch as module

    async def flagged_judge(found, **kwargs):
        return FakeJudgement(fraud="fraud")

    monkeypatch.setattr(module, "judge_upload", flagged_judge)
    watch, seen = watcher
    await watch._handle(upload(105))

    row = seen["recorded"][0]
    assert row["flagged"] == 1
    assert row["judged"] == 1
    assert row["worst_fraud"] == "fraud"
    assert row["worst_verdict"] == "same_place"
    assert row["stage"] == "foundation"
    assert row["status"] == "done"


async def test_only_the_named_candidate_is_decided_by_the_model(watcher, monkeypatch):
    """One verdict covers the list; it lands on the pair the model pointed at.

    Every other pair keeps the band its own cosine reached, which is what this
    screen showed before layer three existed and costs nothing. A blank there --
    or last press's verdict -- would both be worse than the band.
    """
    import app.core.auto_watch as module

    decided = {}

    def capture(result, reviewer=None, note=None):
        decided[result.right_url] = result.decided_by
        return {}

    monkeypatch.setattr(module, "save_comparison", capture)
    watch, seen = watcher

    await watch._handle(upload(105))

    # The fake names candidate 1, which is s3://a.jpg.
    assert decided["s3://a.jpg"] == "judgement"
    assert decided["s3://b.jpg"] == "thresholds"


async def test_no_evidence_is_not_counted_as_flagged(watcher):
    """`no_evidence` means nothing in front of the model said fraud, which is not
    a finding that the visit was genuine -- and emphatically not a flag."""
    watch, seen = watcher
    await watch._handle(upload(106))

    row = seen["recorded"][0]
    assert row["flagged"] == 0
    assert row["worst_fraud"] == "no_evidence"


# --- the ceilings ----------------------------------------------------------------


async def test_one_call_however_many_candidates(watcher, monkeypatch):
    """The whole point of the rebuild: one `generateContent` per upload.

    A circle in a dense market can hold thousands. It used to be one call per
    neighbour -- fifteen an upload at the cap, each re-sending both photographs
    and the upload's own questionnaire -- and this is the assertion that stops
    that coming back.
    """
    import app.core.auto_watch as module
    from app.core.candidates import Candidate, CandidateSet

    def crowded(link, image_id, **kwargs):
        return CandidateSet(
            upload=Candidate(index=0, source_url=link, image_id=image_id or "",
                             fields={"image_usable": True}),
            candidates=[picked(f"s3://n{i}.jpg", i) for i in range(1, 26)],
        )

    monkeypatch.setattr(module, "gather", crowded)
    watch, seen = watcher

    await watch._handle(upload(107))

    assert len(seen["compared"]) == 25, "every pair still gets its free cosine"
    assert seen["judged"] == 1, "and exactly one of them is paid for"
    row = seen["recorded"][0]
    assert row["compared"] == 25
    assert row["candidates"] == 25


async def test_the_cost_ceiling_refuses_the_verdict_and_says_so(watcher, monkeypatch):
    """The ceiling is checked BEFORE the call, because a request in flight cannot
    be recalled. The comparisons still happen -- they cost nothing -- and the row
    says the ceiling refused it rather than reporting a clean run."""
    import app.core.auto_watch as module

    monkeypatch.setattr(module, "worst_case_cost", lambda s=None, candidates=1: 0.05)
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_max_cost_per_upload": 0.003}
    )

    await watch._handle(upload(108))

    assert seen["judged"] == 0
    row = seen["recorded"][0]
    assert row["status"] == "stopped"
    assert row["compared"] == 2, "the free half of the work still ran"
    assert row["cost_usd"] == 0.0
    assert "ceiling" in row["message"]


async def test_with_the_judge_off_nothing_is_spent(watcher, monkeypatch):
    """The three fixed bars still decide, the verdicts are still saved, and no
    `generateContent` is made -- the same shape `judge=false` gives one press of
    the manual screen."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_judge": False})

    await watch._handle(upload(109))

    assert seen["judged"] == 0
    assert len(seen["saved"]) == 2
    row = seen["recorded"][0]
    assert row["judged"] == 0
    assert row["cost_usd"] == 0.0


async def test_the_embed_allowance_bounds_how_long_one_upload_can_take(watcher, monkeypatch):
    """A bound on *time*, which the cost ceiling is not.

    Filling a circle runs one image at a time and each is an S3 download plus a
    vision probe that retries when it truncates -- tens of seconds each. The
    dollar ceiling admits dozens of those, which is half an hour on one upload,
    and a watcher that spends half an hour on its first photograph has stopped
    being a watcher.
    """
    import app.core.auto_watch as module

    embedded = {}

    async def fake_embed(report, max_cost, concurrency=1, budget=None):
        embedded["attempted"] = list(report.missing_links)
        report.embedded = len(report.missing_links)

    def circle_with_missing(dealer_id, radius, top_k, **kwargs):
        report = AreaReport(dealer_id=dealer_id, radius_m=radius, top_k=top_k)
        report.in_radius = 40
        report.scored = 0
        report.missing_links = [f"s3://m{i}.jpg" for i in range(40)]
        report.matches = [candidate("s3://new.jpg", 0.0, reference=True)]
        return report

    monkeypatch.setattr(module, "plan_area", circle_with_missing)
    monkeypatch.setitem(__import__("sys").modules, "app.core.area_embed",
                        type("m", (), {"embed_missing": fake_embed}))
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_max_embeds": 6})

    await watch._handle(upload(120))

    # Only the allowance was attempted...
    assert len(embedded["attempted"]) == 6
    # ...and the rest is reported rather than quietly dropped, so a reviewer can
    # see there is more of this circle the corpus still has not read.
    row = seen["recorded"][0]
    assert row["embed_skipped"] == 34


async def test_the_step_is_on_the_status_while_one_upload_runs(watcher):
    """The screen can only see what the status says.

    One upload is minutes of work, and with a single "upload 14035172" for all
    of it the counters sit still long enough to read as a hang -- which is
    exactly what a stuck watcher looks like too.
    """
    watch, seen = watcher
    said = []

    original = watch._say
    watch._say = lambda visit, step: (said.append(step), original(visit, step))[1]

    await watch._handle(upload(121))

    assert any("nearby" in step for step in said)
    # It names the four steps of an upload, not just "working".
    assert any("picking" in step for step in said)
    assert any("verdict" in step for step in said)


async def test_a_flag_reaches_the_counter_before_the_rows_are_saved(watcher, monkeypatch):
    """A flag is the one thing somebody is watching for.

    One verdict per upload now, so the race this guards is a shorter one -- but
    it is the same race: saving twenty-five comparison rows is a round trip each,
    and holding the flag back behind them is the difference between noticing now
    and noticing when the upload ends.
    """
    import app.core.auto_watch as module

    at_save = []

    async def flagging_judge(found, **kwargs):
        return FakeJudgement(fraud="fraud")

    def watching_save(result, reviewer=None, note=None):
        at_save.append(watch.state.flagged)
        return {}

    monkeypatch.setattr(module, "judge_upload", flagging_judge)
    monkeypatch.setattr(module, "save_comparison", watching_save)
    watch, seen = watcher

    await watch._handle(upload(122))

    # Both saves saw the flag already counted.
    assert at_save == [1, 1]
    # And settling the row does not count it a second time.
    assert watch.state.flagged == 1


# --- the loop and its watermark ---------------------------------------------------


class FakeVisitDb:
    """`new_since` over a fixed list, and a poll that can be made to fail."""

    def __init__(self, rows, fail_first=False):
        self.rows = rows
        self.fail_first = fail_first
        self.polls = 0

    def latest_dh_id(self):
        return 100

    def newest_upload(self):
        """Where the source itself has got to, so an empty poll is legible.

        The highest id it holds, and when it arrived -- which is what lets the
        status say "the CRM has filed nothing since Tuesday" rather than leaving
        a working watcher looking stuck.
        """
        if not self.rows:
            return 100, "2026-08-24 06:00:00"
        newest = max(self.rows, key=lambda row: row.dh_id)
        return newest.dh_id, newest.entry_timestamp

    def dh_id_back(self, uploads):
        return 0

    def new_since(self, dh_id, limit=500):
        self.polls += 1
        if self.fail_first and self.polls == 1:
            from app.core.visit_db import VisitDatabaseError

            raise VisitDatabaseError("the database went away")
        return [row for row in self.rows if row.dh_id > dh_id][:limit]


async def _run_briefly(watch, monkeypatch, db):
    import app.core.auto_watch as module

    monkeypatch.setattr(module, "get_visit_db", lambda: db)
    watch.state.watermark = 100
    watch.state.running = True
    task = asyncio.create_task(watch._loop())
    # Long enough for a couple of polls at the 0.01s interval in the fixture.
    await asyncio.sleep(0.12)
    watch._stopping = True
    await asyncio.wait_for(task, timeout=5)


async def test_the_watermark_advances_past_each_accounted_upload(watcher, monkeypatch):
    """Only after the row is written. A crash between the two re-does one upload,
    which is a duplicate row replaced; advancing first would skip it silently,
    which is a finding lost."""
    watch, seen = watcher
    db = FakeVisitDb([upload(101), upload(102), upload(103)])

    await _run_briefly(watch, monkeypatch, db)

    assert watch.state.watermark == 103
    assert [row["dh_id"] for row in seen["recorded"]] == [101, 102, 103]


async def test_a_failed_poll_leaves_the_watermark_alone(watcher, monkeypatch):
    """The CRM's database goes away and comes back. The next poll must pick up
    exactly what the failed one missed, so nothing may move."""
    watch, seen = watcher
    db = FakeVisitDb([upload(101)], fail_first=True)

    await _run_briefly(watch, monkeypatch, db)

    assert db.polls >= 2
    # The failed poll did not advance it; the successful one did.
    assert watch.state.watermark == 101
    assert [row["dh_id"] for row in seen["recorded"]] == [101]


async def test_an_upload_that_raises_is_recorded_as_failed(watcher, monkeypatch):
    """Never lost. A row saying `failed` is the only thing that distinguishes an
    upload the watcher choked on from one it never saw."""
    import app.core.auto_watch as module

    def explode(*args, **kwargs):
        raise RuntimeError("the circle blew up")

    monkeypatch.setattr(module, "plan_area", explode)
    watch, seen = watcher

    await watch._handle(upload(110))

    row = seen["recorded"][0]
    assert row["status"] == "failed"
    assert "the circle blew up" in row["error"]
    assert watch.state.failed == 1


# --- the endpoints ----------------------------------------------------------------


def test_the_status_is_free_and_says_the_price(client):
    """It reads process state and settings and touches nothing, so a screen can
    poll it -- and it carries the ceilings, because "running" without them is
    half of what a person needs to decide whether to leave it on."""
    body = client.get("/api/v1/auto/status").json()

    assert body["running"] is False
    assert body["max_cost_per_upload"] > 0
    assert body["max_neighbours"] > 0
    assert body["radius_m"] == 300.0
    # Off in the suite, so the watcher would run the fixed bars only.
    assert body["judging"] is False


def test_stopping_a_watcher_that_never_started_is_not_an_error(client):
    body = client.post("/api/v1/auto/stop").json()
    assert body["running"] is False
    assert "not watching" in body["message"].lower()


def test_starting_without_a_visit_database_says_so(client, monkeypatch):
    """A stated reason rather than a 500: DB_HOST is something to go and set."""
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "db_host", "")

    response = client.post("/api/v1/auto/start")
    assert response.status_code == 400
    assert "DB_HOST" in response.json()["detail"]
