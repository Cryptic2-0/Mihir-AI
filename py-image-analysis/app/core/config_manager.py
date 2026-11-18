"""config-manager client: the fleet's configuration source, read at boot.

A port of `uzi-node-core`'s `kvstore` (kvstore/index.js) so this service takes its
credentials the same way every SSML service does, rather than from a `.env` file
that has to be copied onto each host.

The protocol, as the Node client uses it and as measured against the stage server:

    GET http://config-manager.prv.api.stage.buildyn.com/v1/config/get-value?key=<key>
    -> 200 {"key": "<key>", "value": "db.prv.stage.buildyn.com"}

No authentication -- the host is on the private network (`.prv.`) and unreachable
from outside it. A key that does not exist is **not** a 404: the server answers 200
with `"value": null`, which is what makes the fallback chain below a plain loop
rather than exception handling.

Each name is looked up in three scopes, first non-null wins:

    <service prefix>.<key>   py-image-analysis.v1.dbHost
    global.v1.<key>
    global.<key>             e.g. global.dbHost = the shared CRM MySQL host

`load_into_environment()` writes what it finds into `os.environ` **before**
`app.config.Settings` is constructed. That is the whole integration: the 187
existing settings fields keep reading the environment exactly as they always have,
and nothing downstream needs to know config-manager exists. It also fixes the
precedence to match the Node services -- config-manager beats `.env`, because
os.environ beats an env_file in pydantic-settings.

Nothing here raises. A config-manager outage must not stop the process: the
service should come up and fail loudly on the specific credential it lacks (a
missing GEMINI_API_KEY is already a hard error in Settings), not vanish behind a
network timeout at import.
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional, Tuple

import httpx

STAGE_URL = "http://config-manager.prv.api.stage.buildyn.com"
PROD_URL = "http://cm01.prv.api.buildyn.com"

# Matches the Node client. The cache is only meaningful for a long-lived process
# that re-reads config; this service reads once at boot, so it mostly serves the
# retry path (ask again after the TTL, in case the value was fixed).
CACHE_TTL_SECONDS = 60.0
REQUEST_TIMEOUT_SECONDS = 5.0

SERVICE_PREFIX = "py-image-analysis.v1"

# Local environment-variable name -> the camelCase key under SERVICE_PREFIX.
#
# Only credentials and endpoints live here. The other ~175 fields in
# app/config.py are tuning constants -- thresholds, model names, feature flags --
# which belong with the code that was tested against them, not in a database
# where they can be changed without a deploy or a test run.
#
# Adding a key means adding a row in setup/db_scripts/global_config.sql *and* a
# line here; neither alone does anything.
CONFIG_KEYS: Dict[str, str] = {
    # Gemini: embeddings and the vision probe. The one credential with no
    # default anywhere -- Settings refuses to construct without it.
    "GEMINI_API_KEY": "geminiApiKey",
    # Anthropic: every model call (questionnaires, checks, the judge) when its
    # model is a `claude-*` one, which is the default. Settings refuses to
    # construct without it while any step is on Claude.
    "ANTHROPIC_API_KEY": "anthropicApiKey",
    # The record database (PostgreSQL): URL log, match log, scene log, verdicts,
    # and the vectors themselves. Ours, written to.
    "RECORD_DB_HOST": "recordDbHost",
    "RECORD_DB_PORT": "recordDbPort",
    "RECORD_DB_USER": "recordDbUser",
    "RECORD_DB_PASSWORD": "recordDbPassword",
    "RECORD_DB_NAME": "recordDbName",
    # The visit database (MySQL): the CRM's dealerhistory. Somebody else's, read
    # only. These resolve through `global.dbHost` and friends when this service
    # has no scoped value of its own, which is how every service reaches the
    # shared CRM database.
    "DB_HOST": "dbHost",
    "DB_PORT": "dbPort",
    "DB_USER": "dbUser",
    "DB_PASSWORD": "dbPassword",
    "DB_NAME": "dbName",
    # The shared stage Redis, under the name the other services read it by
    # (`global.redis.server.url`, the CAS and Document Manager too). Its URL names
    # no database, so `redisDb` -- py-ai-pjp's spelling -- picks ours; unset, it
    # is REDIS_DB's default of 4. See app/core/cache.py.
    "REDIS_URL": "redis.server.url",
    "REDIS_DB": "redisDb",
    # Reupload policy for a refused photograph, tuned by operations without a
    # deploy. Missing keys fall back to the defaults in app/config.py.
    "REUPLOAD_MAX_ATTEMPTS": "reuploadMaxAttempts",
    "REUPLOAD_WINDOW_MINUTES": "reuploadWindowMinutes",
    # Lanes per step queue, tuned by operations without a code change (read at
    # boot, so a restart takes them up). Missing keys fall back to app/config.py.
    "QUEUE_LANES_INTAKE": "queueLanesIntake",
    "QUEUE_LANES_VERDICT": "queueLanesVerdict",
    "QUEUE_LANES_STAGE": "queueLanesStage",
    # Out-of-turn checks (the app's own submit) running at once in a process;
    # read at boot like the lanes.
    "VISIT_CHECK_CONCURRENCY": "visitCheckConcurrency",
    # NOT here: STAGE_DB_*, the per-floor stage readings. No environment has ever
    # set them, so all five resolved to <missing> on every boot and the fallback in
    # Settings (`_stage_db_fallback`) pointed stage readings at the record database
    # -- which is where they are in fact stored. Five keys fetched across three
    # scopes each is fifteen requests and five alarming log lines to arrive at the
    # default. Give the stage readings a database of their own and they come back,
    # as a row here and a line in global_config.sql.
}

_SENSITIVE_HINTS = (
    "password", "passwd", "secret", "token", "apikey", "api_key",
    "auth", "credential", "privatekey",
)


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(hint in lowered for hint in _SENSITIVE_HINTS)


def _display(key: str, value: Optional[str]) -> str:
    """Render a value for the boot log: always shows presence, masks secrets.

    These lines go to stdout and on to CloudWatch, so a plaintext database
    password here is a real leak. KVSTORE_LOG_VALUES=raw unmasks them while
    debugging, matching the Node client's escape hatch.
    """
    if value is None:
        return "<missing>"
    if value == "":
        return "<empty>"
    if os.environ.get("KVSTORE_LOG_VALUES") != "raw" and _is_sensitive(key):
        return "***masked*** (%d chars)" % len(value)
    return repr(value)


def base_url() -> str:
    """Stage or prod config-manager.

    APP_ENV is baked into the image by the pipeline
    (fastapiPublishDockerImageGraviton passes --build-arg APP_ENV=stage|prod), so
    a deployed container is never ambiguous. NODE_ENV is honoured too, for a host
    that already sets it for the Node services alongside.

    Unset means stage -- deliberately unlike the Node client, which treats any
    value other than development/staging as production. Reaching prod config
    should take saying so, not take forgetting to.
    """
    explicit = os.environ.get("CONFIG_MANAGER_URL")
    if explicit:
        return explicit.rstrip("/")
    env = (os.environ.get("APP_ENV") or os.environ.get("NODE_ENV") or "").strip().lower()
    return PROD_URL if env in {"prod", "production"} else STAGE_URL


def _fetch(client: httpx.Client, config_key: str) -> Optional[str]:
    response = client.get("/v1/config/get-value", params={"key": config_key})
    response.raise_for_status()
    value = response.json().get("value")
    return None if value is None else str(value)


def _scopes(prefix: str, key: str) -> list:
    return [prefix + "." + key, "global.v1." + key, "global." + key]


def _lookup_scopes(client: httpx.Client, candidates: list) -> Tuple[Optional[str], Optional[str]]:
    """First non-empty value among the scopes, with the scope that gave it."""
    for candidate in candidates:
        value = _fetch(client, candidate)
        if value is not None and value != "":
            return value, candidate
    return None, None


def lookup(key: str, *, client: httpx.Client, prefix: str = SERVICE_PREFIX) -> Optional[str]:
    """One name across the three scopes, uncached. Raises on an HTTP failure.

    None when no scope has a non-empty value. For callers that re-read on their
    own schedule and do their own caching (the queue switches).
    """
    return _lookup_scopes(client, _scopes(prefix, key))[0]


class KvStore:
    """Keys for one service prefix, cached with a fallback to the last known value."""

    def __init__(
        self,
        service_prefix: str = SERVICE_PREFIX,
        url: Optional[str] = None,
        transport: Optional[httpx.BaseTransport] = None,
    ):
        self.service_prefix = service_prefix
        self._url = url
        # Injected only by the tests. config-manager is on the private network,
        # so a test that really called it would pass on the VPN and fail in CI.
        self._transport = transport
        self._cache: Dict[str, Tuple[float, Optional[str]]] = {}
        # Kept forever and never expired: if config-manager goes down after a
        # successful read, the last value it gave is a far better answer than
        # None. Only ever populated from a real response.
        self._stale: Dict[str, str] = {}
        self._store: Dict[str, Optional[str]] = {}
        self._initialized = False

    @property
    def url(self) -> str:
        return self._url or base_url()

    def _resolve(self, client: httpx.Client, key: str) -> Optional[str]:
        """One name, looked up across the three scopes. None if no scope has it."""
        full_key = self.service_prefix + "." + key
        cached = self._cache.get(full_key)
        if cached is not None and (time.monotonic() - cached[0]) < CACHE_TTL_SECONDS:
            return cached[1]

        candidates = _scopes(self.service_prefix, key)
        try:
            value, candidate = _lookup_scopes(client, candidates)
            if value is not None:
                # Which scope answered is worth a line of its own: a blank
                # service key silently served from `global.*` is otherwise
                # indistinguishable from a scoped one, and that difference is
                # the whole reason a lookup returns the wrong database.
                print("[kvstore]   %s = %s  (from %s)" % (key, _display(key, value), candidate))
                self._cache[full_key] = (time.monotonic(), value)
                self._stale[full_key] = value
                return value
            print("[kvstore]   %s = <missing>  (tried: %s)" % (key, ", ".join(candidates)))
            self._cache[full_key] = (time.monotonic(), None)
            return None
        except Exception as exc:  # noqa: BLE001 -- a config read reports, never raises
            last_known = self._stale.get(full_key)
            if last_known is not None:
                print("[kvstore]   %s: fetch failed (%s); using last known value" % (key, exc))
                return last_known
            print("[kvstore]   %s: fetch failed (%s)" % (key, exc))
            return None

    def init(self, key_map: Dict[str, str]) -> Dict[str, Optional[str]]:
        """Fetch every mapped key. Returns local name -> value (None where absent).

        Fetched in parallel: one key took 231 ms against stage, and eighteen of
        them in series would put four seconds in front of the port ever opening.
        """
        url = self.url
        print("[kvstore] Loading %d keys from %s (prefix: %s)"
              % (len(key_map), url, self.service_prefix))

        with httpx.Client(
            base_url=url,
            timeout=REQUEST_TIMEOUT_SECONDS,
            transport=self._transport,
        ) as client:
            with ThreadPoolExecutor(max_workers=8) as pool:
                values = list(pool.map(lambda k: self._resolve(client, k), key_map.values()))

        self._store = dict(zip(key_map.keys(), values))
        self._initialized = True

        loaded = [k for k, v in self._store.items() if v]
        missing = [k for k, v in self._store.items() if not v]
        print("[kvstore] Loaded %d/%d keys" % (len(loaded), len(key_map)))
        if missing:
            print("[kvstore] Missing keys: %s" % ", ".join(missing))
        return self._store

    def get(self, key: str) -> Optional[str]:
        if not self._initialized:
            raise RuntimeError("[kvstore] Not initialized. Call init() before get(%r)" % key)
        return self._store.get(key)


_store = KvStore()
_loaded: Dict[str, Optional[str]] = {}
_has_loaded = False


def load_into_environment(
    key_map: Optional[Dict[str, str]] = None,
    force: bool = False,
) -> Dict[str, Optional[str]]:
    """Fetch config-manager values and put them in os.environ. Never raises.

    Call once, before `app.config.get_settings()` is first reached -- that call is
    cached for the life of the process, so a value arriving afterwards is a value
    nothing will read.

    config-manager wins over anything already in the environment, matching the
    Node services: a host with a stale `.env` should not quietly outrank the
    source of truth. CONFIG_FROM_ENV=true skips the whole fetch, for pointing the
    service at an ad-hoc database without touching config-manager.

    Runs once per process. The caller that matters is `get_settings()`, which is
    itself cached, but a script or a test may call this directly and should not
    pay for a second round trip or print the resolved-config block twice. Pass
    force=True to re-read (values can change in config-manager without a deploy).
    """
    global _has_loaded, _loaded
    if _has_loaded and not force:
        return _loaded

    if os.environ.get("CONFIG_FROM_ENV") == "true":
        _has_loaded = True
        print("[kvstore] CONFIG_FROM_ENV=true -- skipping config-manager, using the environment only")
        return {}

    keys = key_map if key_map is not None else CONFIG_KEYS
    try:
        values = _store.init(keys)
    except Exception as exc:  # noqa: BLE001 -- see the module docstring
        print("[kvstore] config-manager unavailable (%s); falling back to the environment" % exc)
        _has_loaded = True
        return {}

    applied = []
    for local_name, value in values.items():
        if value:
            os.environ[local_name] = value
            applied.append(local_name)

    print("[kvstore] Applied %d value(s) to the environment for %s" % (len(applied), SERVICE_PREFIX))
    # The one line that answers "what config is this process actually running
    # with". Printed for every key, found or not -- a missing one is the more
    # useful half of the answer.
    for local_name, remote in keys.items():
        if values.get(local_name):
            source = "config-manager"
        elif os.environ.get(local_name):
            source = "environment"
        else:
            source = "unset"
        print("[kvstore]   %s <- %s = %s  (%s)"
              % (local_name, remote, _display(remote, os.environ.get(local_name)), source))
    if os.environ.get("KVSTORE_LOG_VALUES") != "raw":
        print("[kvstore]   (credential-like values masked; set KVSTORE_LOG_VALUES=raw to unmask)")

    _loaded = values
    _has_loaded = True
    return values
