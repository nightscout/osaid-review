#!/usr/bin/env bash
# Runs osaid-review on your machine. The one script for that:
#
#   ./run_local.sh             offline (the default): invented pull requests, and a run in
#                              every state and verdict
#   ./run_local.sh live-read   real repositories and pull requests, read with GITHUB_TOKEN or,
#                              when it is not set, your GitHub CLI sign-in (gh auth token)
#   ./run_local.sh demo        offline, with the demo configuration
#                              (webapp/fixtures/projects.demo.toml), in data/demo/
#
#   PORT=8800 ./run_local.sh   serves on another port (the default is 8000)
#
# Each time it brings .venv up to the locked requirements (it needs uv), migrates the mode's own
# SQLite database under data/, loads the invented demo data, and signs you in as an invented
# person. Starting a test runs a local stand-in in every mode here. Starting real runs on real
# machines needs LOCAL_REAL_RUNS=1 set by hand with live-read: see docs/local-development.md.
set -euo pipefail
cd "$(dirname "$0")"

usage() { sed -n '2,16s/^# \{0,1\}//p' "$0"; }

mode="${1:-offline}"
case "$mode" in
  offline | demo)
    # A token or switch exported in your shell does not turn these modes live
    unset GITHUB_TOKEN LOCAL_REAL_RUNS LOCAL_REAL_SIGNIN
    if [[ "$mode" == demo ]]; then
      export DATA_DIR="${DATA_DIR:-data/demo}"
      export PROJECTS_CONFIG=webapp/fixtures/projects.demo.toml
    fi
    ;;
  live-read)
    if [[ -z "${GITHUB_TOKEN:-}" ]]; then
      if ! command -v gh >/dev/null 2>&1 || ! GITHUB_TOKEN="$(gh auth token 2>/dev/null)"; then
        echo "live-read needs GITHUB_TOKEN, or the GitHub CLI signed in (gh auth login)" >&2
        exit 1
      fi
      export GITHUB_TOKEN
    fi
    ;;
  -h | --help | help)
    usage
    exit 0
    ;;
  *)
    echo "Unknown mode: $mode" >&2
    usage >&2
    exit 2
    ;;
esac
port="${PORT:-8000}"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is needed to create the virtualenv: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 1
fi
if [[ ! -d .venv ]]; then
  uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt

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
  echo "Port $port is in use by another program. Choose another, for example: PORT=8800 ./run_local.sh $mode" >&2
  exit 1
fi

# Local settings whatever else is around (a .env would otherwise select the deployed ones); they
# refuse to load with anything but SQLite, DEBUG and localhost
export DJANGO_SETTINGS_MODULE=osaid_review.settings_local
mkdir -p data
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py seed_demo
case "$(printf %s "${LOCAL_REAL_RUNS:-}" | tr '[:upper:]' '[:lower:]')" in
  true | on | ok | y | yes | 1)  # what the settings take as true
    echo "LOCAL_REAL_RUNS is on: starting a test starts a real run on real machines, with your token." ;;
esac
echo "Mode: $mode. Open http://localhost:$port/"
exec .venv/bin/python manage.py runserver "$port"
