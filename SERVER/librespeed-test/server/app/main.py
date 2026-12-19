from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hmac
import logging
from typing import Annotated
from uuid import UUID
import psycopg
from psycopg_pool import PoolTimeout
from redis import RedisError
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import AwareDatetime
from .config import Settings
from .schemas import DisplayResult, MeasurementInput, NetworkType
from .storage import MeasurementConflict, Storage

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    storage = Storage(Settings.from_env())
    try:
        storage.open()
        app.state.storage = storage
        yield
    finally:
        storage.close()


app = FastAPI(title="LibreSpeed Results API", version="0.1.0", lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def store(request: Request):
    return request.app.state.storage


def analyst(key: Annotated[str | None, Security(key_header)], storage=Depends(store)):
    if key is None or not hmac.compare_digest(key, storage.settings.analytics_key):
        raise HTTPException(401, "Analytics API key required")


def database_unavailable():
    return HTTPException(503, "Database temporarily unavailable; retry with the same measurement_id")


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exception):
    # Do not echo request bodies or NaN/Infinity values into JSON error responses.
    details = [{"field": ".".join(map(str, error["loc"])), "message": error["msg"]} for error in exception.errors()]
    return JSONResponse(status_code=422, content={"detail": "Invalid measurement", "errors": details})


@app.get("/api/v1/health/live", tags=["health"])
def live():
    return {"status": "ok"}


@app.get("/api/v1/health/ready", tags=["health"])
def ready(storage=Depends(store)):
    try:
        with storage.pool.connection() as connection:
            connection.execute("SELECT 1")
    except (psycopg.Error, PoolTimeout):
        raise database_unavailable()
    try:
        storage.cache.ping()
        cache = "ok"
    except RedisError:
        cache = "unavailable"
    return {"status": "ok" if cache == "ok" else "degraded", "database": "ok", "cache": cache}


@app.post("/api/v1/measurements", tags=["measurements"], status_code=201)
def create_measurement(data: MeasurementInput, response: Response, storage=Depends(store)):
    try:
        result, created, cached = storage.create(data)
    except MeasurementConflict:
        raise HTTPException(409, "measurement_id already belongs to a different payload")
    except (psycopg.Error, PoolTimeout):
        logger.warning("Measurement database write failed")
        raise database_unavailable()
    response.status_code = 201 if created else 200
    return {"measurement_id": result.measurement_id, "database_saved": True, "cached": cached}


@app.get("/api/v1/measurements/{measurement_id}", response_model=DisplayResult, tags=["measurements"])
def get_measurement(measurement_id: UUID, response: Response, storage=Depends(store)):
    try:
        result, source = storage.get(measurement_id)
    except (psycopg.Error, PoolTimeout):
        raise database_unavailable()
    if result is None:
        raise HTTPException(404, "Measurement not found")
    response.headers["X-Result-Source"] = source
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/v1/analytics/summary", tags=["analytics"], dependencies=[Depends(analyst)])
def analytics_summary(since: AwareDatetime | None = None, until: AwareDatetime | None = None,
                      network_type: NetworkType | None = None, storage=Depends(store)):
    end = until or datetime.now(timezone.utc)
    start = since or end - timedelta(days=7)
    if start >= end:
        raise HTTPException(422, "since must precede until")
    try:
        with storage.pool.connection() as connection:
            return connection.execute("""
                SELECT COUNT(*) AS samples,
                       AVG(download_mbps) AS avg_download_mbps, AVG(upload_mbps) AS avg_upload_mbps,
                       AVG(ping_ms) AS avg_ping_ms, AVG(jitter_ms) AS avg_jitter_ms,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY download_mbps) AS median_download_mbps,
                       percentile_cont(0.5) WITHIN GROUP (ORDER BY upload_mbps) AS median_upload_mbps
                FROM measurements WHERE received_at >= %(start)s AND received_at < %(end)s
                  AND (%(network)s::text IS NULL OR network_type = %(network)s)
            """, {"start": start, "end": end, "network": network_type}).fetchone()
    except (psycopg.Error, PoolTimeout):
        raise database_unavailable()


@app.get("/api/v1/analytics/measurements", tags=["analytics"], dependencies=[Depends(analyst)])
def analytics_measurements(limit: Annotated[int, Query(ge=1, le=200)] = 50,
                           offset: Annotated[int, Query(ge=0)] = 0, storage=Depends(store)):
    try:
        with storage.pool.connection() as connection:
            rows = connection.execute("""
                SELECT measurement_id, download_mbps, upload_mbps, ping_ms, jitter_ms,
                       started_at, ended_at, received_at, duration_ms, network_type,
                       device_platform, browser_family, engine_version, test_point_id, requested_config
                FROM measurements ORDER BY received_at DESC, measurement_id DESC LIMIT %s OFFSET %s
            """, (limit, offset)).fetchall()
        return {"items": rows, "limit": limit, "offset": offset}
    except (psycopg.Error, PoolTimeout):
        raise database_unavailable()
