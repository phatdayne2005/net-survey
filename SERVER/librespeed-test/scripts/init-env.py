import argparse
import os
from pathlib import Path
import secrets

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
parser.add_argument("--vps", action="store_true")
args = parser.parse_args()
path = args.env_file
text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
values = {}
for line in text.splitlines():
    if line.strip() and not line.lstrip().startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
defaults = {
    "HTTP_BIND_ADDRESS": "0.0.0.0" if args.vps else "127.0.0.1", "HTTP_PORT": "80" if args.vps else "8080",
    "POSTGRES_DB": "librespeed", "POSTGRES_USER": "librespeed",
    "POSTGRES_PASSWORD": secrets.token_hex(32), "ANALYTICS_API_KEY": secrets.token_hex(32),
    "CACHE_TTL_SECONDS": "900", "TEST_POINT_ID": "vps-demo-01",
}
lines = text.rstrip().splitlines()
for key, value in defaults.items():
    if not values.get(key):
        lines = [line for line in lines if not line.startswith(key + "=")]
        lines.append(key + "=" + value)
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
if os.name != "nt":
    path.chmod(0o600)
print("Environment ready; existing values preserved; secrets not printed.")
