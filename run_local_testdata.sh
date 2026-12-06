#!/usr/bin/env bash
# Runs osaid-review on your machine with invented data and no GitHub at all: invented pull
# requests, a run in every state and verdict, and automatic sign-in as an invented person (the
# footer switches between them). Starting a test runs a local stand-in that fakes the run: the one
# mode that fakes anything. The database is in data/.
#
#   ./run_local_testdata.sh              then open http://localhost:8000/
#   PORT=8800 ./run_local_testdata.sh    another port
#
# DATA_DIR=data/demo PROJECTS_CONFIG=webapp/fixtures/projects.demo.toml ./run_local_testdata.sh
# runs it with the demo configuration, in a database of its own. ./run_local_gh.sh runs the app
# with real GitHub data instead.
set -euo pipefail
cd "$(dirname "$0")"

# Nothing exported in your shell turns this into a mode that reads GitHub
unset GITHUB_TOKEN LOCAL_GITHUB_AUTH LOCAL_REAL_SIGNIN
port="${PORT:-8000}"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is needed to create the virtualenv: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
if [[ ! -d .venv ]]; then
  uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt
# The static tools agentic review runs (Semgrep, TruffleHog, Trivy and its database), at the image's
# pinned versions, into .tools/. The first time takes a minute; after that it checks and moves on.
.venv/bin/python deploy/tools/install.py

# Before the database work, so a busy port is reported first
if ! .venv/bin/python - "$port" <<'EOF'
import socket, sys
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as runserver does
try:
    s.bind(("127.0.0.1", int(sys.argv[1])))
except OSError:
    sys.exit(1)
EOF
then
  echo "Port $port is in use by another program. Choose another, for example: PORT=8800 $0" >&2
  exit 1
fi

# Local settings whatever else is around (a .env would otherwise select the deployed ones); they
# refuse to load with anything but SQLite, DEBUG and localhost
export DJANGO_SETTINGS_MODULE=osaid_review.settings_local
mkdir -p data
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py seed_demo
echo "Invented data. Open http://localhost:$port/"
exec .venv/bin/python manage.py runserver "$port"
