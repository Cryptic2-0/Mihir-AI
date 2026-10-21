"""Queue switches and caps, read live from config-manager (fake transport)."""
import httpx

from app.core.queue_switches import QueueSwitches

P = "py-image-analysis.v1."


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(values, clock=None, fail=None):
    """values: full key -> value. fail: a mutable list; truthy makes the transport raise."""
    fail = fail if fail is not None else []

    def handler(request: httpx.Request) -> httpx.Response:
        if fail:
            raise httpx.ConnectError("down")
        key = request.url.params.get("key")
        return httpx.Response(200, json={"key": key, "value": values.get(key)})

    return QueueSwitches(
        url="http://config-manager.test",
        transport=httpx.MockTransport(handler),
        clock=clock or Clock(),
    )


def test_true_means_on_and_anything_else_off():
    for raw, expected in (("TRUE", True), ("on", True), ("1", True), ("yes", True),
                          ("0", False), ("no", False), ("maybe", False)):
        sw = make({P + "queueIntakeEnabled": raw})
        assert sw.enabled("intake") is expected, raw


def test_unset_is_off():
    st = make({}).state("verdict")
    assert st["enabled"] is False
    assert st["source"] == "unset"


def test_an_outage_keeps_the_last_value():
    clock, fail = Clock(), []
    sw = make({P + "queueStageEnabled": "true"}, clock=clock, fail=fail)
    assert sw.state("stage")["source"] == "config-manager"
    fail.append(1)
    clock.now += 31
    st = sw.state("stage")
    assert st["enabled"] is True
    assert st["source"] == "stale"


def test_never_read_outage_reports_unreachable():
    sw = make({}, fail=[1])
    st = sw.state("intake")
    assert st["enabled"] is False
    assert st["source"] == "unreachable"


def test_value_is_read_again_after_30_seconds():
    clock, values = Clock(), {P + "queueIntakeEnabled": "true"}
    sw = make(values, clock=clock)
    assert sw.enabled("intake") is True
    values[P + "queueIntakeEnabled"] = "false"
    clock.now += 29
    assert sw.enabled("intake") is True
    clock.now += 2
    assert sw.enabled("intake") is False


def test_reads_use_a_short_timeout_and_do_not_hold_the_lock():
    seen = []
    sw_box = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        # The network call must run with the cache lock free.
        assert sw_box[0]._lock.acquire(blocking=False)
        sw_box[0]._lock.release()
        return httpx.Response(200, json={"key": "k", "value": None})

    sw = QueueSwitches(url="http://config-manager.test",
                       transport=httpx.MockTransport(handler), clock=Clock())
    sw_box.append(sw)
    sw.enabled("intake")
    assert seen
    for t in seen:
        assert t["connect"] <= 1.0 and t["read"] <= 2.0


def test_caps_default_and_parse():
    sw = make({})
    assert sw.cap_inr("intake") == 400.0
    assert sw.cap_inr("verdict") == 1000.0
    assert sw.cap_inr("stage") is None
    sw = make({P + "queueIntakeDailyCapInr": "250"})
    assert sw.cap_inr("intake") == 250.0
    assert make({P + "queueIntakeDailyCapInr": "junk"}).cap_inr("intake") == 400.0
    assert make({}).state("intake")["cap_inr"] == 400.0


# --- the status screen's read: never waits on config-manager ----------------------
#
# `/queues` made about five switch reads in series, each able to block for ~9 s on
# a slow config-manager. `peek` hands back what the workers last read.


def counting(values, clock):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key")
        calls.append(key)
        return httpx.Response(200, json={"key": key, "value": values.get(key)})

    sw = QueueSwitches(url="http://config-manager.test",
                       transport=httpx.MockTransport(handler), clock=clock)
    return sw, calls


def test_peek_never_calls_config_manager_once_a_value_is_held():
    clock = Clock()
    sw, calls = counting({P + "queueIntakeEnabled": "true",
                          P + "queueIntakeDailyCapInr": "250"}, clock)
    sw.state("intake")  # what a worker's tick reads
    held = len(calls)
    clock.now += 45  # past the TTL: `state` would go out again, `peek` must not

    st = sw.peek("intake")

    assert len(calls) == held
    assert st == {"enabled": True, "source": "config-manager", "cap_inr": 250.0}


def test_peek_reads_live_only_when_nothing_was_ever_read():
    sw, calls = counting({P + "queueVerdictEnabled": "on"}, Clock())

    st = sw.peek("verdict")

    assert calls[0] == P + "queueVerdictEnabled" and P + "queueVerdictDailyCapInr" in calls
    assert st["enabled"] is True and st["cap_inr"] == 1000.0
    asked = len(calls)
    assert sw.peek("verdict") == st and len(calls) == asked  # held now


def test_peek_marks_a_value_nobody_refreshed_as_stale():
    """The workers re-read every 30 s; a value twice that old was not refreshed."""
    clock = Clock()
    sw, calls = counting({P + "queueStageEnabled": "true"}, clock)
    sw.state("stage")
    clock.now += 61

    st = sw.peek("stage")

    assert len(calls) == 1
    assert (st["enabled"], st["source"]) == (True, "stale")


def test_a_slow_switch_read_is_logged(caplog):
    import logging

    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.now += 1.5  # config-manager took a second and a half
        return httpx.Response(200, json={"key": "k", "value": "true"})

    sw = QueueSwitches(url="http://config-manager.test",
                       transport=httpx.MockTransport(handler), clock=clock)
    with caplog.at_level(logging.WARNING, logger="app.core.queue_switches"):
        sw.state("stage")

    slow = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(slow) == 1
    assert "queueStageEnabled" in slow[0] and "1.5" in slow[0]


def test_slow_switch_reads_are_logged_at_most_once_a_minute(caplog):
    """An outage makes every read slow; one line a minute, with a count, not one per key
    every 30 s."""
    import logging

    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.now += 1.5
        return httpx.Response(200, json={"key": "k", "value": "true"})

    sw = QueueSwitches(url="http://config-manager.test",
                       transport=httpx.MockTransport(handler), clock=clock)
    with caplog.at_level(logging.WARNING, logger="app.core.queue_switches"):
        sw.state("stage")      # logged
        clock.now += 31
        sw.state("stage")      # 32.5 s later: held back
        clock.now += 31
        sw.state("stage")      # 65 s after the first: logged, with the one held back

    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 2
    assert "1 more" in lines[1] and "1 more" not in lines[0]


def test_a_quick_switch_read_is_not_logged(caplog):
    import logging

    with caplog.at_level(logging.WARNING, logger="app.core.queue_switches"):
        make({P + "queueStageEnabled": "true"}).state("stage")
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]
