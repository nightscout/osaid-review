#!/usr/bin/env bash
# Runs the app on your machine with no configuration: a virtualenv from the locked
# requirements, a SQLite database under data/ (a folder of its own per mode), invented demo
# data, automatic sign-in as an invented local user. Open http://localhost:8000/ (PORT changes
# the port).
#
# Requires: uv (https://docs.astral.sh/uv/). No .env and no DATABASE_URL, so manage.py picks
# osaid_review.settings_local. See the README for GITHUB_TOKEN and LOCAL_REAL_RUNS.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is needed to create the virtualenv: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi

if [[ ! -d .venv ]]; then
  uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt

mkdir -p data
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py seed_demo
echo "Open http://localhost:${PORT:-8000}/"
exec .venv/bin/python manage.py runserver "${PORT:-8000}"
