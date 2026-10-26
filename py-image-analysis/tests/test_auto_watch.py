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
from app.core.auto_watch import AutoWatcher, with_candidate_caps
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
    import app.core.ingest_worker as circle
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
        # Both off, so every test above this line means what it meant before the
        # account filter existed. The tests that are ABOUT the filter turn them on
        # themselves -- see the last section of this file.
        #
        # BOTH, because the watcher override of 0 now means "fall back to the
        # service-wide ACCOUNT_TYPE_ID", which defaults to 10 -- so leaving the
        # global set would switch the filter back on for every test here.
        auto_watcher_account_type_id=0,
        account_type_id=0,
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

    # The circle lives in `ingest_worker.look_nearby` now, shared with the
    # verdict step, so its three collaborators are patched where it reads them.
    monkeypatch.setattr(circle, "plan_area", fake_plan)
    monkeypatch.setattr(circle, "score_candidates", lambda report: report)
    monkeypatch.setattr(circle, "rank_area", lambda report: report)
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

    monkeypatch.setattr("app.core.ingest_worker.plan_area", circle_with_missing)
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
    keyed = []

    original = watch._say

    def saying(visit, step, **kwargs):
        said.append(step)
        keyed.append(kwargs.get("key", ""))
        return original(visit, step, **kwargs)

    watch._say = saying

    await watch._handle(upload(121))

    assert any("nearby" in step for step in said)
    # It names the four steps of an upload, not just "working".
    assert any("picking" in step for step in said)
    assert any("verdict" in step for step in said)
    # And each of them also under the fixed key the screen's bar reads, which is
    # the half of this that survives somebody rewording the sentence.
    assert keyed == ["circle", "picking", "comparing", "judging"]


async def test_the_share_of_one_upload_never_overstates_what_is_done(watcher):
    """The per-upload bar is a floor, not an estimate.

    Two properties, and both are about not lying: a step with nothing to count
    holds at its own start rather than creeping, and a step that counts moves
    only as its units land. Between uploads there is no share at all -- an
    upload that has finished must not leave its bar full over the next one.
    """
    watch, _ = watcher
    state = watch.state

    assert state.step_share is None, "nothing in flight, so nothing to draw"

    visit = upload(122)
    watch._say(visit, "looking at what is filed nearby", key="circle")
    assert state.step_share == 0.0, "an indivisible wait holds at its own start"

    watch._say(visit, "comparing 4 nearby", key="comparing", total=4)
    at_start = state.step_share
    state.step_done = 2
    assert state.step_share > at_start
    assert state.step_share < 1.0, "the verdict is still ahead of it"

    watch._idle()
    assert state.step_share is None


async def test_the_embed_count_is_read_off_the_report_as_it_fills(watcher, monkeypatch):
    """The one step long enough to need a count reports it while it runs.

    `embed_missing` increments the report as each image lands and the status
    handler runs on the same event loop, so the count is read there rather than
    pushed through a callback. This is the assertion that the wiring is real:
    a snapshot taken mid-ingest sees part of the work, not none of it.
    """
    import app.core.auto_watch as module

    seen_mid = {}

    async def fake_embed(report, max_cost, concurrency=1, budget=None):
        report.embedded = 2
        report.embed_failed = 1
        seen_mid.update(watch.state.snapshot())

    def circle_with_missing(dealer_id, radius, top_k, **kwargs):
        report = AreaReport(dealer_id=dealer_id, radius_m=radius, top_k=top_k)
        report.in_radius = 8
        report.missing_links = [f"s3://m{i}.jpg" for i in range(4)]
        report.matches = [candidate("s3://new.jpg", 0.0, reference=True)]
        return report

    monkeypatch.setattr("app.core.ingest_worker.plan_area", circle_with_missing)
    monkeypatch.setitem(__import__("sys").modules, "app.core.area_embed",
                        type("m", (), {"embed_missing": fake_embed}))
    watch, _ = watcher

    await watch._handle(upload(123))

    assert seen_mid["step"] == "adding"
    assert seen_mid["step_total"] == 4
    # Two ingested and one that could not be read: three of the four are behind
    # it either way, which is what the count says.
    assert seen_mid["step_done"] == 3
    assert 0 < seen_mid["step_share"] < 1
    # And the finished upload leaves nothing for the next one to inherit.
    assert watch.state.step_share is None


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
    # Wait for the observable outcome, not a 120 ms scheduling assumption.
    # The machine may also be running a corpus fill while this suite runs.
    target = max((row.dh_id for row in db.rows), default=100)
    try:
        async with asyncio.timeout(5):
            while not task.done() and watch.state.watermark < target:
                await asyncio.sleep(0.01)
    finally:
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


