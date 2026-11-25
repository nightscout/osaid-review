# osaid-review

A web app for starting tests of pull requests to open-source automated insulin delivery
software, and reading the results. It is built and run by people who maintain that software.
It is not a medical device and gives no medical or dosing advice.

Status: the scaffold and the registry (`config/projects.toml`, the Test strategies page). The other pages are placeholders until later milestones fill them in.

## Run it locally

```sh
scripts/run_local.sh      # needs uv; then open http://localhost:8000/
```

No configuration is needed. It creates `.venv`, installs the locked requirements, migrates a
SQLite database under `data/`, and signs you in as an invented user from
`config/local_users.toml`. The footer switches between those users, each a set of invented GitHub
facts (teams and permissions) that the access rules are evaluated against, using the invented
repositories in `fixtures/github.toml`. A footer button simulates a GitHub outage. A strip at the
top of every page says the app is in local mode.

## Configuration

`config/projects.toml` lists the projects, who may start tests in each, and their test strategies.
`config/projects.example.toml` documents every key. Check a change with
`.venv/bin/python manage.py check_config [path]`; CI runs it too, and a bad file stops start-up.
Settings from the environment: `PROJECTS_CONFIG` (another config file), `GITHUB_APP_SLUG` (default
`osaid-review`, used for the install link) and `DOCS_BASE_URL` (where the docs are linked from).

Optional environment variables (local mode only):

- `GITHUB_TOKEN`: a personal token, for reading real repositories ("live read").
- `LOCAL_REAL_RUNS=1`, with a token: starts real runs on real machines ("live runs").

## Checks

```sh
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Dependencies are locked with hashes. After changing `pyproject.toml`:

```sh
uv pip compile pyproject.toml --generate-hashes --universal --python-version 3.12 -o requirements.txt
uv pip compile pyproject.toml --extra dev --generate-hashes --universal --python-version 3.12 -o requirements-dev.txt
```
