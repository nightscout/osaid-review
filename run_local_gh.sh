#!/usr/bin/env bash
# Runs osaid-review on your machine with real GitHub data: repositories, pull requests, checks
# and forks, read with the GitHub CLI's session (the account `gh auth status` shows for
# github.com). You are signed in automatically as that account, and GitHub says which projects
# you may start tests in, by the same rules as the deployed tool (webapp/config/projects.toml).
# Starting a test starts a REAL run, as that account: GitHub Actions dispatches the strategy's
# workflow on real machines, and "This computer" runs the test here. The confirm page says
# so. The pages have no strip across the top: it marks fake data, and this data is real. Apart
# from starting and cancelling runs, nothing is written to GitHub. The database is in
# data/live-read/.
#
#   ./run_local_gh.sh              then open http://localhost:8000/
#   PORT=8800 ./run_local_gh.sh    another port
#   LOCAL_LAN_HOSTS=192.168.4.20,my-mac.local ./run_local_gh.sh
#                                  also reachable from the local network under those names: it
#                                  listens on every interface, and ANYONE who reaches it is signed
#                                  in as your gh account and can start real runs. Trusted
#                                  networks only.
#
# Needs gh, signed in: gh auth login. The app asks gh for the token itself, so a later gh auth
# login or gh auth switch is picked up without a restart. See docs/local-development.md.
# ./run_local_testdata.sh runs the app with invented data, and fakes every run, instead.
set -euo pipefail
cd "$(dirname "$0")"

# The CLI's own session, not a token exported in your shell (gh would use GITHUB_TOKEN)
unset GITHUB_TOKEN LOCAL_REAL_SIGNIN
if ! command -v gh >/dev/null 2>&1; then
  echo "The GitHub CLI (gh) is needed: https://cli.github.com/" >&2
  exit 1
fi
if ! gh auth status --hostname github.com >/dev/null 2>&1; then
  echo "The GitHub CLI is not signed in to github.com. Run: gh auth login" >&2
  exit 1
fi
export LOCAL_GITHUB_AUTH=gh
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
account="$(gh api user --jq .login 2>/dev/null || echo 'your gh account')"
echo "Real GitHub data, read as $account. Starting a test starts a real run on real machines, as $account."
echo "Open http://localhost:$port/"
bind=127.0.0.1
if [[ -n "${LOCAL_LAN_HOSTS:-}" ]]; then
  bind=0.0.0.0
  IFS=, read -ra lan <<<"$LOCAL_LAN_HOSTS"
  for host in "${lan[@]}"; do
    host="${host// /}"
    [[ -n "$host" ]] && echo "Also open on the network: http://$host:$port/"
  done
  echo "WARNING: anyone on the network who opens it is signed in as $account and can start real runs." >&2
fi
exec .venv/bin/python manage.py runserver "$bind:$port"