async def test_a_failed_freshness_read_is_remembered_like_a_successful_one(watcher, monkeypatch):
    """The visit database is unreachable and the watcher is stopped.

    `refresh_source` is what every poll of the status runs, and the rail light
    polls from every open tab. A failure used to be the one outcome the cache
    forgot, so each poll retried the connect and held an executor thread for
    the whole DB_CONNECT_TIMEOUT -- a stopped watcher turning a dead MySQL into
    a dead service. One attempt per `max_age_s`, whatever the attempt returned.
    """
    import app.core.auto_watch as module
    from app.core.visit_db import VisitDatabaseError

    watch, _ = watcher

    class DeadVisitDb(FakeVisitDb):
        def __init__(self):
            super().__init__([])
            self.asked = 0

        def newest_upload(self):
            self.asked += 1
            raise VisitDatabaseError("connect timed out")

    db = DeadVisitDb()
    monkeypatch.setattr(module, "get_visit_db", lambda: db)

    for _ in range(3):
        await watch.refresh_source(max_age_s=30.0)

    assert db.asked == 1
    assert watch.state.source_newest_at is None  # swallowed, as before

    # The outage is remembered, not permanent: past the age it is asked again.
    await watch.refresh_source(max_age_s=0.0)
    assert db.asked == 2


async def test_a_batch_is_followed_at_once_and_only_an_empty_poll_waits(watcher, monkeypatch):
    """Twelve uploads, read ten at a time, with a five-second interval.

    The interval is for a table with nothing new. It used to be slept after
    every poll, so a burst was paced by the clock rather than by the pipeline:
    ten uploads, five seconds, ten more. Here the second page follows the first
    without a wait, and the clock starts only on the poll that found nothing.
    """
    import app.core.auto_watch as module

    watch, _ = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_batch": 10, "auto_watcher_poll_interval_s": 5.0}
    )
    db = FakeVisitDb([upload(101 + i) for i in range(12)])
    monkeypatch.setattr(module, "get_visit_db", lambda: db)
    watch.state.watermark = 100
    watch.state.running = True

    task = asyncio.create_task(watch._loop())
    # A fraction of ONE interval: had either page been followed by the wait,
    # the watermark could not have got past 110.
    await asyncio.sleep(0.3)

    assert db.polls == 3  # ten, two, and the empty one that started the clock
    assert watch.state.watermark == 112
    assert watch.state.doing == "idle"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_an_upload_that_raises_is_recorded_as_failed(watcher, monkeypatch):
    """Never lost. A row saying `failed` is the only thing that distinguishes an
    upload the watcher choked on from one it never saw."""
    import app.core.auto_watch as module

    def explode(*args, **kwargs):
        raise RuntimeError("the circle blew up")

    monkeypatch.setattr("app.core.ingest_worker.plan_area", explode)
    watch, seen = watcher

    await watch._handle(upload(110))

    row = seen["recorded"][0]
    assert row["status"] == "failed"
    assert "the circle blew up" in row["error"]
    assert watch.state.failed == 1


async def test_a_circle_read_error_is_still_recorded_as_no_circle(watcher, monkeypatch):
    """`AreaReadError` is an `AreaSearchError`, so the watcher's own handling holds."""
    from app.core.dealer_area import AreaReadError

    def unreadable(*args, **kwargs):
        raise AreaReadError("CRM down")

    monkeypatch.setattr("app.core.ingest_worker.plan_area", unreadable)
    watch, seen = watcher

    await watch._handle(upload(111))

    assert seen["recorded"][0]["status"] == "no_circle"


# --- the endpoints ----------------------------------------------------------------


class _IdleSwitches:
    def state(self, step):
        return {"enabled": False, "source": "unset", "cap_inr": None}

    def peek(self, step):
        return self.state(step)


