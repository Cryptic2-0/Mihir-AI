"""Tests for the config-manager client.

The transport is faked throughout: config-manager lives on the private network
(`.prv.`), so a test that really called it would pass on a VPN and fail in CI for
a reason that has nothing to do with the code.

What is under test is the part that is easy to get wrong and invisible when it
is: the three-scope fallback, the fact that a missing key is a 200 with a null
body rather than a 404, that a masked secret stays masked, and that an outage
returns rather than raises.
"""
import httpx
import pytest

from app.core import config_manager as cm


def store(responses, prefix="svc.v1"):
    """A KvStore whose transport answers from `responses` (full key -> value).

    Anything not in the mapping answers the way the real server does for a key
    that does not exist: 200, with `"value": null`.
    """
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key")
        seen.append(key)
        return httpx.Response(200, json={"key": key, "value": responses.get(key)})

    kv = cm.KvStore(
        service_prefix=prefix,
        url="http://config-manager.test",
        transport=httpx.MockTransport(handler),
    )
    kv.seen = seen
    return kv


def test_anthropic_key_is_a_config_manager_key():
    assert cm.CONFIG_KEYS["ANTHROPIC_API_KEY"] == "anthropicApiKey"


def test_scoped_key_wins_over_global():
    kv = store({
        "svc.v1.dbHost": "scoped-host",
        "global.v1.dbHost": "versioned-global",
        "global.dbHost": "plain-global",
    })
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "scoped-host"}
    # The scoped key answered, so the two global scopes were never asked for.
    assert kv.seen == ["svc.v1.dbHost"]


def test_falls_through_to_versioned_then_plain_global():
    kv = store({"global.v1.dbHost": "versioned-global", "global.dbHost": "plain-global"})
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "versioned-global"}
    assert kv.seen == ["svc.v1.dbHost", "global.v1.dbHost"]

    kv = store({"global.dbHost": "plain-global"})
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "plain-global"}
    assert kv.seen == ["svc.v1.dbHost", "global.v1.dbHost", "global.dbHost"]


def test_missing_everywhere_is_none_not_an_error():
    """A key absent from all three scopes is a null value, not an exception.

    The server answers 200 with `"value": null` rather than 404 — measured
    against stage. If it ever starts 404ing, `_fetch` raises, the loop is
    abandoned at the first candidate and the global scopes stop being consulted;
    this test is what would catch that.
    """
    kv = store({})
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": None}
    assert kv.seen == ["svc.v1.dbHost", "global.v1.dbHost", "global.dbHost"]


def test_empty_string_is_treated_as_absent():
    """A blank value falls through — global_config.sql commits blank rows.

    The seed file registers every key with an empty `value`, so a service whose
    row exists but was never filled in must keep falling through to `global.*`
    rather than resolving to ''.
    """
    kv = store({"svc.v1.dbHost": "", "global.dbHost": "plain-global"})
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "plain-global"}


def test_outage_returns_rather_than_raises():
    """config-manager being down must not stop the process from starting."""
    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    kv = cm.KvStore(
        service_prefix="svc.v1",
        url="http://config-manager.test",
        transport=httpx.MockTransport(dead),
    )
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": None}


def test_stale_value_survives_a_later_outage():
    """Once a value has been read, an outage returns it rather than nothing."""
    state = {"up": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if not state["up"]:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json={"key": "svc.v1.dbHost", "value": "scoped-host"})

    kv = cm.KvStore(
        service_prefix="svc.v1",
        url="http://config-manager.test",
        transport=httpx.MockTransport(handler),
    )
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "scoped-host"}

    state["up"] = False
    kv._cache.clear()  # force a re-fetch; the stale map is what must answer
    assert kv.init({"DB_HOST": "dbHost"}) == {"DB_HOST": "scoped-host"}


def test_secrets_are_masked_in_the_boot_log(monkeypatch):
    monkeypatch.delenv("KVSTORE_LOG_VALUES", raising=False)
    shown = cm._display("dbPassword", "hunter2-hunter2")
    assert "hunter2" not in shown
    assert "15 chars" in shown
    # Non-secret names are shown in full — the point of the log is to say which
    # host it actually got.
    assert cm._display("dbHost", "13.204.207.246") == repr("13.204.207.246")


def test_raw_unmasks_for_debugging(monkeypatch):
    monkeypatch.setenv("KVSTORE_LOG_VALUES", "raw")
    assert "hunter2-hunter2" in cm._display("dbPassword", "hunter2-hunter2")


@pytest.mark.parametrize(
    "app_env,expected",
    [
        (None, cm.STAGE_URL),
        ("stage", cm.STAGE_URL),
        ("development", cm.STAGE_URL),
        ("prod", cm.PROD_URL),
        ("production", cm.PROD_URL),
    ],
)
def test_environment_selects_the_right_server(monkeypatch, app_env, expected):
    """Unset means stage. Reaching prod config takes saying so."""
    monkeypatch.delenv("CONFIG_MANAGER_URL", raising=False)
    monkeypatch.delenv("NODE_ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    if app_env is not None:
        monkeypatch.setenv("APP_ENV", app_env)
    assert cm.base_url() == expected


def test_config_from_env_skips_the_fetch(monkeypatch):
    monkeypatch.setenv("CONFIG_FROM_ENV", "true")
    monkeypatch.setattr(cm, "_has_loaded", False)
    monkeypatch.setattr(cm, "_loaded", {})

    def explode(*a, **k):
        raise AssertionError("config-manager was called despite CONFIG_FROM_ENV=true")

    monkeypatch.setattr(cm.KvStore, "init", explode)
    assert cm.load_into_environment() == {}


def test_every_mapped_key_is_a_real_settings_field():
    """CONFIG_KEYS names environment variables Settings actually reads.

    A typo here is silent: the value is fetched, written to os.environ under a
    name nothing looks up, and the setting keeps its default. Settings has no
    env_prefix and no aliases on these fields, so the variable name is just the
    field name uppercased.
    """
    from app.config import Settings

    fields = {name.upper() for name in Settings.model_fields}
    unknown = sorted(set(cm.CONFIG_KEYS) - fields)
    assert unknown == [], f"CONFIG_KEYS names no such setting: {unknown}"
