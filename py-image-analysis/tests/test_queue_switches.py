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
