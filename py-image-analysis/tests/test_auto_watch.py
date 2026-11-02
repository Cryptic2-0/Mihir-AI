"""The auto watcher's old routes, answered from the step queues.

The inline watcher these routes used to start, stop and report on is deleted;
the three step queues do its work. What is pinned here is what the console still
reads: `/auto/status` and `/auto/runs` keep their shape, `/auto/start` and
`/auto/stop` refuse with a 409 naming the switches, and the account-kind label
never makes a status wait on the visit database.
"""
import pytest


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
    # Off in the suite, so the judge is not asked.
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
    monkeypatch.setattr(module, "account_kind", lambda settings: 10)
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
    monkeypatch.setattr(module, "account_kind", lambda settings: 10)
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


def test_the_status_says_the_session_limit(client, quiet_queues):
    body = client.get("/api/v1/auto/status").json()
    assert body["max_session_usd"] == 5.0


# --- the status is the queues', with no watcher behind it ---------------------------


# Every key the console's watcher light and the Pipeline screen read, exactly as the
# route answered while the old watcher module still existed. A key gained or lost is
# a screen that breaks, so the set is pinned whole.
STATUS_KEYS = {
    "account_type_id", "account_type_title", "behind", "candidate_max",
    "candidate_nearest_date", "candidate_nearest_match", "candidate_nearest_place",
    "candidate_same_dealer", "current_dh_id", "detected", "doing", "error", "failed",
    "flagged", "judging", "last_poll_at", "last_upload_at", "max_cost_per_upload",
    "max_embeds", "max_neighbours", "max_session_usd", "message", "poll_interval_s",
    "polls", "processed", "radius_m", "running", "saving", "skipped", "source",
    "source_dh_id", "source_newest_at", "spent_usd", "started_at", "step", "step_done",
    "step_share", "step_total", "stopped_at", "watermark",
}

ALL_OFF = ("The feeder is stopped, so no new CRM visits are picked up. "
           "All three queues are off. Switch them on in config-manager.")


class _NoRuns:
    def all(self, *args):
        return []

    def count(self, *args):
        return 0

    def fraud_mix(self, *args):
        return []


def test_auto_status_reads_the_queues_without_a_watcher(client, quiet_queues, monkeypatch):
    """`/auto/status` and `/auto/runs` answer as they always did, off the queues.

    The old inline watcher is gone, so nothing here may reach for one. The settings
    fields still carry the deployment's values, the account kind comes from the
    feeder's rule, and every field the watcher used to fill is idle.
    """
    import time

    import app.api.v1.endpoints.auto as module
    from app.config import get_settings
    from app.core.feeder import account_kind
    from app.core.judgement import judge_enabled

    assert not hasattr(module, "get_watcher"), "the status must not consult a watcher"
    settings = get_settings()
    kind = account_kind(settings)
    # The label is read off the visit database on a thread; known already here.
    monkeypatch.setattr(module, "_KIND_TITLES", {kind: "IHB OWNER"})
    monkeypatch.setattr(module, "_KIND_TITLES_ASKED_AT", time.monotonic())
    monkeypatch.setattr(module, "get_auto_run_store", lambda: _NoRuns())
    monkeypatch.setattr(module, "record_db_enabled", lambda settings=None: True)

    body = client.get("/api/v1/auto/status").json()

    assert set(body) == STATUS_KEYS
    assert body == {
        # The deployment's settings, as a stopped watcher reported them.
        "radius_m": float(settings.auto_watcher_radius_m),
        "candidate_same_dealer": settings.candidate_same_dealer,
        "candidate_nearest_date": settings.candidate_nearest_date,
        "candidate_nearest_place": settings.candidate_nearest_place,
        "candidate_nearest_match": settings.candidate_nearest_match,
        "candidate_max": settings.candidate_max,
        "poll_interval_s": float(settings.auto_watcher_poll_interval_s),
        "max_neighbours": settings.auto_watcher_max_neighbours,
        "max_embeds": settings.auto_watcher_max_embeds,
        "max_cost_per_upload": float(settings.auto_watcher_max_cost_per_upload),
        "max_session_usd": float(settings.auto_watcher_max_session_usd),
        "account_type_id": kind,
        "account_type_title": "IHB OWNER",
        "judging": bool(settings.auto_watcher_judge) and judge_enabled(settings),
        "saving": True,
        # The queues: every switch off and nothing queued.
        "running": False, "source": "live", "watermark": None, "polls": 0,
        "detected": 0, "behind": 0, "failed": 0, "spent_usd": 0.0,
        "current_dh_id": None, "last_poll_at": None, "error": "",
        "doing": ALL_OFF, "message": ALL_OFF,
        # What only the old watcher could fill, neutral.
        "processed": 0, "flagged": 0, "skipped": 0, "step": "", "step_done": 0,
        "step_total": 0, "step_share": None, "started_at": None, "stopped_at": None,
        "last_upload_at": None, "source_newest_at": None, "source_dh_id": None,
    }

    runs = client.get("/api/v1/auto/runs").json()
    assert runs["runs"] == [] and runs["saving"] is True
    assert runs["watcher"] == body


def test_the_old_watcher_is_gone():
    """`app.core.auto_watch` is deleted, or at least holds no `AutoWatcher`."""
    import importlib

    try:
        module = importlib.import_module("app.core.auto_watch")
    except ModuleNotFoundError:
        return
    assert not hasattr(module, "AutoWatcher")
