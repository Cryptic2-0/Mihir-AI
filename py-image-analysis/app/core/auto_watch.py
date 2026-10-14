"""The watcher: detect a new upload, fill in the circle round it, judge the lot.

Every screen in this service until now waited for a person. A reviewer typed a
dealer number, read a circle, picked two photographs and pressed a button. This
runs the same pipeline without one, on every visit selfie the CRM files, as it
files it -- so a reused photograph is a finding within a minute of being
uploaded rather than whenever somebody next thinks to look at that dealer.

**Four steps per upload, and they are the four that already existed.** Nothing
here is a new kind of analysis; what is new is that nobody has to ask for it.

  1. **Detect.** `VisitDatabase.new_since` on a `dh_id` watermark. That column
     is `dealerhistory`'s own primary key and is indexed, so polling it is a
     range scan -- unlike the ~4s unindexed scans the rest of this codebase pays
     against `selfieimage_s3` -- which is what makes a five-second interval
     affordable against somebody else's production MySQL. Detection is therefore
     as fast as the interval and not instant: there is no trigger to be had on a
     table this service holds SELECT on.
  2. **Draw the circle.** `plan_area` centred on the **upload's own GPS fix**,
     not on the dealer's median. The difference matters: the median is where
     this dealer's visits usually happen, and the question here is what is filed
     near where *this photograph* was taken. A visit logged 30 km from the
     dealer's usual spot is exactly the one worth looking at, and centring on
     the median would draw the circle in the wrong place for it.
  3. **Fill it in.** `area_embed.embed_missing`, the same full ingest the Side
     by side screen runs when a reviewer approves the quotation -- because a
     neighbour with no stored vector cannot be compared at all, and
     `compare_pair` reports it as `not_comparable` rather than raising. An
     unfilled circle would come back as a screen full of blanks that look like
     findings.
  4. **Pick what to compare against.** `candidates.gather`, four ways at once:
     the account's own recent visits, its visits closest in time to this one,
     the circle step 2 already ranked, and the closest matches in the WHOLE
     corpus. That last is why a photograph reused forty kilometres away is found
     -- no geofence can see it. Nothing here spends.
  5. **Judge, once.** `compare_pair` for every candidate, which is free, and then
     ONE `judge_upload` over the whole list. It names the candidate that drove
     its verdict; that pair is written `decided_by: judgement` and the rest keep
     the band their cosine reached, which is what this screen showed before layer
     three existed. It used to be one `generateContent` per neighbour, up to
     fifteen an upload, each carrying both photographs and the upload's own
     questionnaire again -- about $0.042 an upload against $0.0045 now, at the
     dense end of twenty candidates.

     Every pair is written to `image_comparisons` through the same
     `save_comparison` the manual screen uses. They appear on the Verdict screen
     beside the hand-made ones, which is correct: they are the same finding,
     reached the same way, and the row records that the reviewer was `auto`.

**What bounds it, because nobody is watching it run.** A reviewer pressing a
button sees a price and approves it. This has no such moment, so three ceilings
stand in for one:

  * `AUTO_WATCHER_MAX_COST_PER_UPLOAD` -- one `Budget` spanning the whole
     upload, embeds and judgements together, reserved before each spend.
  * `CANDIDATE_MAX` -- how many photographs one upload is set against. It is a
     bound on the size of ONE prompt now, not on the number of calls: one upload
     is one `generateContent` however many candidates it has. It used to be
     `AUTO_WATCHER_MAX_NEIGHBOURS` bounding the number of calls, because there
     was one per neighbour.
  * `AUTO_WATCHER_BATCH` -- the most rows one poll reads. A burst larger than
     this is finished over the following polls rather than in one.

**One upload at a time, and one image at a time inside it.** This service runs
sequentially everywhere and the watcher is not the exception -- it is a
background loop against a rate-limited Gemini account, which is the last place
to start running things in parallel.

**Where step 1 polls can be swapped; steps 2 to 5 cannot.** `source="decoy"`
points the poll at `decoy_uploads`, a table this service owns and a person can
file a link into, because there is no way to make the CRM's table receive an
upload on demand and a watcher with nothing to do looks exactly like a broken
one. It changes the poll and nothing else -- the circle, the neighbours and every
visit row read for them still come from the real `dealerhistory`, which is what
makes the demonstration worth watching. See `app/core/decoy_db.py`.

**The watermark only advances past an upload that was accounted for.** A row is
written to `auto_watcher_runs` for every upload, including the ones that failed
and the ones there was nothing to compare -- because an upload with no verdict
leaves nothing in `image_comparisons` to look for, and without a row here a
failure would be indistinguishable from an upload that was never seen.
"""
import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.config import get_settings
from app.core.auto_watch_record import get_auto_run_store
from app.core.budget import Budget
from app.core.candidates import gather
from app.core.comparison import Comparison, ComparisonError, apply_judgement, compare_pair, save_comparison
from app.core.comparison_record import comparison_id
from app.core.dealer_area import AreaSearchError, plan_area, rank_area, score_candidates
from app.core.judgement import flagging_rules, judge_enabled, judge_upload, worst_case_cost
from app.core.record_db import RecordDatabaseError, record_db_enabled
from app.core.visit_db import VisitDatabaseError, VisitDetail, get_visit_db

logger = logging.getLogger(__name__)

__all__ = ["AutoWatcher", "WatcherState", "get_watcher", "reset_watcher"]

# What a poll is allowed to fail with without ending the watching session. One
# per source: MySQL when it is watching `dealerhistory`, PostgreSQL when it is
# watching the decoy table. Either database can go away and come back, and the
# watermark has not moved, so the next poll picks up what the failed one missed.
_POLL_ERRORS = (VisitDatabaseError, RecordDatabaseError)

# The fraud calls in order of how much they demand a person look, strongest
# first. Used to reduce one upload's several verdicts to the one word a worklist
# is ordered by -- see `_worst`.
_FRAUD_RANK = ("fraud", "suspected", "indeterminate", "no_evidence")

# The same for the pair verdict.
_VERDICT_RANK = ("same_photo", "same_place", "close", "different", "not_comparable")

# What one upload is made of, in the order it happens, and what share of the
# minutes each part usually takes.
#
# **Nominal, and the screen says so.** The weights are not measured -- they are
# the shape of the work: the circle is one indexed-nothing scan of a 3.3M-row
# table, the embeds are up to ten images each fetched, embedded and probed, the
# pick and the cosines are local arithmetic, and the verdict is one model call.
# What is exact is the *within-step* count for the two steps that have one
# (`adding`, `comparing`), which is where most of the time goes and where a
# stuck upload is most likely to be sitting.
#
# `judging` keeps a quarter of the bar even where JUDGE_ENABLED is off. A step
# that never runs is a step the bar jumps over, which is the truth -- pretending
# an upload with no verdict is 100% of a different ladder would make two
# installs' bars mean different things.
_STEPS = (
    ("circle", 0.15),
    ("adding", 0.45),
    ("picking", 0.05),
    ("comparing", 0.10),
    ("judging", 0.25),
)


