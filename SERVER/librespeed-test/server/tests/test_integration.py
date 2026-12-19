"""Real PostgreSQL/Redis tests in an isolated, disposable database and cache prefix.

Run inside the API container: python -m unittest discover -s tests -v
No production measurements are inserted or removed.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
import secrets
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from redis import Redis
from app.config import Settings


class ResultsIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = Settings.from_env()
        cls.admin_dsn = make_conninfo(cls.settings.database, dbname="postgres")
        cls.database_name = "ls_test_" + uuid4().hex
        cls.dsn = make_conninfo(cls.settings.database, dbname=cls.database_name)
        cls.prefix = "test:" + uuid4().hex
        cls.api_key = secrets.token_hex(32)
        cls.processes = []
        cls.cache = Redis.from_url(cls.settings.redis_url, decode_responses=True)
        with psycopg.connect(cls.admin_dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(cls.database_name)))
        try:
            cls.start_server(8001, cls.settings.redis_url)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def start_server(cls, port, redis_url):
        environment = dict(os.environ, DATABASE_URL=cls.dsn, REDIS_URL=redis_url,
                           RESULT_CACHE_PREFIX=cls.prefix, CACHE_TTL_SECONDS="3",
                           ANALYTICS_API_KEY=cls.api_key)
        process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                                    "--port", str(port), "--no-access-log"], env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.processes.append(process)
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError("Isolated API server exited during startup")
            try:
                status, _, _ = cls.request("/health/ready", port=port)
                if status == 200:
                    return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(0.1)
        raise RuntimeError("Isolated API server did not become ready")

    @classmethod
    def tearDownClass(cls):
        for process in cls.processes:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        keys = list(cls.cache.scan_iter(match=cls.prefix + ":*"))
        if keys:
            cls.cache.delete(*keys)
        cls.cache.close()
        if not cls.database_name.startswith("ls_test_"):
            raise RuntimeError("Unexpected test database name")
        with psycopg.connect(cls.admin_dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(cls.database_name)))

    @classmethod
    def request(cls, path, payload=None, port=8001, key=None):
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["X-API-Key"] = key
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1" + path, data=body, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=12)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.headers, json.loads(response.read())

    @staticmethod
    def measurement():
        ended = datetime.now(timezone.utc)
        return {"measurement_id": str(uuid4()), "download_mbps": 94.73, "upload_mbps": 116.76,
                "ping_ms": 6.9, "jitter_ms": 40.0, "started_at": (ended - timedelta(seconds=5)).isoformat(),
                "ended_at": ended.isoformat(), "duration_ms": 5000, "network_type": "wifi",
                "device_platform": "android", "browser_family": "chrome",
                "requested_config": {"test_order": "P_D_U", "time_auto": True}}

    def test_analytics_requires_key(self):
        self.request("/measurements", self.measurement())
        self.assertEqual(self.request("/analytics/summary")[0], 401)
        self.assertEqual(self.request("/analytics/summary", key="wrong")[0], 401)
        status, _, data = self.request("/analytics/summary", key=self.api_key)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(data["samples"], 1)
        status, _, data = self.request("/analytics/measurements?limit=1", key=self.api_key)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["items"]), 1)
        self.assertNotIn("payload_hash", data["items"][0])

    def test_cache_expiry_reads_database_and_refills(self):
        data = self.measurement()
        self.assertEqual(self.request("/measurements", data)[0], 201)
        time.sleep(3.2)
        status, headers, result = self.request("/measurements/" + data["measurement_id"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Result-Source"], "database")
        self.assertEqual(result["upload_mbps"], data["upload_mbps"])
        self.assertGreater(self.cache.ttl(self.prefix + ":result:" + data["measurement_id"]), 0)

    def test_cache_unavailable_still_persists(self):
        self.start_server(8002, "redis://127.0.0.1:1/0")
        data = self.measurement()
        status, _, receipt = self.request("/measurements", data, port=8002)
        self.assertEqual(status, 201)
        self.assertTrue(receipt["database_saved"])
        self.assertFalse(receipt["cached"])
        status, headers, result = self.request("/measurements/" + data["measurement_id"], port=8002)
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Result-Source"], "database")
        self.assertEqual(result["measurement_id"], data["measurement_id"])

    def test_concurrent_retries_create_one_row(self):
        data = self.measurement()
        with ThreadPoolExecutor(max_workers=8) as executor:
            codes = list(executor.map(lambda _: self.request("/measurements", data)[0], range(16)))
        self.assertEqual(codes.count(201), 1)
        self.assertEqual(codes.count(200), 15)
        with psycopg.connect(self.dsn) as connection:
            count = connection.execute("SELECT count(*) FROM measurements WHERE measurement_id = %s", (data["measurement_id"],)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_create_minimal_cache_and_idempotency(self):
        data = self.measurement()
        status, _, receipt = self.request("/measurements", data)
        self.assertEqual(status, 201)
        self.assertTrue(receipt["database_saved"] and receipt["cached"])
        status, headers, result = self.request("/measurements/" + data["measurement_id"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Result-Source"], "cache")
        expected = {"measurement_id", "download_mbps", "upload_mbps", "ping_ms", "jitter_ms"}
        self.assertEqual(set(result), expected)
        cached = json.loads(self.cache.get(self.prefix + ":result:" + data["measurement_id"]))
        self.assertEqual(set(cached), expected)
        self.assertEqual(self.request("/measurements", data)[0], 200)
        conflicting = dict(data, upload_mbps=1.0)
        self.assertEqual(self.request("/measurements", conflicting)[0], 409)
        with psycopg.connect(self.dsn) as connection:
            row = connection.execute("SELECT count(*), max(engine_version), max(network_type) FROM measurements WHERE measurement_id = %s", (data["measurement_id"],)).fetchone()
        self.assertEqual(row, (1, "6.3.1", "wifi"))

    def test_invalid_data_is_never_stored(self):
        for change in [{"upload_mbps": -1.0}, {"ping_ms": "10"}, {"jitter_ms": float("nan")},
                       {"upload_mbps": float("inf")}, {"network_type": "invalid"}, {"email": "not-accepted"}]:
            with self.subTest(change=tuple(change)):
                data = dict(self.measurement(), **change)
                self.assertEqual(self.request("/measurements", data)[0], 422)
                self.assertIsNone(self.cache.get(self.prefix + ":result:" + data["measurement_id"]))
                with psycopg.connect(self.dsn) as connection:
                    self.assertEqual(connection.execute("SELECT count(*) FROM measurements WHERE measurement_id = %s", (data["measurement_id"],)).fetchone()[0], 0)

    def test_unknown_result(self):
        self.assertEqual(self.request("/measurements/" + str(uuid4()))[0], 404)

    def test_z_database_failure_never_writes_cache(self):
        data = self.measurement()
        try:
            with psycopg.connect(self.admin_dsn, autocommit=True) as connection:
                connection.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(self.database_name)))
                connection.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (self.database_name,))
            self.assertEqual(self.request("/measurements", data)[0], 503)
            self.assertIsNone(self.cache.get(self.prefix + ":result:" + data["measurement_id"]))
        finally:
            with psycopg.connect(self.admin_dsn, autocommit=True) as connection:
                connection.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(sql.Identifier(self.database_name)))