class _EmptyJobs:
    def summary(self, step):
        return {"waiting": 0, "running": 0, "failed": 0, "oldest_queued_at": None, "current": None}

    def spent_since(self, step, since):
        return 0.0


@pytest.fixture
def quiet_queues(monkeypatch):
    """`/auto/status` is read off the queues; give it all-off switches and empty queues
    so a route test touches neither config-manager nor the record database."""
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_queue_switches", lambda: _IdleSwitches())
    monkeypatch.setattr("app.api.v1.endpoints.queues.get_job_store", lambda: _EmptyJobs())


def test_the_status_is_free_and_says_the_price(client, quiet_queues):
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


def _account_kinds_thread():
    import threading

    return [one for one in threading.enumerate() if one.name == "account-kinds"]


def test_the_account_kind_label_never_waits_for_the_visit_database(monkeypatch):
    """The visit database is unreachable and a screen is polling the status.

    `_kind_title` is built into every `current_status`, inside `async def`
    routes, and it used to open the connection itself: with a dead MySQL each
    poll held the event loop for the whole DB_CONNECT_TIMEOUT, and `/v1/health`
    went unanswered with it -- three of those in a row and the load balancer
    replaces the task. The read is on a thread of its own now. Three polls land
    while the connect is still hanging: all three are answered, without the
    label, and only the first of them started a connect.
    """
    import threading
    from types import SimpleNamespace

    import app.api.v1.endpoints.auto as module
    from app.core.visit_db import VisitDatabaseError

    entered = threading.Event()
    release = threading.Event()
    asked = []

    class DeadVisitDb:
        def dealer_types(self):
            asked.append(threading.current_thread().name)
            entered.set()
            release.wait(5)
            raise VisitDatabaseError("connect timed out")

    monkeypatch.setattr(module, "get_visit_db", lambda: DeadVisitDb())
    monkeypatch.setattr(module, "get_watcher", lambda: SimpleNamespace(_account_kind=lambda: 10))
    monkeypatch.setattr(module, "_KIND_TITLES", None)
    monkeypatch.setattr(module, "_KIND_TITLES_ASKED_AT", None)

    try:
        titles = [module._kind_title(None) for _ in range(3)]
        assert entered.wait(5)
        # Answered while the connect was still hanging, and not from this thread.
        assert titles == [None, None, None]
        assert asked == ["account-kinds"]
    finally:
        release.set()
    for one in _account_kinds_thread():
        one.join(5)

    # The outage is remembered, not permanent: past the wait it is asked again.
    monkeypatch.setattr(module, "KIND_TITLES_RETRY_S", 0.0)
    assert module._kind_title(None) is None
    for one in _account_kinds_thread():
        one.join(5)
    assert len(asked) == 2


def test_the_account_kind_label_is_on_the_poll_after_the_read(monkeypatch):
    """A reachable visit database: the first status goes out without the label
    rather than wait for it, and the next one -- two or three seconds later on a
    screen -- carries it. Read once; nothing is asked again after that."""
    from types import SimpleNamespace

    import app.api.v1.endpoints.auto as module

    asked = []

    class VisitDb:
        def dealer_types(self):
            asked.append(1)
            return [SimpleNamespace(account_type_id=10, account_title="IHB OWNER")]

    monkeypatch.setattr(module, "get_visit_db", lambda: VisitDb())
    monkeypatch.setattr(module, "get_watcher", lambda: SimpleNamespace(_account_kind=lambda: 10))
    monkeypatch.setattr(module, "_KIND_TITLES", None)
    monkeypatch.setattr(module, "_KIND_TITLES_ASKED_AT", None)

    assert module._kind_title(None) is None
    for one in _account_kinds_thread():
        one.join(5)

    assert module._kind_title(None) == "IHB OWNER"
    assert module._kind_title(None) == "IHB OWNER"
    assert len(asked) == 1


def test_stop_is_refused_and_points_at_the_switches(client):
    """The queues are switched in config-manager; /stop no longer stops a watcher."""
    response = client.post("/api/v1/auto/stop")
    assert response.status_code == 409
    assert "py-image-analysis.v1.queueIntakeEnabled" in response.json()["detail"]


