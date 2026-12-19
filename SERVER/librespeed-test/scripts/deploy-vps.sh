#!/usr/bin/env bash
# Called from the uploaded staging directory. Existing database volumes are retained.
set -Eeuo pipefail
source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
target=/opt/librespeed-test
backup_file=""

rollback() {
  status=$?
  trap - ERR
  if [[ -n "$backup_file" && -f "$backup_file" ]]; then
    echo "Deployment failed; restoring the previous web/config files." >&2
    tar -xzf "$backup_file" -C "$target"
    (cd "$target" && docker compose up -d --force-recreate --no-deps --quiet-pull --wait web) || true
    echo "Recovery archive retained at $backup_file; database volumes were not deleted." >&2
  fi
  exit "$status"
}
trap rollback ERR

if [[ -d "$target" && -n "$(ls -A "$target")" ]]; then
  grep -Fxq 'name: librespeed-test' "$target/compose.yaml" || {
    echo 'Existing target is not this project.' >&2
    exit 1
  }
  backup_file="$(mktemp /tmp/librespeed-before-api.XXXXXX)"
  tar --exclude='.env' --exclude='.venv' --exclude='.git' --exclude='__pycache__' -czf "$backup_file" -C "$target" .
fi

mkdir -p "$target/server"
if [[ "$source_dir" != "$target" ]]; then
  cp -a "$source_dir/server/." "$target/server/"
  cp "$source_dir/compose.yaml" "$target/compose.yaml"
fi
bash "$source_dir/scripts/setup-vps.sh"
python3 "$source_dir/scripts/init-env.py" --env-file "$target/.env" --vps
cd "$target"
docker compose config --quiet
docker compose up -d --build --quiet-pull --wait --wait-timeout 180 database cache api measurement

# Uses its own temporary PostgreSQL database and Redis prefix, never production rows.
docker compose exec -T api python -m unittest discover -s tests -v

if [[ "$source_dir" != "$target" ]]; then
  for directory in web config vendor scripts; do
    mkdir -p "$target/$directory"
    cp -a "$source_dir/$directory/." "$target/$directory/"
  done
  cp "$source_dir/.env.example" "$source_dir/.gitignore" "$source_dir/.gitattributes" "$target/"
fi
docker compose up -d --force-recreate --no-deps --quiet-pull --wait --wait-timeout 120 web
python3 scripts/check.py
trap - ERR
if [[ -n "$backup_file" ]]; then rm -- "$backup_file"; fi
echo 'Deployment and storage tests completed. PostgreSQL data is persistent.'
