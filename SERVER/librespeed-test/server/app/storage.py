from hashlib import sha256
import json
import logging
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry
from pydantic import ValidationError
from .schemas import DisplayResult, MeasurementInput

logger = logging.getLogger(__name__)
DISPLAY_COLUMNS = "measurement_id, download_mbps, upload_mbps, ping_ms, jitter_ms"


def migrate(conninfo):
    with psycopg.connect(conninfo) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(8231061201)")
        connection.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        for path in sorted((Path(__file__).resolve().parents[1] / "migrations").glob("*.sql")):
            if not connection.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (path.name,)).fetchone():
                connection.execute(path.read_text(encoding="utf-8"), prepare=False)
                connection.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (path.name,))


class MeasurementConflict(Exception):
    pass


class Storage:
    def __init__(self, settings):
        self.settings = settings
        self.pool = ConnectionPool(settings.database, min_size=1, max_size=5, timeout=3,
                                   kwargs={"row_factory": dict_row}, open=False)
        self.cache = Redis.from_url(settings.redis_url, decode_responses=True,
                                    socket_connect_timeout=0.4, socket_timeout=0.4,
                                    retry=Retry(NoBackoff(), 0))

    def open(self):
        migrate(self.settings.database)
        self.pool.open(wait=True, timeout=15)

    def close(self):
        self.pool.close()
        self.cache.close()

    def cache_key(self, measurement_id):
        return f"{self.settings.cache_prefix}:result:{measurement_id}"

    def write_cache(self, result):
        try:
            self.cache.set(self.cache_key(result.measurement_id), result.model_dump_json(), ex=self.settings.cache_ttl)
            return True
        except RedisError:
            logger.warning("Result cache unavailable; durable measurement retained")
            return False

    def create(self, data: MeasurementInput):
        canonical = json.dumps(data.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = sha256(canonical.encode()).hexdigest()
        values = data.model_dump(exclude={"requested_config"})
        values.update(requested_config=Jsonb(data.requested_config.model_dump()), payload_hash=digest,
                      engine_version="6.3.1", test_point_id=self.settings.test_point_id)
        # Cache writes happen only after the database transaction commits.
        with self.pool.connection() as connection:
            with connection.transaction():
                row = connection.execute("""
                    INSERT INTO measurements
                    (measurement_id, download_mbps, upload_mbps, ping_ms, jitter_ms,
                     started_at, ended_at, duration_ms, network_type, device_platform,
                     browser_family, requested_config, payload_hash, engine_version, test_point_id)
                    VALUES (%(measurement_id)s, %(download_mbps)s, %(upload_mbps)s, %(ping_ms)s, %(jitter_ms)s,
                            %(started_at)s, %(ended_at)s, %(duration_ms)s, %(network_type)s, %(device_platform)s,
                            %(browser_family)s, %(requested_config)s, %(payload_hash)s, %(engine_version)s, %(test_point_id)s)
                    ON CONFLICT (measurement_id) DO NOTHING
                    RETURNING measurement_id, download_mbps, upload_mbps, ping_ms, jitter_ms
                """, values).fetchone()
                created = row is not None
                if not created:
                    existing = connection.execute(
                        f"SELECT {DISPLAY_COLUMNS}, payload_hash FROM measurements WHERE measurement_id = %s",
                        (data.measurement_id,),
                    ).fetchone()
                    if existing["payload_hash"] != digest:
                        raise MeasurementConflict()
                    row = {key: existing[key] for key in DisplayResult.model_fields}
        result = DisplayResult.model_validate(row)
        return result, created, self.write_cache(result)

    def get(self, measurement_id):
        try:
            cached = self.cache.get(self.cache_key(measurement_id))
            if cached:
                result = DisplayResult.model_validate_json(cached)
                if result.measurement_id == measurement_id:
                    return result, "cache"
        except (RedisError, ValidationError, ValueError):
            logger.warning("Result cache miss or invalid cache entry; reading database")
        with self.pool.connection() as connection:
            row = connection.execute(
                f"SELECT {DISPLAY_COLUMNS} FROM measurements WHERE measurement_id = %s", (measurement_id,)
            ).fetchone()
        if row is None:
            return None, "database"
        result = DisplayResult.model_validate(row)
        self.write_cache(result)
        return result, "database"