def test_start_is_refused_whatever_it_is_sent(client):
    """It used to answer 400 for a missing DB_HOST; it now never starts the old watcher."""
    response = client.post("/api/v1/auto/start", data={"source": "decoy"})
    assert response.status_code == 409
    assert "config-manager" in response.json()["detail"]


# --- only one kind of account ------------------------------------------------------
#
# `AUTO_WATCHER_ACCOUNT_TYPE_ID` is the whole of it: 10 is IHB OWNER, one house
# going up, which is what this check is about. A mason works many sites and a
# dealer is a shop, and setting a shop counter against a house is not the
# comparison this service exists to make. It bounds three things, and each of the
# three is a separate way another kind's photographs could get in.


class KindedVisitDb(FakeVisitDb):
    """A visit table that also knows which accounts are of which kind."""

    def __init__(self, rows, allowed=(), fail_kind=False):
        super().__init__(rows)
        self.allowed = set(allowed)
        self.fail_kind = fail_kind
        self.asked = []

    def dealers_of_kind(self, dealer_ids, account_type_id):
        if self.fail_kind:
            from app.core.visit_db import VisitDatabaseError

            raise VisitDatabaseError("dealer_master went away")
        self.asked.append((sorted(set(dealer_ids)), account_type_id))
        return {d for d in dealer_ids if d in self.allowed}


async def test_an_upload_on_another_kind_of_account_is_not_processed(watcher, monkeypatch):
    """It is picked up, found to be a mason's, and sent straight past. Nothing is
    spent on it and no run row is written -- on a table where most accounts are
    another kind, a row each would bury the worklist."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_account_type_id": 10})
    db = KindedVisitDb([upload(201, dealer="IHB1"), upload(202, dealer="MASON1")],
                       allowed={"IHB1"})

    await _run_briefly(watch, monkeypatch, db)

    assert [row["dh_id"] for row in seen["recorded"]] == [201]
    assert watch.state.skipped == 1
    # And the watermark still advanced past the one that was skipped, or the
    # next poll would hand it back forever.
    assert watch.state.watermark == 202


async def test_the_filter_asks_once_for_the_whole_poll(watcher, monkeypatch):
    """One indexed lookup per poll, not one per upload. The watcher polls every
    few seconds against somebody else's production MySQL."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_account_type_id": 10})
    db = KindedVisitDb(
        [upload(n, dealer=f"D{n}") for n in (301, 302, 303)], allowed={"D301"}
    )

    await _run_briefly(watch, monkeypatch, db)

    # The first poll asked about all three at once.
    assert db.asked[0][0] == ["D301", "D302", "D303"]
    assert db.asked[0][1] == 10


