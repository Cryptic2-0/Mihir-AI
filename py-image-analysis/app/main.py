"""FastAPI application entry point."""
import logging
import re
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.api.errors import install as install_db_errors
from app.api.v1.router import api_router
from app.config import get_settings
from app.core import query_count
from app.core.gemini_client import GeminiAPIError, get_gemini_client
from app.core.vector_store import VectorStoreError
from app.core.vector_store_pg import TABLE as VECTOR_TABLE

logger = logging.getLogger(__name__)

# Reported by /v1/health as `uptime`, matching Node's process.uptime(). Set at
# import so it measures the process, not the moment the router was built.
_STARTED_AT = time.monotonic()

# The name this service answers by, in the probe bodies and in config-manager
# (prefix py-image-analysis.v1) and as the ECS service in ecs-ssml-stage.
SERVICE_NAME = "py-image-analysis"


class RedactSecretsFilter(logging.Filter):
    """Strip API keys out of log records.

    The Gemini API takes its key as a URL query parameter, and httpx logs the
    full request URL. Without this the key is written to the log on every
    single upstream call.
    """

    # \b so this catches "?key=", "&key=" and a bare "key=" in prose alike,
    # without matching words that merely end in "key" (e.g. "monkey=").
    _key_param = re.compile(r"(\bkey=)[^&\s\"'\\]+")

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        redacted = self._key_param.sub(r"\1<redacted>", message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def use_binary_format(node: Any) -> Any:
    """Rewrite OpenAPI 3.1's spelling of a file into the one Swagger UI draws.

    FastAPI emits OpenAPI 3.1, where an upload is

        {"type": "string", "contentMediaType": "application/octet-stream"}

    Swagger UI only renders a file picker for the 3.0 spelling,
    `{"type": "string", "format": "binary"}`. Given the 3.1 one it falls back to
    a plain string field -- so `files` shows up as `array<string>` with an "Add
    string item" button and a *ticked* "Send empty value" box, which posts an
    empty string and fails validation before the endpoint runs.

    Both spellings mean the same thing to a generator reading the spec; this
    only changes which one is written, in place, on the finished document.
    """
    if isinstance(node, dict):
        if node.get("type") == "string" and node.get("contentMediaType") == "application/octet-stream":
            node.pop("contentMediaType")
            node["format"] = "binary"
        for value in node.values():
            use_binary_format(value)
    elif isinstance(node, list):
        for item in node:
            use_binary_format(item)
    return node


def configure_logging() -> None:
    """Set up root logging once, honouring LOG_LEVEL from the environment."""
    logging.basicConfig(
        level=get_settings().log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    # Belt and braces: quiet httpx's per-request URL logging, and redact any
    # key that still reaches a handler (e.g. if LOG_LEVEL is set to DEBUG).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    redactor = RedactSecretsFilter()
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactSecretsFilter) for f in handler.filters):
            handler.addFilter(redactor)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Migrate the record database, seed the sample, then start the queues."""
    settings = get_settings()
    logger.info("Starting Image Embedding API")
    # First, before anything is handed to a thread: the queue lanes and the
    # screens share this pool (app/core/background.py).
    from app.core import background

    background.use_worker_threads(settings)
    logger.info("Gemini model: %s (dim %d)", settings.gemini_embedding_model, settings.embedding_dimension)
    # Said out loud on every boot, because a vector store is the one thing here
    # with no second copy: re-filling it means paying Gemini to embed the whole
    # corpus again.
    logger.info(
        "Vectors: %s in %s, %d dimensions -- the only copy",
        VECTOR_TABLE,
        settings.record_db_name,
        settings.embedding_dimension,
    )
    if settings.record_db_host:
        logger.info(
            "Record database: %s@%s:%s/%s (URL log %s, match log %s, scene log %s)",
            settings.record_db_user,
            settings.record_db_host,
            settings.record_db_port,
            settings.record_db_name,
            "on" if settings.url_log_enabled else "off",
            "on" if settings.match_log_enabled else "off",
            "on" if settings.scene_log_enabled else "off",
        )
    else:
        # Worth a warning rather than a note: the service still ingests and
        # still matches, but it keeps no record of having done either, and that
        # is almost never what was intended.
        logger.warning(
            "Record database: RECORD_DB_HOST is not set, so the URL, match and "
            "scene logs are disabled. Create the schema with "
            "scripts/postgres_init.sql and point RECORD_DB_HOST at it."
        )

    if settings.stage_db_host:
        logger.info(
            "Stage database: %s@%s:%s/%s (floor estimate: %s)",
            settings.stage_db_user,
            settings.stage_db_host,
            settings.stage_db_port,
            settings.stage_db_name,
            settings.floor_estimate_column,
        )
    else:
        logger.info(
            "Stage database: STAGE_DB_HOST is not set (stage readings are computed and not stored)"
        )

    # The schema, before anything reads or writes a table: the seeding below,
    # the queues and the screens' loops. Numbered steps in migrations/record,
    # applied once under an advisory lock (app/core/migrations.py). A failure
    # stops start-up: a process on the wrong schema would fail every write.
    from app.core import migrations

    try:
        applied = await run_in_threadpool(migrations.apply_at_start, settings)
    except Exception:
        logger.exception("Database migrations failed; not starting")
        raise
    for database, versions in (applied or {}).items():
        logger.info("Migrations on the %s database: %s", database,
                    ", ".join(versions) if versions else "none pending")

    if settings.seed_sample_image:
        # Imported here so the module graph stays importable without credentials.
        from app.core.seed import seed_sample_image
        from app.services.embedding_service import get_embedding_service

        try:
            service = await run_in_threadpool(get_embedding_service)
            await seed_sample_image(service)
            logger.info("Index holds %d vectors", await service.count())
        except Exception:
            logger.exception("Startup seeding skipped")

    # The loops beside the screens: the CRM directory's fill and daily refresh,
    # and the stage-detection catch-up. See app/core/background.py.
    background.start(settings)
    yield
    await background.stop()

    await get_gemini_client().close()
    if settings.scene_analysis_enabled:
        from app.core.vision_client import get_vision_client

        await get_vision_client().close()
    logger.info("Shutting down Image Embedding API")


def create_app() -> FastAPI:
    """Application factory."""
    configure_logging()

    app = FastAPI(
        title="Image Embedding & Match API",
        description=(
            "Two APIs over Google Gemini embeddings and a PostgreSQL vector store. "
            "Both take image **URLs** — one or many; uploads are not accepted here.\n\n"
            "**API 1** `POST /api/v1/main/ingest` — download each URL, embed the image, "
            "read its scene with the vision probe, and store the vector with those answers "
            "on its metadata. The image is the only thing embedded. The bytes "
            "are not kept: the URL is the copy, logged as a row in the `image_urls` table "
            "(`GET /api/v1/main/urls`).\n\n"
            "**API 2** `POST /api/v1/main/match` — download, embed and compare without adding "
            "anything to the corpus; returns the match, or states that nothing is highly "
            "similar and lists the nearest candidates instead. Every candidate arrives with "
            "the whole ingest that put it there — source URL, when, at what cost — read off "
            "the vector itself. The check is logged to `image_matches`, one row per candidate, "
            "joined to the ingest side by `candidate_image_id` "
            "(`GET /api/v1/main/matches`).\n\n"
            "Both logs, and the scene log beside them, live in the "
            "`uzi_image_analysis` PostgreSQL database; `scripts/postgres_init.sql` "
            "creates it.\n\n"
            "The finer-grained routes below are the earlier surface, kept while callers "
            "migrate; those still accept a file upload for callers that only have bytes."
        ),
        version="2.0.0",
        lifespan=lifespan
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-CRM-Queries", "X-Record-Queries"],
    )

    @app.middleware("http")
    async def count_queries(request: Request, call_next):
        """Write how many CRM and Postgres queries this request ran onto it.

        The measure the fast-screens work is judged by: a list screen should
        open with no CRM query at all. `scripts/time_screens.py` reads these.
        """
        token = query_count.start()
        try:
            response = await call_next(request)
            counts = query_count.current() or {}
            response.headers["X-CRM-Queries"] = str(counts.get("crm", 0))
            response.headers["X-Record-Queries"] = str(counts.get("record", 0))
            return response
        finally:
            query_count.stop(token)

    # Include API routes
    app.include_router(api_router, prefix="/api/v1")

    generate_openapi = app.openapi

    def openapi_with_file_pickers():
        """The generated spec, with upload fields Swagger UI can render."""
        if app.openapi_schema is None:
            # generate_openapi() caches into app.openapi_schema itself; the
            # rewrite is in place, so the cached document is the fixed one.
            app.openapi_schema = use_binary_format(generate_openapi())
        return app.openapi_schema

    app.openapi = openapi_with_file_pickers

    @app.exception_handler(GeminiAPIError)
    async def gemini_error_handler(request: Request, exc: GeminiAPIError):
        """Surface upstream embedding failures as 502 instead of a bare 500."""
        logger.error("Gemini API failure on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(VectorStoreError)
    async def vector_store_error_handler(request: Request, exc: VectorStoreError):
        """Vector database problems are upstream failures, not client errors."""
        logger.error("Vector store failure on %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    # The three databases answer 502 from one place, with a clean `detail`.
    install_db_errors(app)

    @app.get("/health", tags=["Health"])
    async def health_check(deep: bool = False):
        """Is the service up, and -- with `deep` -- can it reach its databases.

        Shallow by default and deliberately: this is what a load balancer polls,
        and a check that opened two database connections every few seconds would
        be the heaviest thing running against them.

        `deep=true` is what a screen asks before deciding *why* it is empty. An
        empty worklist has three quite different causes -- nothing has been
        filed, the record database is unreachable, or the CRM's is -- and from
        the browser they are the same blank table. Each probe is one round trip
        and each failure is reported rather than raised: the point is to say
        which half is down, so a 500 here would defeat it.
        """
        status = {"status": "healthy", "service": "image-embedding-api"}
        if not deep:
            return status

        settings = get_settings()
        databases = {}

        # Ours: the logs, the verdicts, the vectors.
        if not settings.record_db_host:
            databases["record"] = {"state": "not_configured",
                                   "detail": "RECORD_DB_HOST is not set, so nothing is kept."}
        else:
            try:
                from app.core.record_db import get_record_db

                await run_in_threadpool(get_record_db().scalar, "SELECT 1")
                databases["record"] = {"state": "up"}
            except Exception as exc:  # noqa: BLE001 -- a probe reports, never raises
                databases["record"] = {"state": "down", "detail": str(exc)[:300]}

        # Theirs: the CRM's visit table, which this service only reads.
        if not settings.db_host:
            databases["visit"] = {"state": "not_configured",
                                  "detail": "DB_HOST is not set, so there is no visit table."}
        else:
            try:
                from app.core.visit_db import get_visit_db

                await run_in_threadpool(get_visit_db().latest_dh_id)
                databases["visit"] = {"state": "up"}
            except Exception as exc:  # noqa: BLE001
                databases["visit"] = {"state": "down", "detail": str(exc)[:300]}

        # Stage database: per-floor construction stage detection storage
        if not settings.stage_db_host:
            databases["stage"] = {
                "state": "not_configured",
                "detail": "STAGE_DB_HOST is not set, so floor readings use record DB fallback or on-the-fly execution.",
            }
        else:
            try:
                from app.core.stage_db import get_stage_db

                await run_in_threadpool(get_stage_db().scalar, "SELECT 1")
                databases["stage"] = {"state": "up"}
            except Exception as exc:  # noqa: BLE001
                databases["stage"] = {"state": "down", "detail": str(exc)[:300]}

        status["databases"] = databases
        # `degraded`, not `unhealthy`: with a database down the service still
        # answers, still checks a photograph and still reports a verdict -- it
        # keeps no record of having done so. Reporting that as dead would take a
        # working front door out of a load balancer.
        if any(one["state"] == "down" for one in databases.values()):
            status["status"] = "degraded"
        return status

    # ─── Fleet-standard probes ──────────────────────────────────────────────
    # Every SSML service answers these two paths, and the ECS target group is
    # pointed at /v1/health. Ours lived at /health alone, which meant a target
    # group configured to the house convention would have found nothing there,
    # failed every check and killed the tasks in a loop. The shapes below match
    # node-order-service's byte for byte so one dashboard can read all of them.
    #
    # /health keeps working unchanged -- the console and restart.sh use it.

    @app.get("/v1/health", tags=["Health"])
    async def v1_health():
        """Liveness. What the ECS target group polls, so it stays cheap.

        No database is touched: a probe that opened connections every few
        seconds would be the heaviest thing running against them, and a
        database being down is not a reason to take a working front door out
        of the load balancer.
        """
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "uptime": time.monotonic() - _STARTED_AT,
        }

    @app.get("/v1/ready", tags=["Health"])
    async def v1_ready():
        """Readiness: can this instance reach the database it owns.

        The record database only -- the visit and stage databases are reported
        by /health?deep=true but are not what readiness turns on. The service
        reads visits through the CRM's database and can be usefully up while
        that is unreachable; it cannot file a verdict without its own.
        """
        settings = get_settings()
        if not settings.record_db_host:
            # Not configured is not the same as broken, and answering 503 here
            # would make a deliberately record-less deployment undeployable.
            return {"status": "ready", "service": SERVICE_NAME, "db": "not_configured"}
        try:
            from app.core.record_db import get_record_db

            await run_in_threadpool(get_record_db().scalar, "SELECT 1")
            return {"status": "ready", "service": SERVICE_NAME, "db": "up"}
        except Exception as exc:  # noqa: BLE001 -- a probe reports, never raises
            logger.error("Readiness check failed: %s", exc)
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "service": SERVICE_NAME, "db": "down"},
            )

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=True
    )
