import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request


def main():
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1").rstrip("/")
    manifest = json.loads((Path(__file__).resolve().parents[1] / "vendor/librespeed/source.json").read_text(encoding="utf-8"))

    def request(path, data=None, expected=200):
        headers = {"Content-Type": "application/octet-stream"} if data is not None else {}
        req = urllib.request.Request(base + path, data=data, headers=headers)
        try:
            response = urllib.request.urlopen(req, timeout=60)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read()
            assert response.status == expected, f"{path}: HTTP {response.status}, expected {expected}"
            return body, response.headers

    body, _ = request("/healthz")
    assert body.strip() == b"ok", "Unexpected health response"
    print("OK health")

    body, _ = request("/")
    assert b"<title>LibreSpeed" in body and b"/app.js" in body, "Homepage did not load"
    print("OK homepage")

    body, _ = request("/api/v1/health/ready")
    readiness = json.loads(body)
    assert readiness["database"] == "ok", "Results database unavailable"
    assert readiness["cache"] == "ok", "Results cache unavailable"
    print("OK results API, PostgreSQL and Redis")

    for name in ("speedtest.js", "speedtest_worker.js"):
        body, _ = request("/" + name)
        assert hashlib.sha256(body).hexdigest() == manifest["files"][name], f"Wrong upstream file: {name}"
    print("OK pinned LibreSpeed JS and worker")

    body, _ = request("/test-config.json")
    config = json.loads(body)
    assert config["test_order"] == "P_D_U" and config["telemetry_level"] == "off", "Unexpected measurement config"
    assert config["xhr_ignoreErrors"] == 0, "Diagnostic mode must expose stream failures"
    print("OK test config, telemetry disabled")

    body, headers = request("/backend/empty.php?r=" + str(time.time_ns()))
    assert not body, "Ping endpoint must be empty"
    assert "no-store" in headers.get("Cache-Control", ""), "Ping response may be cached"
    print("OK ping endpoint")

    body, headers = request("/backend/garbage.php?ckSize=1&r=" + str(time.time_ns()))
    assert len(body) == 1048576, f"Download length: {len(body)}"
    assert "no-store" in headers.get("Cache-Control", ""), "Download response may be cached"
    assert headers.get("Content-Encoding", "identity") == "identity", "Download is compressed"
    print("OK download 1 MiB, no cache/compression")

    for size in (4, 20):
        body, _ = request("/backend/empty.php", data=b"\0" * (size * 1048576))
        assert not body, "Upload endpoint must return an empty body"
        print(f"OK upload {size} MiB, no HTTP 413")

    for path in ("/backend/getIP.php", "/results/telemetry.php", "/.env"):
        request(path, expected=404)
    print("OK unused endpoints and .env are not served")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL {error}", file=sys.stderr)
        sys.exit(1)