class WatcherState:
    """What the watcher is doing, as the status endpoint reports it.

    A plain object rather than a dataclass of frozen fields: this is mutated
    from inside the loop and read from a request handler on the same event loop,
    so every read sees a consistent snapshot without a lock -- there is no await
    between any two lines that update it together.
    """

    def __init__(self) -> None:
        self.running: bool = False
        # Which table new uploads are polled from: `live` is the CRM's
        # `dealerhistory`, `decoy` is `decoy_uploads`, the one this service owns
        # and a person can file into. It changes ONLY the poll -- the circle, the
        # candidates and every visit row read for them still come from the CRM,
        # because a decoy corpus would find decoy neighbours and prove nothing.
        # See app/core/decoy_db.py.
        self.source: str = "live"
        self.started_at: Optional[str] = None
        self.stopped_at: Optional[str] = None
        # Where the poll has reached. The highest `dh_id` accounted for.
        self.watermark: Optional[int] = None
        self.polls: int = 0
        self.detected: int = 0
        self.processed: int = 0
        self.flagged: int = 0
        self.failed: int = 0
        # Uploads a poll returned and the account filter sent straight past. Not
        # failures and not findings -- see `AUTO_WATCHER_ACCOUNT_TYPE_ID`. They
        # are counted rather than recorded one row each: on a table where most
        # accounts are of another kind, a run row per skip would bury the
        # worklist under photographs nobody asked about.
        self.skipped: int = 0
        self.spent_usd: float = 0.0
        # What the uploads already *finished* cost. `spent_usd` is this plus
        # whatever the one in flight has run up so far, so the figure on screen
        # climbs during a long upload instead of jumping when it ends -- on an
        # upload that takes minutes, a still $0.0000 is the main thing that makes
        # a working watcher look like a stuck one.
        self.settled_usd: float = 0.0
        # The same for flags: what the finished uploads found, so the one in
        # flight can add to the live figure without being counted twice when its
        # row is settled.
        self.settled_flagged: int = 0
        # What it is doing right now, in the words the screen prints: `idle`
        # between polls, or the upload it is working through.
        self.doing: str = ""
        # The same thing as a key rather than a sentence, and the two counters
        # that say how far through that step the upload is. `doing` is written
        # for a person and reworded whenever the wording reads badly; this is
        # written for the screen's bar, so it is a fixed vocabulary -- see
        # `_STEPS`. Empty means no upload is in flight.
        self.step: str = ""
        self.step_done: int = 0
        self.step_total: int = 0
        # The live `AreaReport` of the step that has real units to count, set
        # only while the embeds run. Read rather than pushed: `embed_missing`
        # increments these counters as each image lands, and the status handler
        # runs on the same event loop, so reading them mid-await is a consistent
        # snapshot and needs no callback threaded through the ingest path.
        self.embed_report: Any = None
        self.current_dh_id: Optional[int] = None
        self.last_poll_at: Optional[str] = None
        self.last_upload_at: Optional[str] = None
        # Why it stopped, when it stopped itself. Empty when a person stopped it.
        self.error: str = ""
        # When the CRM last filed anything at all, and the id of it. Read from
        # the source rather than inferred from what this loop has seen, and it
        # is the difference between "the table is quiet" and "this is broken" --
        # from inside the loop those are the same empty result. See
        # `VisitDatabase.newest_upload`.
        self.source_newest_at: Optional[str] = None
        self.source_dh_id: Optional[int] = None

    def snapshot(self) -> Dict[str, Any]:
        self._read_embed_counters()
        return {
            "running": self.running,
            "source": self.source,
            "started_at": self.started_at,
            "stopped_at": self.stopped_at,
            "watermark": self.watermark,
            "polls": self.polls,
            "detected": self.detected,
            "processed": self.processed,
            "flagged": self.flagged,
            "failed": self.failed,
            "skipped": self.skipped,
            "spent_usd": round(self.spent_usd, 6),
            "doing": self.doing,
            "step": self.step,
            "step_done": self.step_done,
            "step_total": self.step_total,
            "step_share": self.step_share,
            "current_dh_id": self.current_dh_id,
            "last_poll_at": self.last_poll_at,
            "last_upload_at": self.last_upload_at,
            "error": self.error,
            "source_newest_at": self.source_newest_at,
            "source_dh_id": self.source_dh_id,
            "behind": self.behind,
        }

    def _read_embed_counters(self) -> None:
        """Take the embed step's count off the report it is filling in."""
        report = self.embed_report
        if report is None:
            return
        self.step_done = (
            int(getattr(report, "embedded", 0))
            + int(getattr(report, "embed_reused", 0))
            + int(getattr(report, "embed_failed", 0))
        )

    @property
    def step_share(self) -> Optional[float]:
        """How far through the upload in flight, on the ladder in `_STEPS`.

        `None` when nothing is in flight, which is what the screen draws as "no
        second bar" rather than as an empty one.

        **A floor, never an overstatement.** A step with no units to count --
        the circle, the pick, the verdict -- contributes nothing until it ends,
        so the bar sits at that step's start for as long as it runs. That is the
        honest reading: within one model call there is no third of the way.
        """
        if not self.step:
            return None
        before = 0.0
        for key, weight in _STEPS:
            if key == self.step:
                within = 0.0
                if self.step_total > 0:
                    within = min(1.0, max(0.0, self.step_done / self.step_total))
                return round(min(1.0, before + weight * within), 4)
            before += weight
        return None

    @property
    def behind(self) -> int:
        """How many uploads the source is ahead of the watermark.

        Zero while it is keeping up, which is the normal state and reads as
        such. Non-zero is a backlog being worked through, and it is the one
        number that says the watcher has work in hand rather than none to do.
        """
        if self.source_dh_id is None or self.watermark is None:
            return 0
        return max(0, int(self.source_dh_id) - int(self.watermark))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _rank(value: Optional[str], order) -> int:
    """Where one word sits in an ordering, with the unknown at the bottom."""
    text = (value or "").strip().lower()
    return order.index(text) if text in order else len(order)


# The four ways of choosing what an upload is judged against, in the order
# `app/core/candidates.py` fills them. They are a per-session ceiling on the
# watcher rather than a per-deploy one because the watcher is the only caller
# that runs unattended: somebody turning it on for a night decides how wide each
# bucket is, and that decision has to hold for the whole session or two rows of
# one table mean different things -- the same reason the radius is fixed at
# start.
CANDIDATE_BUCKETS = (
    "candidate_same_dealer",
    "candidate_nearest_date",
    "candidate_nearest_place",
    "candidate_nearest_match",
)


def with_candidate_caps(settings, caps: Optional[Dict[str, int]]):
    """`settings` with this session's bucket ceilings laid over the deployment's.

    `CANDIDATE_MAX` follows the four rather than staying at its own default,
    because it is the ceiling on the total: leaving it at 25 while somebody
    raises the buckets past that would take the numbers and quietly throw half
    of them away. The total is therefore exactly what was asked for -- which is
    also what makes it costable, since the judge reads every candidate that
    survives the cap and the prompt is priced by what is in it.

    Returns `settings` unchanged when nothing was asked for, so a watcher started
    without any of this runs on the deployment's own numbers.
    """
    wanted = {
        name: max(0, int(value))
        for name, value in (caps or {}).items()
        if name in CANDIDATE_BUCKETS and value is not None
    }
    if not wanted:
        return settings
    merged = {name: int(getattr(settings, name)) for name in CANDIDATE_BUCKETS}
    merged.update(wanted)
    return settings.model_copy(
        update={**merged, "candidate_max": max(1, sum(merged.values()))}
    )


