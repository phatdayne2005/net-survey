from dataclasses import dataclass
import os
from psycopg.conninfo import make_conninfo


@dataclass(frozen=True)
class Settings:
    database: str
    redis_url: str
    cache_ttl: int
    cache_prefix: str
    analytics_key: str
    test_point_id: str

    @classmethod
    def from_env(cls):
        database = os.environ.get("DATABASE_URL") or make_conninfo(
            host=os.getenv("PGHOST", "database"), port=os.getenv("PGPORT", "5432"),
            dbname=os.getenv("PGDATABASE", "librespeed"), user=os.getenv("PGUSER", "librespeed"),
            password=os.environ["PGPASSWORD"], connect_timeout=3,
        )
        key = os.environ["ANALYTICS_API_KEY"]
        if len(key) < 32:
            raise ValueError("ANALYTICS_API_KEY must contain at least 32 characters")
        ttl = int(os.getenv("CACHE_TTL_SECONDS", "900"))
        if not 1 <= ttl <= 86400:
            raise ValueError("CACHE_TTL_SECONDS must be between 1 and 86400")
        return cls(database, os.getenv("REDIS_URL", "redis://cache:6379/0"), ttl,
                   os.getenv("RESULT_CACHE_PREFIX", "measurements:v1"), key,
                   os.getenv("TEST_POINT_ID", "vps-demo-01"))