async def test_a_lookup_that_fails_checks_everything_rather_than_nothing(watcher, monkeypatch):
    """`dealer_master` goes away and comes back. A filter that stopped the
    watcher on an outage would look exactly like a quiet table from outside, and
    checking a photograph that was not this check's business is the cheaper
    mistake."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_account_type_id": 10})
    db = KindedVisitDb([upload(401, dealer="ANY")], allowed=set(), fail_kind=True)

    await _run_briefly(watch, monkeypatch, db)

    assert [row["dh_id"] for row in seen["recorded"]] == [401]
    assert watch.state.skipped == 0


async def test_zero_means_every_kind(watcher, monkeypatch):
    """Both zero is every kind -- what this did before the rule existed.

    The watcher override alone being 0 is NOT off: it means "use the
    service-wide ACCOUNT_TYPE_ID", which is the next test.
    """
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_account_type_id": 0, "account_type_id": 0}
    )
    db = KindedVisitDb([upload(501, dealer="A"), upload(502, dealer="B")], allowed=set())

    await _run_briefly(watch, monkeypatch, db)

    assert [row["dh_id"] for row in seen["recorded"]] == [501, 502]
    assert db.asked == [], "no lookup is made when no filter is asked for"


async def test_the_circle_does_not_pay_for_another_kinds_neighbours(watcher, monkeypatch):
    """The one that saves money. Every link left in `missing_links` is an S3
    download, an embedding and a vision probe -- and a neighbour on a dealer's
    shop counter would be paid for and then dropped from the verdict anyway."""
    import app.core.auto_watch as module
    from app.core.visit_db import VisitDetail

    embedded = {}

    async def fake_embed(report, max_cost, concurrency=1, budget=None):
        embedded["attempted"] = list(report.missing_links)
        report.embedded = len(report.missing_links)

    def circle_with_missing(dealer_id, radius, top_k, **kwargs):
        report = AreaReport(dealer_id=dealer_id, radius_m=radius, top_k=top_k)
        report.in_radius = 4
        report.missing_links = ["s3://ihb1.jpg", "s3://shop.jpg", "s3://ihb2.jpg"]
        report.matches = [candidate("s3://new.jpg", 0.0, reference=True)]
        return report

    class CircleDb:
        def details_for_urls(self, urls):
            owners = {
                "s3://ihb1.jpg": "IHB1",
                "s3://shop.jpg": "SHOP1",
                "s3://ihb2.jpg": "IHB2",
            }
            return {
                link: VisitDetail(source_url=link, dealer_id=owners[link])
                for link in urls if link in owners
            }

        def dealers_of_kind(self, dealer_ids, account_type_id):
            return {d for d in dealer_ids if d.startswith("IHB")}

    monkeypatch.setattr("app.core.ingest_worker.plan_area", circle_with_missing)
    monkeypatch.setattr(module, "get_visit_db", lambda: CircleDb())
    monkeypatch.setitem(__import__("sys").modules, "app.core.area_embed",
                        type("m", (), {"embed_missing": fake_embed}))
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_account_type_id": 10, "auto_watcher_max_embeds": 10}
    )

    await watch._handle(upload(601))

    assert embedded["attempted"] == ["s3://ihb1.jpg", "s3://ihb2.jpg"]
    row = seen["recorded"][0]
    # Counted apart from `embed_skipped`, which is the ceiling refusing to pay.
    assert row["embed_wrong_kind"] == 1
    assert "not the kind this check looks at" in row["message"]


async def test_the_verdict_is_set_only_against_the_wanted_kind(watcher, monkeypatch):
    """The last of the three gates, and the only one that catches a neighbour the
    corpus already held -- those cost nothing to keep and would otherwise reach
    the model."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(update={"auto_watcher_account_type_id": 10})

    await watch._handle(upload(701))

    assert seen["gathered"], "the candidate gather still ran"
    assert seen["gathered"][0]["account_type_id"] == 10


async def test_the_watcher_falls_back_to_the_service_wide_rule(watcher, monkeypatch):
    """`AUTO_WATCHER_ACCOUNT_TYPE_ID` unset means "whatever the service reads",
    not "everything". The override exists only because the watcher had the
    setting first; a deployment that sets only ACCOUNT_TYPE_ID must still get a
    filtered watcher."""
    watch, seen = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_account_type_id": 0, "account_type_id": 10}
    )
    db = KindedVisitDb([upload(801, dealer="IHB1"), upload(802, dealer="MASON1")],
                       allowed={"IHB1"})

    await _run_briefly(watch, monkeypatch, db)

    assert watch._account_kind() == 10
    assert [row["dh_id"] for row in seen["recorded"]] == [801]
    assert watch.state.skipped == 1


async def test_the_watcher_override_wins_over_the_service_wide_rule(watcher, monkeypatch):
    """An install that deliberately pointed the watcher at another kind keeps
    doing so."""
    watch, _ = watcher
    watch.settings = watch.settings.model_copy(
        update={"auto_watcher_account_type_id": 4, "account_type_id": 10}
    )
    assert watch._account_kind() == 4


# ── The buckets a session is started with ────────────────────────────────────
#
# Editable per session rather than per deploy because the watcher is the one
# caller that runs unattended: somebody turning it on decides how wide each
# bucket is, and `POST /auto/start` carries the four the same way it carries the
# radius. What is worth pinning is that a start sending none of them changes
# nothing, and that CANDIDATE_MAX follows the four rather than silently clipping
# them.


def test_a_start_that_sends_no_buckets_runs_on_the_deployments_own():
    settings = Settings(candidate_same_dealer=10, candidate_max=25)

    assert with_candidate_caps(settings, None) is settings
    assert with_candidate_caps(settings, {}) is settings
    assert with_candidate_caps(settings, {"candidate_same_dealer": None}) is settings