class AutoWatcher:
    """One background loop, started and stopped by request.

    A singleton per process, because it is a *watcher* -- two of them against
    one table would each advance their own watermark and each judge half the
    uploads, which is not twice the throughput but two incomplete records.

    **It also owns the ingest queue drainer's lifetime.** `start` turns
    `app/core/ingest_worker.py` on and `stop` turns it off, and the two are tied
    together because they are the same kind of thing: both spend money on model
    calls with nobody watching the screen, so neither may run at boot and both
    are turned on by a person who has just decided to spend. The consequence is
    worth stating plainly -- with the watcher off, a photograph accepted by the
    two-phase `POST /main/ingest` sits `waiting` in `image_ingest_queue` and its
    vector does not exist yet. That is visible (a non-zero queue depth beside a
    drainer that is not running) and recoverable (a hand drain), which is the
    trade that was accepted when the two were tied.
    """

    def __init__(self, settings=None) -> None:
        self.settings = settings or get_settings()
        self.state = WatcherState()
        self._task: Optional[asyncio.Task] = None
        # When `refresh_source` last read the visit table, on the monotonic
        # clock. Zero means never.
        self._source_checked_at: float = 0.0
        # Held so a stop can wait for the upload in flight to finish rather than
        # cancelling it partway -- an upload cancelled between its embeds and its
        # judgements has spent money and recorded nothing.
        self._stopping = False
        # The most this session may spend, start to stop. Set by `start`; None
        # before any session. See `_session_left`.
        self.max_session_usd: Optional[float] = None
        # Set when the loop stopped itself on that limit, so it can turn the
        # drainer off on the way out -- a person pressing Stop does that through
        # `stop`, and a limit that left the drainer spending would be half a stop.
        self._capped = False

    # --- control -------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def _visits(self, source: Optional[str] = None):
        """Where new uploads are polled from, live or decoy.

        The only place the two differ. Both objects answer `new_since`,
        `latest_dh_id`, `newest_upload` and `dh_id_back` with the same shapes, so
        past this line nothing in the loop knows which it is holding -- and
        `_process` does not call it at all: the circle and the candidates go to
        the CRM's real table either way. See app/core/decoy_db.py.
        """
        name = (source or self.state.source or "live").strip().lower()
        if name == "decoy":
            from app.core.decoy_db import get_decoy_store

            return get_decoy_store()
        return get_visit_db()

    async def refresh_source(self, max_age_s: float = 30.0) -> None:
        """Read where the visit table has got to, at most every `max_age_s`.

        **Only ever for a stopped watcher.** A running one refreshes this on
        every poll as part of work it is already doing; this is for the screen
        sitting on a stopped one, which is precisely when somebody needs to know
        whether pressing start would find anything at all. Without it the panel
        can only say "not watching", and a reviewer cannot tell a service with
        nothing to do from one that is broken until they have started it and
        waited.

        Cached, because the status endpoint is polled every couple of seconds
        and this is a query against somebody else's production MySQL -- one row
        off the primary key, so cheap, but not free thirty times a minute.
        Failures are swallowed: the freshness reading is an annotation on the
        status, and a status that 500s because an annotation could not be read
        would be worse than one without it.
        """
        if self.running:
            return
        now = time.monotonic()
        if now - self._source_checked_at < max_age_s:
            return
        # Stamped BEFORE the read, and whether or not it succeeds. It used to be
        # stamped only on success, which made a failure the one outcome this cache
        # never remembered: with the visit database unreachable, every poll of the
        # status -- the rail light alone asks from every open tab -- retried the
        # connect and held an executor thread for the whole DB_CONNECT_TIMEOUT.
        # That is how a stopped watcher turned a dead MySQL into a dead service.
        # Stamping first also means two polls that overlap one slow connect do
        # not start a second.
        self._source_checked_at = now
        try:
            db = self._visits()
            newest_id, newest_at = await asyncio.get_running_loop().run_in_executor(
                None, db.newest_upload
            )
            self.state.source_dh_id = newest_id
            self.state.source_newest_at = newest_at
        except Exception as exc:
            logger.debug("Could not read where the visit table has got to: %s", exc)

    async def start(
        self,
        *,
        from_start: bool = False,
        radius_m: Optional[float] = None,
        backlog: int = 0,
        source: str = "live",
        start_at: Optional[int] = None,
        candidates: Optional[Dict[str, int]] = None,
        max_session_usd: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Begin watching. Idempotent -- starting a running watcher changes nothing.

        `source` is which table is polled: `live` is the CRM's `dealerhistory`,
        `decoy` is the one this service owns and a person can file an upload into.
        Everything downstream of the poll is the same either way.

        `start_at` sets the watermark to an exact id, overriding the three modes
        below. It is the decoy's: rows are filed one at a time and the answer to
        "which of them have not run yet" is a specific id, not a count backwards
        from the newest -- counting would re-run, and re-pay for, anything filed
        after an upload that was already accounted for.

        **Three places to start from, and the middle one is the useful one.**

        * *from now* (the default) -- the watermark is the newest upload, so only
          what arrives after this press is picked up. Correct, and it sees
          nothing at all until the CRM files something, which on a quiet table is
          indistinguishable from a watcher that does not work.
        * *`backlog` uploads back* -- the watermark is set that many photographs
          behind the newest, so the loop has real work in hand immediately. This
          is what somebody means by "go and look at what has come in recently",
          and it is also how a watcher restarted after an outage catches up on
          what was filed while it was off rather than silently skipping it.
        * *`from_start`* -- the whole table, from `dh_id` 0. Millions of rows,
          each one carrying a photograph a circle to fill in and pay for.

        `backlog` is bounded by the cost ceiling per upload like everything else,
        but the ceiling is *per upload* -- so a backlog of 500 is up to 500 times
        it. The route caps what may be asked for.
        """
        if self.running:
            return self.state.snapshot()

        # Read fresh, then laid over with whatever this session was started
        # with. Held on `self.settings` and not passed down call by call: every
        # step of an upload reads the same object, and a session whose buckets
        # changed halfway through would be the moving-target the radius comment
        # above warns about.
        self.settings = with_candidate_caps(get_settings(), candidates)
        if radius_m is not None:
            self._radius = float(radius_m)
        else:
            self._radius = float(self.settings.auto_watcher_radius_m)
        # Fixed for the session like the radius. Never 0 here: `Budget` reads a
        # ceiling of 0 as "no ceiling", so a session limit of 0 would be the one
        # value that removes every limit -- the route refuses it, and a
        # deployment setting of 0 falls back to the default rather than to that.
        wanted_cap = (
            max_session_usd if max_session_usd is not None
            else self.settings.auto_watcher_max_session_usd
        )
        self.max_session_usd = float(wanted_cap) if wanted_cap and wanted_cap > 0 else 5.0
        self._capped = False

        name = (source or "live").strip().lower()
        if name not in ("live", "decoy"):
            raise VisitDatabaseError(
                f"A watcher source is `live` or `decoy`; got {source!r}"
            )
        db = self._visits(name)
        loop = asyncio.get_running_loop()
        # The watermark is set before the loop starts, not inside it: "watch from
        # now on" needs a *now*, and reading it inside the first iteration would
        # make the first poll's meaning depend on how long startup took.
        if start_at is not None:
            watermark = max(0, int(start_at))
        elif from_start:
            watermark = 0
        elif backlog and int(backlog) > 0:
            watermark = await loop.run_in_executor(
                None, lambda: db.dh_id_back(int(backlog))
            ) or 0
        else:
            watermark = await loop.run_in_executor(None, db.latest_dh_id) or 0

        # Where the source itself has got to, so the screen can tell a quiet CRM
        # from a broken watcher from the very first status rather than after a
        # poll has come back empty.
        newest_id, newest_at = await loop.run_in_executor(None, db.newest_upload)

        self.state = WatcherState()
        self.state.running = True
        self.state.source = name
        self.state.started_at = _now()
        self.state.watermark = watermark
        self.state.source_dh_id = newest_id
        self.state.source_newest_at = newest_at
        self.state.doing = (
            "working through the backlog" if self.state.behind else "waiting for the first upload"
        )
        self._stopping = False
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Auto watcher started on the %s table from dh_id %d (%d behind), "
            "%.0f m circles, every %.1fs, stopping at $%.2f",
            name, watermark, self.state.behind, self._radius,
            float(self.settings.auto_watcher_poll_interval_s), self.max_session_usd,
        )
        await self._start_drainer()
        return self.state.snapshot()

    async def _start_drainer(self) -> None:
        """Turn the ingest queue's drainer on beside the watcher. Never fatal.

        Imported here rather than at the top of the module, the way `_visits`
        imports `decoy_db`: `ingest_worker` reaches `EmbeddingService`, which
        reaches the vector backends and the Gemini client, and this module is
        imported by the route that merely reads the watcher's status. A top-level
        import would construct all of that to answer a question about whether a
        loop is running, and it is a plausible import cycle besides.

        Guarded and swallowed for the reason every log write in this service is:
        the watcher's own loop is the thing the person pressed the button for,
        and a drainer that will not start is a queue that fills up -- visible on
        the queue status, and recoverable by a hand drain -- whereas a failed
        `start` is a screen that says nothing is watching when the CRM is filing
        uploads.
        """
        if not bool(getattr(self.settings, "ingest_queue_enabled", True)):
            logger.info("INGEST_QUEUE_ENABLED is off, so the queue drainer was not started")
            return
        try:
            from app.core.ingest_worker import get_ingest_worker

            # Awaited rather than fired off as a task, even though the watcher's
            # own start must not wait on the drainer. It does not have to:
            # `IngestQueueWorker.start` creates the drain task and returns, so
            # awaiting it costs nothing and is the only way the `except` below
            # ever sees a failure. A bare `create_task` would raise inside the
            # task instead, where this catch cannot reach it -- the failure would
            # surface as asyncio's own "Task exception was never retrieved"
            # warning and the watcher's log would say the drainer had started.
            await get_ingest_worker().start()
            logger.info("Ingest queue drainer started with the watcher")
        except Exception as exc:  # noqa: BLE001 -- the drainer must not fail the watcher
            logger.warning("Could not start the ingest queue drainer: %s", exc)

    async def _stop_drainer(self) -> None:
        """Stop the drainer after the watcher. Never fatal, same argument.

        Awaited, unlike the start, because `IngestQueueWorker.stop` is the half
        of that pair that does real work -- it waits for the photograph in flight
        to finish rather than cancelling it, since an item cancelled between its
        embed and its vector store has spent $0.002828 and indexed nothing.
        """
        if not bool(getattr(self.settings, "ingest_queue_enabled", True)):
            return
        try:
            from app.core.ingest_worker import get_ingest_worker

            await get_ingest_worker().stop()
            logger.info("Ingest queue drainer stopped with the watcher")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not stop the ingest queue drainer: %s", exc)

    async def stop(self) -> Dict[str, Any]:
        """Stop watching, letting the upload in flight finish first.

        Not a cancel. An upload halfway through has already paid for its embeds,
        and cancelling between them and the judgements would spend money and
        record nothing -- the one outcome worse than either finishing or never
        starting.
        """
        if not self.running:
            self.state.running = False
            # Even here, and this is the case that matters: if the watcher's own
            # loop died on an unexpected error, the drainer it started is still
            # going, and a person pressing Stop means both. Without this line the
            # only way to turn the drainer off would be to start the watcher
            # again in order to stop it.
            await self._stop_drainer()
            return self.state.snapshot()
        self._stopping = True
        task = self._task
        try:
            # Bounded, because "finish the upload in flight" must not become
            # "hang the request until S3 times out". Past this the task is
            # cancelled and the loop's own finally block records the stop.
            await asyncio.wait_for(asyncio.shield(task), timeout=120.0)
        except asyncio.TimeoutError:
            task.cancel()
            logger.warning("Auto watcher did not finish its upload in 120s; cancelled")
            # Waited for rather than merely requested. `cancel()` only schedules
            # the CancelledError; the loop's `finally` -- which is what records
            # the stop -- has not run yet at this point, so returning here would
            # answer `running: true` to the very request that stopped it. That is
            # a lie with consequences: the screen leaves the Stop button up, and
            # somebody presses it again on a watcher that is already gone.
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except Exception:  # pragma: no cover - the loop logs its own failures
            pass
        self._task = None
        # Belt and braces. The `finally` above sets this on every ordinary path;
        # this covers a task that died in a way that skipped it, so "stopped"
        # never depends on the loop having exited tidily.
        self.state.running = False
        # After the watcher, not before: the upload in flight fills in its circle
        # through `area_embed`, which ingests inline and does not use the queue,
        # so nothing above depends on the drainer -- but the drainer's own item
        # may still be finishing, and stopping it first would only mean waiting
        # for it twice.
        await self._stop_drainer()
        return self.state.snapshot()

    # --- the loop ------------------------------------------------------------

    async def _loop(self) -> None:
        # A floor rather than a clamp to the default: an interval of 0 would be a
        # busy loop against somebody else's production MySQL, and that is the
        # only value worth refusing. Anything above it is the operator's call.
        interval = max(0.05, float(self.settings.auto_watcher_poll_interval_s))
        batch = max(1, int(self.settings.auto_watcher_batch))
        db = self._visits()
        loop = asyncio.get_running_loop()

        try:
            while not self._stopping:
                self.state.polls += 1
                self.state.last_poll_at = _now()
                try:
                    rows = await loop.run_in_executor(
                        None, lambda: db.new_since(self.state.watermark or 0, batch)
                    )
                except _POLL_ERRORS as exc:
                    # A poll that failed is not a watcher that failed: the CRM's
                    # database goes away and comes back, and the watermark has
                    # not moved, so the next poll picks up exactly what this one
                    # missed. Both databases are caught, because either can be
                    # the source -- see `_visits`.
                    self.state.error = f"poll failed: {exc}"
                    logger.warning("Auto watcher poll failed: %s", exc)
                    await asyncio.sleep(interval)
                    continue

                self.state.error = ""

                # Where the source has got to, refreshed on every poll. One
                # indexed read of one row, so it costs a fraction of the poll it
                # rides along with -- and without it an empty result is just an
                # empty result, which is the state a person reads as "broken".
                try:
                    newest_id, newest_at = await loop.run_in_executor(
                        None, db.newest_upload
                    )
                    self.state.source_dh_id = newest_id
                    self.state.source_newest_at = newest_at
                except _POLL_ERRORS:
                    # The poll above succeeded, so the connection is fine and
                    # this is not worth failing over -- the screen simply keeps
                    # the last reading it had.
                    pass

                if rows:
                    self.state.detected += len(rows)
                    logger.info("Auto watcher picked up %d new upload(s)", len(rows))

                # Narrowed to one kind of account before anything is spent on
                # them. The watermark still advances past what is dropped -- a
                # skipped upload is accounted for, it is simply not this check's
                # business, and re-reading it on the next poll would be a loop.
                keep, skipped = await self._of_kind(rows)
                if skipped:
                    self.state.skipped += skipped
                    logger.info(
                        "Auto watcher skipped %d upload(s) not of account type %s",
                        skipped, self._account_kind(),
                    )

                for visit in rows:
                    if self._stopping:
                        break
                    if visit.dh_id in keep:
                        # Before the upload, never during it: one stopped halfway
                        # has paid for embeds and recorded nothing. The watermark
                        # is NOT advanced past it, so the next session picks it up.
                        if self._session_left() <= 0:
                            self._stop_at_limit()
                            break
                        await self._handle(visit)
                    # After the upload is accounted for, never before. A crash
                    # between the two re-processes one upload, which is a
                    # duplicate row replaced; advancing first would skip it
                    # silently, which is a finding lost.
                    if visit.dh_id is not None:
                        self.state.watermark = visit.dh_id

                if self._stopping:
                    break
                if rows:
                    # A batch came back, so there may be another behind it: go
                    # straight round. The wait below is for a table with nothing
                    # new, not a pause between the pages of a burst -- paced by
                    # this clock, fifty uploads would take four minutes to even
                    # be read, before any of them was embedded.
                    continue
                self.state.doing = "idle"
                self._idle()
                await asyncio.sleep(interval)
            if self._capped:
                await self._stop_drainer()
        except asyncio.CancelledError:
            logger.info("Auto watcher cancelled")
            raise
        except Exception as exc:  # pragma: no cover - the last line of defence
            self.state.error = f"the watcher stopped: {exc}"
            logger.exception("Auto watcher stopped on an unexpected error")
        finally:
            self.state.running = False
            self.state.stopped_at = _now()
            self.state.doing = ""
            self._idle()
            self.state.current_dh_id = None

    def _session_left(self) -> float:
        """What is left of this session's limit, in dollars. Never negative."""
        if self.max_session_usd is None:
            return float("inf")
        return max(0.0, float(self.max_session_usd) - float(self.state.spent_usd))

    def _stop_at_limit(self) -> None:
        """End the session on its spending limit, and say so on the status.

        On `error`, which is documented as "why it stopped, when it stopped
        itself" -- so the screen that shows a person-pressed Stop as a plain stop
        shows this one as the reason, rather than as a watcher that went quiet.
        """
        self._capped = True
        self._stopping = True
        self.state.error = (
            f"Stopped at the ${self.max_session_usd:,.2f} session limit "
            f"(${self.state.spent_usd:,.4f} spent). Start again to carry on from the next upload."
        )
        logger.info(
            "Auto watcher stopped at its $%.2f session limit, $%.4f spent",
            self.max_session_usd, self.state.spent_usd,
        )

    # Whether the upload in flight was filed to run whatever account it is on.
    # Held on the instance rather than threaded through six call sites: one
    # upload runs at a time, so there is only ever one answer -- see the module
    # docstring on why this loop is sequential.
    _forced: bool = False

    def _is_forced(self, visit: VisitDetail) -> bool:
        """Was this upload filed with `force`? Only a decoy can have been.

        The CRM's table has no such column and never will -- this service holds
        SELECT on it. A failure to read the flag is a `False`: the filters then
        apply, which is the safe direction.
        """
        if (self.state.source or "live").strip().lower() != "decoy" or visit.dh_id is None:
            return False
        try:
            from app.core.decoy_db import get_decoy_store

            return bool(get_decoy_store().forced(visit.dh_id))
        except Exception as exc:  # noqa: BLE001 -- a flag must not fail an upload
            logger.warning("Could not read the force flag for upload %s: %s", visit.dh_id, exc)
            return False

    def _account_kind(self) -> int:
        """The only kind of account this session looks at.

        `AUTO_WATCHER_ACCOUNT_TYPE_ID` when a deployment set one, otherwise the
        service-wide `ACCOUNT_TYPE_ID`. The override exists only because the
        watcher had the setting first; nothing new should use it.
        """
        override = int(getattr(self.settings, "auto_watcher_account_type_id", 0) or 0)
        if override > 0:
            return override
        return int(getattr(self.settings, "account_type_id", 0) or 0)

    async def _links_of_kind(self, links: List[str], record: Dict[str, Any]) -> List[str]:
        """The circle's unread links, narrowed to accounts this check looks at.

        **This is the one that saves money.** Every link left in this list is an
        S3 download, an embedding and a vision probe -- $0.002828 each, measured
        -- and a neighbour on a dealer's shop counter is paid for and then
        dropped from the verdict by `candidates.gather`'s own filter. Two
        cached reads of the visit table stop that.

        A link with no visit row is dropped: its account cannot be established,
        and the same argument `_of_kind` makes applies here with money attached.
        Failure keeps the list, for the reason `_of_kind` gives.
        """
        wanted = self._account_kind()
        if wanted <= 0 or not links:
            return links
        # A forced upload is compared against whatever is nearby, whoever it
        # belongs to. Without this the upload runs and its circle comes back
        # empty, which looks identical to the skip that `force` was pressed to
        # get past -- the gate simply moves one step down the pipeline.
        if self._forced:
            logger.info("Forced upload: the circle's %d neighbour(s) were not filtered", len(links))
            return links

        loop = asyncio.get_running_loop()
        try:
            db = get_visit_db()
            details = await loop.run_in_executor(None, lambda: db.details_for_urls(links))
            allowed = await loop.run_in_executor(
                None,
                lambda: db.dealers_of_kind(
                    [one.dealer_id for one in details.values() if one.dealer_id], wanted
                ),
            )
        except Exception as exc:
            logger.warning(
                "Could not read the accounts behind the circle, so none were filtered: %s", exc
            )
            return links

        kept = [
            link for link in links
            if (details.get(link) is not None
                and details[link].dealer_id
                and details[link].dealer_id in allowed)
        ]
        dropped = len(links) - len(kept)
        if dropped:
            # Onto the row, not only into the log. `embed_skipped` means "the
            # ceiling would not pay for these"; this is a different reason and
            # reading it as the ceiling would misprice the next session.
            record["embed_wrong_kind"] = dropped
            logger.info(
                "Auto watcher left %d neighbour(s) unembedded: not account type %d",
                dropped, wanted,
            )
        return kept

    async def _of_kind(self, rows: List[VisitDetail]):
        """Which of these uploads are on an account this check looks at.

        Returns the `dh_id`s to process and how many were dropped. One indexed
        lookup for the whole poll rather than one per upload -- see
        `VisitDatabase.dealers_of_kind`.

        **A lookup that fails keeps everything.** The alternative is a filter
        that silently stops the watcher whenever `dealer_master` is briefly
        unreachable, which from the outside is indistinguishable from a quiet
        table. Better to check a photograph that was not this check's business
        than to stop checking.
        """
        wanted = self._account_kind()
        every = {row.dh_id for row in rows}
        if wanted <= 0 or not rows:
            return every, 0

        # **Never on the decoy table.** The filter is there to stop the watcher
        # spending on the CRM's flood of uploads from accounts this check is not
        # about -- it is a bound on a firehose nobody chose. A decoy row is the
        # opposite: one link, typed by a person, filed on purpose, because they
        # want *that photograph* checked now. Filtering it answers a question
        # nobody asked and leaves the screen showing a watcher that polls, skips,
        # and reports nothing -- which is the exact failure the decoy table was
        # built to cure.
        #
        # The IHB rule still holds where it costs money: `_links_of_kind` filters
        # the circle's neighbours and `candidates.gather` filters what the verdict
        # is set against, and both still run on a decoy upload. What is waived is
        # only the gate on the upload a person hand-picked.
        if (self.state.source or "live").strip().lower() == "decoy":
            return every, 0

        try:
            allowed = await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: get_visit_db().dealers_of_kind(
                    [row.dealer_id for row in rows if row.dealer_id], wanted
                ),
            )
        except Exception as exc:
            logger.warning(
                "Could not read the accounts behind this poll, so nothing was filtered: %s", exc
            )
            return every, 0

        keep = {row.dh_id for row in rows if row.dealer_id and row.dealer_id in allowed}
        return keep, len(every) - len(keep)

    # --- one upload ----------------------------------------------------------

    async def _handle(self, visit: VisitDetail) -> None:
        """Run one upload through the pipeline and record what happened.

        Never raises. An upload that failed is a row saying so -- see the module
        docstring on why a failure has to leave a trace.
        """
        started = time.perf_counter()
        self._forced = self._is_forced(visit)
        self.state.current_dh_id = visit.dh_id
        self.state.doing = f"upload {visit.dh_id} (dealer {visit.dealer_id or '?'})"
        self.state.step = _STEPS[0][0]
        self.state.step_done = 0
        self.state.step_total = 0
        self.state.embed_report = None
        self.state.last_upload_at = _now()

        record: Dict[str, Any] = {
            "dh_id": visit.dh_id,
            "source_url": visit.source_url,
            "dealer_id": visit.dealer_id,
            "post_user": visit.post_user,
            "visit_date": visit.visit_date,
            "entry_timestamp": visit.entry_timestamp,
            "latitude": visit.latitude,
            "longitude": visit.longitude,
            "location": visit.location,
            "detected_at": _now(),
            "radius_m": self._radius,
            "status": "failed",
            "cost_usd": 0.0,
        }

        try:
            await self._process(visit, record)
        except Exception as exc:  # pragma: no cover - defensive
            record["status"] = "failed"
            record["error"] = f"{type(exc).__name__}: {exc}"
            logger.exception("Auto watcher failed on upload %s", visit.dh_id)

        record["processed_at"] = _now()
        record["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
        # This upload is done, so its bar goes rather than being left full: the
        # next one starts at the bottom of the ladder and a bar that stayed at
        # 100% between the two would report the wrong upload's state.
        self._idle()
        self.state.processed += 1
        # `_process` reports this upload's spend as it goes, so the session total
        # is settled here rather than added to: adding would count everything
        # already reported a second time.
        self.state.spent_usd = self.state.settled_usd + float(record.get("cost_usd") or 0.0)
        self.state.settled_usd = self.state.spent_usd
        if record["status"] == "failed":
            self.state.failed += 1
        # Settled, not added: `_process` already counted each flag as it found
        # one, so adding the row's total here would count every flag twice.
        self.state.flagged = self.state.settled_flagged + int(record.get("flagged") or 0)
        self.state.settled_flagged = self.state.flagged

        if record_db_enabled(self.settings):
            try:
                await asyncio.get_running_loop().run_in_executor(
                    None, get_auto_run_store().put, record
                )
            except Exception as exc:
                # The work happened and the verdicts are already in
                # `image_comparisons`. Losing this row loses the account of the
                # upload, not the findings.
                logger.warning("Could not record auto-watcher run %s: %s", visit.dh_id, exc)

    def _door_refusal(self, link: str, report) -> str:
        """The front door's sentence when it refused this upload, or "". Never raises.

        Only asked when the upload has no image id: a stored photograph passed.
        A link row that cannot be read is not a refusal -- the check goes on.
        """
        if getattr(report, "reference_image_id", None):
            return ""
        try:
            from app.core.url_record import get_url_record_store

            row = get_url_record_store().get(link)
        except Exception as exc:  # noqa: BLE001 -- a lookup must not stop the check
            logger.warning("Could not read the front door's answer for %s: %s", link, exc)
            return ""
        if row and str(row.get("status") or "") == "refused":
            return str(row.get("message") or "the front door refused it").strip()
        return ""

    def _open_review(self, image_id: str, comparison: str, visit: VisitDetail) -> None:
        """Put a flagged upload in front of head office. Never fatal.

        The same row `ingest_worker._open_review` opens for a photograph that came
        through the ingest queue, so head office sees one queue and not two. Both
        go through `ReviewStore.open`, which widens the reason on a row already
        waiting and refuses to reopen one already decided -- which is what makes
        this safe to call every time gate 3 re-runs over the same upload.

        Swallowed like every other record write on this path: the verdicts are
        already saved, and a queue row that could not be written must not fail an
        upload that has already been paid for.
        """
        settings = self.settings
        if not image_id:
            logger.warning(
                "Upload %s was flagged but carries no image id, so no review was opened",
                visit.dh_id,
            )
            return
        if not bool(getattr(settings, "review_queue_enabled", True)):
            logger.info("REVIEW_QUEUE_ENABLED is off, so no review row for %s", image_id)
            return
        if not record_db_enabled(settings):
            return
        try:
            from app.core.review_record import REASON_FRAUD, get_review_store

            get_review_store().open({
                "image_id": image_id,
                "reason": REASON_FRAUD,
                "comparison_id": comparison,
                "intake_id": "",
            })
        except Exception as exc:  # noqa: BLE001 -- the verdicts are already saved
            logger.warning("Could not open a head office review for %s: %s", image_id, exc)
            return
        try:
            from app.core.pipeline_record import STATE_IN_REVIEW, get_pipeline_store

            get_pipeline_store().mark(
                image_id,
                STATE_IN_REVIEW,
                source_url=visit.source_url or "",
                dh_id=visit.dh_id,
                dealer_id=visit.dealer_id or "",
                post_user=visit.post_user or "",
                visit_date=visit.visit_date or "",
            )
        except Exception as exc:  # noqa: BLE001 -- the review row is what matters
            logger.warning("Could not move %s to in_review: %s", image_id, exc)

    def _say(
        self,
        visit: VisitDetail,
        step: str,
        *,
        key: str = "",
        total: int = 0,
        report: Any = None,
    ) -> None:
        """Say which step of one upload is running, for the status endpoint.

        **The screen is the only thing watching this, and it can only see what
        the status says.** One upload is minutes of work -- an area scan, then
        an ingest each for the photographs nearby, then a comparison each -- and
        with a single "upload 14035172" for the whole of it the counters sit
        unchanged long enough to read as a hang. There is nothing else on screen
        to distinguish working from stuck, so the step has to be on the status.

        `key` is the same step in the fixed vocabulary of `_STEPS`, and `total`
        the units it will get through, where it has units at all. `report` hands
        over the object whose counters say how many of them are done -- given
        one, the count is read live rather than reported once at the end.
        """
        self.state.doing = f"upload {visit.dh_id} ({step})"
        self.state.step = key
        self.state.step_done = 0
        self.state.step_total = max(0, int(total))
        self.state.embed_report = report

    def _idle(self) -> None:
        """Nothing in flight: no step, and no bar for one."""
        self.state.step = ""
        self.state.step_done = 0
        self.state.step_total = 0
        self.state.embed_report = None

    async def _process(self, visit: VisitDetail, record: Dict[str, Any]) -> None:
        """Steps 2 to 4. Fills `record` in place."""
        link = (visit.source_url or "").strip()
        if not link:
            record["status"] = "no_circle"
            record["message"] = "The visit row carries no photograph link, so there is nothing to check."
            return
        if not visit.has_fix:
            # Not a failure: a visit logged without GPS is an ordinary row, and
            # there is genuinely no circle to draw around it. Centring on the
            # dealer's median instead would answer a question about somewhere
            # else -- see the module docstring on why the upload's own fix.
            record["status"] = "no_circle"
            record["message"] = (
                "This visit was logged without a GPS fix, so there is no place to search "
                "around it. It can still be compared by hand on Side by side."
            )
            return
        if not (visit.dealer_id or "").strip():
            record["status"] = "no_circle"
            record["message"] = "The visit row carries no dealer number, so no area could be searched."
            return

        loop = asyncio.get_running_loop()
        settings = self.settings
        ceiling = float(settings.auto_watcher_max_cost_per_upload)
        # Narrowed to what is left of the session, so the session limit holds
        # with the same pre-call arithmetic the per-upload one does. `_loop`
        # only starts an upload with something left, so this is never 0 -- which
        # `Budget` would read as no ceiling at all.
        left = self._session_left()
        if left != float("inf"):
            ceiling = left if ceiling <= 0 else min(ceiling, left)
        budget = Budget(
            ceiling, settings, with_scene=bool(settings.scene_analysis_enabled)
        )
        self._say(visit, "looking at what is filed nearby", key="circle")

        # --- 2. the circle, centred on this photograph ---------------------
        try:
            report = await loop.run_in_executor(
                None,
                lambda: plan_area(
                    visit.dealer_id,
                    self._radius,
                    # Every photograph in the circle, not a screenful. This only
                    # decides how much of the ranking is kept for the *place*
                    # bucket to choose from; what bounds the prompt is
                    # `CANDIDATE_MAX`, and the number of calls is one.
                    max(1, int(settings.auto_watcher_max_neighbours) * 4),
                    latitude=visit.latitude,
                    longitude=visit.longitude,
                    reference_url=link,
                    sort_by="distance",
                    allow_embed=True,
                    # A decoy's photograph is deliberately not one of this
                    # dealer's visits -- that is what makes it a decoy. On the
                    # live table it always is one, and a link that is not stays
                    # the refusal it has always been.
                    foreign_reference=(self.state.source or "live").strip().lower() == "decoy",
                ),
            )
        except AreaSearchError as exc:
            record["status"] = "no_circle"
            record["message"] = str(exc)
            return

        record["in_radius"] = report.in_radius
        record["already_indexed"] = report.scored

        # --- 3. fill in what the corpus is missing -------------------------
        #
        # Capped, and the cap is on *time* rather than on money -- see
        # AUTO_WATCHER_MAX_EMBEDS. The circle round a busy dealer can hold
        # hundreds of photographs the corpus has never read, each one an S3
        # download and a vision probe that retries when the answer truncates, and
        # a watcher that spends half an hour on its first upload has stopped
        # being a watcher. What is left unread is reported rather than dropped:
        # `embed_skipped` carries it onto the row.
        # Before the allowance is counted, because this decides what is eligible
        # to be paid for at all and the allowance only decides how much of the
        # eligible list fits. Filtering after would spend the allowance on
        # photographs that are then dropped from the verdict anyway.
        report.missing_links = await self._links_of_kind(report.missing_links, record)
        allowance = max(0, int(settings.auto_watcher_max_embeds))
        wanted = len(report.missing_links)
        if wanted and allowance:
            from app.core.area_embed import embed_missing

            over = report.missing_links[allowance:]
            report.missing_links = report.missing_links[:allowance]
            self._say(
                visit,
                f"adding {len(report.missing_links)} photo(s) nearby",
                key="adding",
                total=len(report.missing_links),
                report=report,
            )
            await embed_missing(report, ceiling, concurrency=1, budget=budget)
            # The report keeps its counters after this returns, and the next
            # steps have none of their own, so the reference is dropped here --
            # left in place it would keep reporting a finished step's count.
            self.state.embed_report = None
            # Put back what was never attempted, and count it. `embed_missing`
            # works out `embed_skipped` from the list it was handed, so the ones
            # held back before it ran are invisible to it -- without this the row
            # would report a circle fully read when most of it was never opened.
            report.missing_links = report.missing_links + over
            report.embed_skipped = int(report.embed_skipped or 0) + len(over)
            self.state.spent_usd = self.state.settled_usd + budget.spent
            report = await loop.run_in_executor(None, score_candidates, report)
        elif wanted:
            # The allowance is zero: judge against what is already there. Not a
            # failure and not silence -- the count still reaches the row.
            report.embed_skipped = wanted

        report = await loop.run_in_executor(None, rank_area, report)
        record["embedded"] = report.embedded
        record["embed_reused"] = report.embed_reused
        record["embed_failed"] = report.embed_failed
        record["embed_skipped"] = report.embed_skipped
        record["cost_usd"] = round(budget.spent, 8)

        # --- the front door said no ----------------------------------------
        #
        # A photograph gate 2 refused is held: it was not stored, so it has no
        # image id and nothing to be compared by. Judging it anyway spent a call
        # on a "no evidence" about nothing, and wrote that verdict where a
        # reviewer would read it. It stops here, as it does on the ingest route.
        held = await loop.run_in_executor(None, self._door_refusal, link, report)
        if held:
            record["status"] = "held"
            record["message"] = f"Held at the front door, so it was not judged: {held}"[:500]
            return

        # --- 4. pick what to judge it against ------------------------------
        #
        # Four ways of looking, not one circle: the account's own visits, the
        # visits closest in time, the circle this search already ranked, and the
        # closest matches in the WHOLE corpus. That last one is the reason a
        # photograph reused forty kilometres away is found at all -- no geofence
        # can see it. See `app/core/candidates.py`.
        #
        # Nothing here spends: every vector and every questionnaire it reads back
        # was bought when its image was ingested.
        self._say(visit, "picking what to compare against", key="picking")
        found = await loop.run_in_executor(
            None,
            lambda: gather(
                link,
                report.reference_image_id,
                dealer_id=visit.dealer_id,
                latitude=visit.latitude,
                longitude=visit.longitude,
                visit_date=visit.visit_date,
                post_user=visit.post_user,
                report=report,
                # The last of the three gates. The first two decide what is
                # picked up and what is paid for; this one decides what the
                # verdict is actually set against, and it is the only one that
                # catches a neighbour the corpus already held.
                account_type_id=self._account_kind(),
                settings=settings,
            ),
        )
        record["candidates"] = len(found.candidates)
        # The names every screen will want for this upload and what it was set
        # against, fetched into our copy of the CRM in the background now rather
        # than by the first page that shows them.
        from app.core import crm_directory

        crm_directory.enqueue(
            dealers=[visit.dealer_id] + [one.dealer_id for one in found.candidates],
            users=[visit.post_user] + [one.post_user for one in found.candidates],
        )

        # The 59 answers for the best few candidates that have only a vector --
        # the backlog is stored vector-only. Inside this upload's ceiling, and
        # each one is bought once for every later check. See candidate_reads.
        unread = [one for one in found.candidates if not one.read]
        if unread and int(getattr(settings, "candidate_read_on_demand", 0) or 0) > 0:
            from app.core.candidate_reads import read_unread

            self._say(visit, "reading the photos it will be compared with", key="picking")
            left = max(0.0, ceiling - budget.spent) if ceiling > 0 else 0.0
            read = await read_unread(found, settings=settings, max_cost=left)
            budget.spent_usage = budget.spent_usage + read
            self.state.spent_usd = self.state.settled_usd + budget.spent

        if not found.candidates:
            record["status"] = "done" if report.in_radius else "no_circle"
            record["compared"] = 0
            record["judged"] = 0
            record["flagged"] = 0
            record["message"] = (
                f"Nothing else the corpus holds was picked by any of the four ways of "
                f"looking around this photograph, so there was nothing to compare it "
                f"against."
                if not report.in_radius
                else
                f"{report.in_radius} visit(s) are within {self._radius:.0f} m but none of "
                f"them could be read, so there was nothing to compare against."
            )
            return

        # --- 5. the cosines. Free, and every pair gets one -----------------
        #
        # One `Comparison` per candidate so every pair is a saved row with a
        # verdict, exactly as before. What changed is that only ONE of them is
        # decided by a model; the rest keep the band, which is what this screen
        # showed before layer three existed and costs nothing.
        self._say(
            visit,
            f"comparing {len(found.candidates)} nearby",
            key="comparing",
            total=len(found.candidates),
        )
        results: Dict[str, Comparison] = {}
        for candidate in found.candidates:
            try:
                results[candidate.source_url] = await loop.run_in_executor(
                    None,
                    lambda other=candidate.source_url: compare_pair(
                        link, other, dealer_id=visit.dealer_id
                    ),
                )
            except ComparisonError as exc:
                logger.warning("Auto watcher could not compare %s with %s: %s", link, exc, exc)
            # Counted whether it compared or failed: this says how far down the
            # list it has got, not how many of them worked.
            self.state.step_done += 1

        # --- 6. ONE judgement over the whole list --------------------------
        #
        # The ceiling once, before the call, because a request in flight cannot
        # be recalled -- `app/core/budget.py`'s whole argument. It used to be
        # checked fifteen times because there used to be fifteen calls.
        ask = bool(settings.auto_watcher_judge) and judge_enabled(settings)
        stopped = False
        judgement = None
        if ask:
            worst = worst_case_cost(settings, candidates=len(found.candidates))
            if ceiling > 0 and budget.committed + worst > ceiling:
                stopped = True
            else:
                self._say(visit, "asking for a verdict", key="judging")
                judgement = await judge_upload(found, settings=settings)
                # Recorded whatever the answer was: a call that was made and
                # could not answer still cost what it cost.
                budget.spent_usage = budget.spent_usage + judgement.usage
                self.state.spent_usd = self.state.settled_usd + budget.spent

        named = _named_url(found, judgement)
        judged = 1 if judgement is not None and judgement.answered else 0
        flagged = 0
        if judgement is not None and judgement.answered and judgement.flagged:
            flagged = 1
            # On the session counter as it is found, not when the upload ends: a
            # flag is the one thing somebody is watching for. `_handle` settles
            # the total afterwards.
            self.state.flagged += 1

        # --- 7. write every pair, judge the one that was judged ------------
        compared = 0
        ids: List[str] = []
        worst_verdict: Optional[str] = None
        worst_fraud: Optional[str] = None
        top_similarity: Optional[float] = None
        stage: Optional[str] = None

        for candidate in found.candidates:
            result = results.get(candidate.source_url)
            if result is None:
                continue
            compared += 1
            if named is not None and candidate.source_url == named:
                apply_judgement(result, judgement)

            # `auto` rather than a person's name. The reviewer column is who
            # decided, and a screen that showed a blank there could not tell a
            # verdict nobody has looked at from one somebody signed off.
            if record_db_enabled(settings):
                try:
                    await loop.run_in_executor(
                        None,
                        save_comparison,
                        result,
                        "auto",
                        f"found automatically from upload {visit.dh_id}",
                    )
                except Exception as exc:
                    logger.warning("Could not save an auto comparison: %s", exc)
            ids.append(comparison_id(result.left_url, result.right_url))

            # The strongest finding so far, so the worklist can be ordered
            # without reading every verdict of every upload back.
            if worst_verdict is None or _rank(result.verdict, _VERDICT_RANK) < _rank(
                worst_verdict, _VERDICT_RANK
            ):
                worst_verdict = result.verdict
            if result.similarity is not None and (
                top_similarity is None or result.similarity > top_similarity
            ):
                top_similarity = result.similarity

        if judgement is not None and judgement.answered:
            stage = judgement.get("stage") or None
            worst_fraud = judgement.fraud

        record["compared"] = compared
        record["judged"] = judged
        record["flagged"] = flagged
        record["comparison_ids"] = ids
        record["worst_verdict"] = worst_verdict
        record["worst_fraud"] = worst_fraud
        record["top_similarity"] = top_similarity
        record["stage"] = stage
        record["cost_usd"] = round(budget.spent, 8)
        record["status"] = "stopped" if stopped else "done"
        if flagged:
            # A flagged upload goes in front of a person, exactly as one released
            # past the door does. Gate 3 on the ingest queue has always opened
            # this row; the watcher never did, so every pair it flagged was drawn
            # on the Verdict screen and reached nobody's queue.
            #
            # The pair the model named, where it named one: `ids` is in candidate
            # order, so the named link's own id is the row the reviewer should
            # open. Blank rather than a pair the finding was not about --
            # `image_reviews` is keyed on the photograph for that reason.
            named_id = ""
            if named is not None:
                named_id = comparison_id(link, named)
            await loop.run_in_executor(
                None,
                self._open_review,
                report.reference_image_id or "",
                named_id,
                visit,
            )
        record["message"] = _message(
            self._radius, report, found, compared, judgement, flagged, stopped
        ) + _kind_note(record)


def _named_url(found, judgement) -> Optional[str]:
    """The link of the candidate the model pointed at, or None.

    One verdict per upload means one pair carries it. The other pairs are saved
    with the band their cosine reached, which is the pre-layer-three answer and
    is free -- not a blank, and not last press's verdict.
    """
    if judgement is None or not judgement.answered or judgement.candidate is None:
        return None
    return next(
        (one.source_url for one in found.candidates if one.index == judgement.candidate),
        None,
    )

    # Set by `start`, read by `_process`. Held on the instance rather than passed
    # down because it is one value for the whole watching session -- a circle
    # that changed size halfway through a session would make two rows of the same
    # table mean different things.
    _radius: float = 300.0


def _message(
    radius: float,
    report,
    found,
    compared: int,
    judgement,
    flagged: int,
    stopped: bool,
) -> str:
    """One sentence saying what happened to this upload."""
    parts = [
        f"{report.in_radius} visit(s) within {radius:.0f} m; "
        f"{report.embedded} were added to the corpus for this check"
        if report.embedded
        else f"{report.in_radius} visit(s) within {radius:.0f} m, all already in the corpus"
    ]
    if report.embed_reused:
        parts.append(
            f"{report.embed_reused} turned out to be photographs the corpus already held "
            f"under another link, so nothing was bought for them"
        )
    parts.append(f"{compared} compared against this one")
    if found.dropped_unread:
        parts.append(
            f"{found.dropped_unread} more were picked out of the visit table but have never "
            f"been read into the corpus"
        )
    if judgement is None:
        parts.append("no model verdict was asked for")
    elif judgement.by_identity:
        what = (
            "the same photograph edited, by its pixels" if judgement.by_pixels
            else "byte-for-byte the same file"
        )
        parts.append(
            f"candidate {judgement.candidate} is {what}, so the verdict was settled without "
            f"a model call"
        )
    elif getattr(judgement, "model", "") == "rules":
        parts.append("the AI judge gave no verdict, so the rules alone decided")
    elif judgement.answered:
        parts.append(
            f"one verdict over all {judgement.neighbours_read} of them"
            + (f", on candidate {judgement.candidate}" if judgement.candidate else
               ", which named none of them")
        )
    else:
        parts.append(f"no model verdict: {judgement.unavailable}")
    named = flagging_rules(judgement)
    parts.append(
        ("it came back flagged" + (f" on {named}" if named else ""))
        if flagged else "nothing came back flagged"
    )
    if stopped:
        parts.append("the cost ceiling refused the verdict")
    if report.embed_skipped:
        parts.append(f"{report.embed_skipped} were left unembedded by the ceiling")
    return ". ".join(parts).replace("..", ".") + "."


def _kind_note(record: Dict[str, Any]) -> str:
    """One clause about neighbours left out for their account kind, or nothing.

    Appended rather than folded into `_message` so the sentence reads the same
    for a deployment with no filter set, which is most of the ones the wording
    was written against.
    """
    dropped = int(record.get("embed_wrong_kind") or 0)
    if not dropped:
        return ""
    return (
        f" {dropped} more nearby were not read at all: their account is not the kind this "
        f"check looks at."
    )


_watcher: Optional[AutoWatcher] = None


def get_watcher() -> AutoWatcher:
    global _watcher
    if _watcher is None:
        _watcher = AutoWatcher()
    return _watcher


def reset_watcher() -> None:
    """Drop the cached watcher. Used by tests and on config change."""
    global _watcher
    _watcher = None
