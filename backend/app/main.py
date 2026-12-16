import asyncio
import logging
from contextlib import asynccontextmanager

from arq import create_pool
from arq.connections import RedisSettings
from arq.worker import Worker
from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.middleware.sessions import SessionMiddleware

from app import blobs
from app.audit import set_request_context
from app.config import settings
from app.db import close_db, init_db
from app.ratelimit import client_ip, limiter
from app.routers import audit, auth, documents, observations, patients, review
from app.tidewatch_metrics import TidewatchMetrics
from app.worker import JOB_TIMEOUT, WorkerSettings, process_document

logging.basicConfig(level=settings.log_level.upper())
logger = logging.getLogger("labledger")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Open Mongo and the arq queue for the process lifetime."""
    await init_db()
    logger.info("connected to mongo db=%s", settings.mongo_db_name)
    await blobs.move_inline_blobs()
    # A dead queue must not take the API down: uploads still store the file and
    # can be replayed with POST /api/documents/{id}/reprocess.
    try:
        app.state.arq = await create_pool(
            RedisSettings.from_dsn(settings.redis_url),
            default_queue_name=settings.arq_queue_name,
        )
        logger.info("arq pool ready queue=%s", settings.arq_queue_name)
    except Exception as exc:  # noqa: BLE001 - a dead queue must never stop the API booting
        app.state.arq = None
        logger.warning("arq unavailable (%s): uploads will queue without a worker",
                       type(exc).__name__)

    worker, worker_task = None, None
    if settings.run_worker_in_api:
        # No on_startup/on_shutdown: this process already opened Mongo above
        # and closes it below, and running the worker's own hooks would
        # re-initialise Beanie underneath the live request handlers.
        #
        # handle_signals=False is not optional. arq installs SIGINT/SIGTERM
        # handlers of its own by default, which would take the shutdown out of
        # uvicorn's hands and leave requests in flight when the platform stops
        # the service.
        worker = Worker(
            functions=[process_document],
            # The nightly disposal and the stalled-document reaper, which a
            # worker without its cron jobs would never run.
            cron_jobs=WorkerSettings.cron_jobs,
            redis_settings=RedisSettings.from_dsn(settings.redis_url),
            queue_name=settings.arq_queue_name,
            max_jobs=2,     # sharing an event loop with request handling
            job_timeout=JOB_TIMEOUT,
            max_tries=1,    # as in WorkerSettings: a failed parse is not retried
            handle_signals=False,
        )
        worker_task = asyncio.create_task(worker.async_run())
        logger.info("arq worker running in-process queue=%s", settings.arq_queue_name)

    yield

    if worker is not None:
        await worker.close()
        worker_task.cancel()
    if app.state.arq is not None:
        await app.state.arq.aclose()
    await close_db()


# The interactive docs and the schema are a map of every route and parameter.
# Useful while building; in production they only help someone probing it.
_docs = not settings.is_prod
app = FastAPI(
    title="LabLedger API", version="0.1.0", lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)


# Room for the multipart boundaries and part headers around one PDF.
MULTIPART_OVERHEAD = 64 * 1024
# Every other body is JSON a person typed: a login, a name, a code.
JSON_BODY_LIMIT = 1024 * 1024


class BodyLimit:
    """Refuse an over-long request body as it arrives, not after it is stored.

    Starlette spools a multipart upload to disk before the route runs, so a
    size check in the handler only happens once the whole body has been
    received. This counts bytes as they stream in: a declared length over the
    limit is refused without reading anything, and an undeclared (chunked) one
    is cut off at the limit. Multipart uploads get the upload cap, anything
    else the small JSON one.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        """Pass the request on with a receive that counts what it delivers."""
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        multipart = headers.get(b"content-type", b"").startswith(b"multipart/form-data")
        limit = settings.max_upload_bytes + MULTIPART_OVERHEAD if multipart else JSON_BODY_LIMIT
        refusal = f"Request body exceeds {limit // (1024 * 1024)} MB"

        declared = headers.get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            response = JSONResponse({"detail": refusal}, status_code=413)
            return await response(scope, receive, send)

        seen = 0

        async def counted():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, refusal)
            return message

        await self.app(scope, counted, send)


# Added first, so it sits innermost: its refusals still pass through the
# security headers and CORS below.
app.add_middleware(BodyLimit)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Explicit origin, credentials on. Never "*" with credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

# Authlib stores the OAuth state here. Short-lived, signed, httponly.
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.jwt_secret,
    max_age=600,
    same_site="lax",
    https_only=settings.is_prod,
)

app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(observations.router)
app.include_router(review.router)
app.include_router(patients.router)
app.include_router(audit.router)


@app.middleware("http")
async def security_headers(request, call_next):
    """Attach hardening headers, and open the audit context for this request."""
    # Set before the route runs, so anything downstream — including repo.py —
    # can attribute an access without being handed the request object.
    set_request_context(
        ip=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # API returns JSON only. The SPA's own policy is set by its host: the
    # `headers:` block in render.yaml, and frontend/nginx.conf for the demo.
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    # Every response here can carry PHI — results, dates of birth, MRNs — and
    # without this they are cacheable by default: by the browser's disk cache,
    # and by any intermediary proxy on a corporate network. `private` keeps
    # shared caches out, `no-store` keeps it off disk entirely. setdefault, so
    # a route that already chose its own value (the PDF download) keeps it.
    response.headers.setdefault("Cache-Control", "private, no-store")
    if settings.is_prod:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# Tidewatch dashboard: request timing + GET /tidewatch/metrics (aggregates only, Bearer token).
# Added last, so it is the outermost layer: the dashboard's polls never reach CORS, the session
# middleware or the rate limiter, and the timing covers everything below it. No token, no route.
if settings.tidewatch_token:
    app.add_middleware(TidewatchMetrics, token=settings.tidewatch_token)


# HEAD as well as GET. Uptime monitors send HEAD by default — it is the
# cheapest way to ask "is this alive" — and FastAPI registers only the method
# named, so a GET-only probe answers 405 and every monitor reads that as an
# outage. The service was never down; the check was asking a question the route
# had not been told to answer. HTTP says HEAD is valid wherever GET is.
@app.api_route("/api/health", methods=["GET", "HEAD"])
async def health():
    """Liveness probe. Deliberately unauthenticated and free of any detail."""
    return {"status": "ok", "env": settings.env}