def test_the_session_buckets_are_laid_over_the_deployments():
    settings = Settings(
        candidate_same_dealer=10,
        candidate_nearest_date=10,
        candidate_nearest_place=10,
        candidate_nearest_match=5,
    )

    laid = with_candidate_caps(settings, {"candidate_same_dealer": 20})

    assert laid.candidate_same_dealer == 20
    # Untouched buckets keep the deployment's numbers rather than a default.
    assert laid.candidate_nearest_date == 10
    assert laid.candidate_nearest_match == 5
    # And the deployment's own object is not mutated under it.
    assert settings.candidate_same_dealer == 10


def test_the_total_follows_the_four_rather_than_clipping_them():
    """CANDIDATE_MAX left at 25 while somebody raises the buckets past it would
    take the numbers and throw half of them away."""
    settings = Settings(
        candidate_same_dealer=10,
        candidate_nearest_date=10,
        candidate_nearest_place=10,
        candidate_nearest_match=5,
        candidate_max=25,
    )

    laid = with_candidate_caps(settings, {"candidate_same_dealer": 20})
    assert laid.candidate_max == 45

    # And downwards: four small buckets cannot be topped up to the old ceiling.
    lowered = with_candidate_caps(
        settings,
        {
            "candidate_same_dealer": 2,
            "candidate_nearest_date": 2,
            "candidate_nearest_place": 2,
            "candidate_nearest_match": 2,
        },
    )
    assert lowered.candidate_max == 8


# --- gate 4: a flagged upload goes in front of a person -------------------------
#
# The ingest queue has always opened this row for a photograph released past the
# door. The watcher never did, so every pair IT flagged was drawn on the Verdict
# screen and reached nobody's queue -- a finding with no ending.


class FakeReviews:
    def __init__(self):
        self.opened = []

    def open(self, record):
        self.opened.append(record)
        return dict(record)


class FakePipeline:
    def __init__(self):
        self.marks = []

    def mark(self, image_id, state, **fields):
        self.marks.append((image_id, state, fields))
        return {}


def _queue(monkeypatch):
    """The review store and the cursor, faked where `_open_review` imports them."""
    import app.core.pipeline_record as pipeline_module
    import app.core.review_record as review_module

    reviews, pipeline = FakeReviews(), FakePipeline()
    monkeypatch.setattr(review_module, "get_review_store", lambda: reviews)
    monkeypatch.setattr(pipeline_module, "get_pipeline_store", lambda: pipeline)
    return reviews, pipeline


async def test_a_flagged_upload_is_put_in_front_of_head_office(watcher, monkeypatch):
    """The row head office reads, and the cursor that holds the photograph there."""
    import app.core.auto_watch as module

    async def flagged_judge(found, **kwargs):
        return FakeJudgement(fraud="fraud")

    monkeypatch.setattr(module, "judge_upload", flagged_judge)
    reviews, pipeline = _queue(monkeypatch)
    watch, _seen = watcher

    await watch._handle(upload(105))

    assert len(reviews.opened) == 1
    opened = reviews.opened[0]
    assert opened["reason"] == "fraud"
    # Keyed on the photograph, like every other row in that table.
    assert opened["image_id"] == "img-new.jpg"
    assert opened["intake_id"] == ""
    assert pipeline.marks and pipeline.marks[0][1] == "in_review"


async def test_an_unflagged_upload_opens_no_review(watcher, monkeypatch):
    """The queue is for findings. A clean upload reaching it would bury the real ones."""
    reviews, pipeline = _queue(monkeypatch)
    watch, _seen = watcher

    await watch._handle(upload(105))

    assert reviews.opened == []
    assert pipeline.marks == []


async def test_a_queue_that_will_not_open_does_not_fail_the_upload(watcher, monkeypatch):
    """The verdicts are already saved and already paid for."""
    import app.core.auto_watch as module
    import app.core.review_record as review_module

    async def flagged_judge(found, **kwargs):
        return FakeJudgement(fraud="fraud")

    class Broken:
        def open(self, record):
            raise RuntimeError("no database")

    monkeypatch.setattr(module, "judge_upload", flagged_judge)
    monkeypatch.setattr(review_module, "get_review_store", lambda: Broken())
    watch, seen = watcher

    await watch._handle(upload(105))

    row = seen["recorded"][0]
    assert row["status"] == "done"
    assert row["flagged"] == 1


# --- the session spending limit ---------------------------------------------------


async def test_a_session_at_its_limit_stops_before_the_next_upload(watcher, monkeypatch):
    """Before the upload, not during it, and the watermark stays put -- so the
    upload it could not afford is the first one the next session picks up. The
    drainer goes with it: a limit that left the queue spending is half a stop."""
    watch, seen = watcher
    watch.max_session_usd = 0.10
    watch.state.spent_usd = 0.10
    drained = []

    async def fake_stop_drainer():
        drained.append(True)

    monkeypatch.setattr(watch, "_stop_drainer", fake_stop_drainer)
    db = FakeVisitDb([upload(101), upload(102)])

    await _run_briefly(watch, monkeypatch, db)

    assert seen["recorded"] == [], "nothing was started once the money was gone"
    assert watch.state.watermark == 100
    assert watch.state.running is False
    assert "$0.10 session limit" in watch.state.error
    assert drained == [True]


async def test_the_limit_is_checked_before_every_upload_of_a_poll(watcher, monkeypatch):
    """One poll can return fifty uploads. The limit has to be read before each of
    them, not once per poll, or a busy table spends a whole batch past it."""
    watch, _ = watcher
    watch.max_session_usd = 0.10
    handled = []

    async def fake_handle(visit):
        handled.append(visit.dh_id)
        watch.state.spent_usd += 0.04

    monkeypatch.setattr(watch, "_handle", fake_handle)
    monkeypatch.setattr(watch, "_stop_drainer", lambda: asyncio.sleep(0))
    db = FakeVisitDb([upload(101), upload(102), upload(103), upload(104)])

    await _run_briefly(watch, monkeypatch, db)

    # 0.00 → 0.04 → 0.08 → 0.12: the fourth finds nothing left.
    assert handled == [101, 102, 103]
    assert watch.state.watermark == 103
    assert "session limit" in watch.state.error


async def test_each_upload_runs_under_what_is_left_of_the_session(watcher, monkeypatch):
    """The per-upload ceiling is $1, but with $0.003 left of the session the
    verdict that would cost $0.05 is refused before the call -- so the session
    limit holds with the same arithmetic the per-upload one does."""
    import app.core.auto_watch as module

    monkeypatch.setattr(module, "worst_case_cost", lambda s=None, candidates=1: 0.05)
    watch, seen = watcher
    watch.max_session_usd = 0.003

    await watch._handle(upload(120))

    assert seen["judged"] == 0
    assert seen["recorded"][0]["status"] == "stopped"


def test_the_status_says_the_session_limit(client, quiet_queues):
    body = client.get("/api/v1/auto/status").json()
    assert body["max_session_usd"] == 5.0


# --- the front door said no -------------------------------------------------------


class _Links:
    def __init__(self, row):
        self.row = row

    def get(self, url):
        return self.row


def _refused_at_the_door(monkeypatch, row):
    import app.core.ingest_worker as circle

    real_plan = circle.plan_area

    def plan(*args, **kwargs):
        report = real_plan(*args, **kwargs)
        # The door refused it, so nothing was stored and it has no id.
        report.reference_image_id = None
        return report

    monkeypatch.setattr(circle, "plan_area", plan)
    monkeypatch.setattr("app.core.url_record.get_url_record_store", lambda: _Links(row))


async def test_an_upload_the_front_door_refused_is_held_and_not_judged(watcher, monkeypatch):
    """It was never stored, so there is nothing to compare it by; judging it spent
    a call on a verdict about nothing. It stops at the door, as the flow says."""
    watch, seen = watcher
    _refused_at_the_door(monkeypatch, {"status": "refused",
                                       "message": "This is a selfie. Photograph the building."})
    await watch._handle(upload(120))

    row = seen["recorded"][0]
    assert row["status"] == "held"
    assert "This is a selfie" in row["message"]
    assert seen["gathered"] == [] and seen["judged"] == 0


async def test_an_upload_with_no_id_for_another_reason_still_goes_on(watcher, monkeypatch):
    watch, seen = watcher
    _refused_at_the_door(monkeypatch, {"status": "success", "message": ""})
    await watch._handle(upload(121))
    assert seen["recorded"][0]["status"] != "held"
    assert len(seen["gathered"]) == 1
