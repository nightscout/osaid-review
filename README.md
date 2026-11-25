# osaid-review

A web app for starting tests of pull requests to open-source automated insulin delivery
software, and reading the results. It is built and run by people who maintain that software.
It is not a medical device and gives no medical or dosing advice.

## Run it locally

```sh
scripts/run_local.sh      # needs uv; then open http://localhost:8000/
```

No configuration is needed. It creates `.venv`, installs the locked requirements, migrates a
SQLite database under `data/`, loads invented demo data (pull requests, and a run in every state
and verdict) and signs you in as an invented user. The footer switches between invented users and
simulates a GitHub outage; a strip at the top of every page names the mode. Modes, commands and a
tour of every screen and state: [docs/local-development.md](docs/local-development.md).

## Status

Phase 1 (the whole app, locally) is built. Phase 2 (real GitHub sign-in) is in progress. What has
met real GitHub, and what has only met mocks and fixtures:

| Part | Checked against |
|---|---|
| Live-read gateway: a repository, `.gitmodules`, open pull requests (with ETag, a 304 on the second read), one pull request, forks through GraphQL | Real GitHub, with a personal token |
| `github_workflow` driver: `sync` and `artifacts`, read only | One completed real run |
| Dispatch response field names | The current REST documentation only |
| `github_workflow` dispatch and cancel | Mocked HTTP only |
| GitHub App credentials, sign-in, installation tokens | Mocks only |
| Team and permission checks for the access rules | Mocks and invented fixtures only |
| `trio_harness` result adapter | The shape of one real downloaded run, not end to end |
| Every screen and state in the interface design | The seeded demo data (`docs/local-development.md`) |

## Not done yet

- Phase 3, deployment: Postgres, object storage, container, infrastructure. Nothing is written.
- The follow-ups for the test harness (plan section 11): emit `osaid-review-result`, pin the
  commit, build pull requests that live in a fork, attribution, no secrets in the build step.
- Trio has `forks = false` until the harness is confirmed to build a pull request in a fork.
- The limit check (slots, per-person per-day) is not atomic: two simultaneous starts can both
  pass. It becomes so with `select_for_update` on Postgres.
- Results are collected when a run is first opened after it finishes; there is no background job,
  so a run nobody opens before the strategy's files expire loses its report.

## Configuration

`config/projects.toml` lists the projects, who may start tests in each, and their test strategies.
`config/projects.example.toml` documents every key. Check a change with
`.venv/bin/python manage.py check_config [path]`; CI runs it too, and a bad file stops start-up.
To add one: [a project](docs/adding-a-project.md), [a strategy](docs/adding-a-strategy.md) (read
its risk review first), and the [result contract](docs/result-contract.md) a strategy's run
should follow.

Settings from the environment: `PROJECTS_CONFIG` (another config file), `GITHUB_APP_SLUG`
(default `osaid-review`, for the install link), `DOCS_BASE_URL` (where the docs are linked from),
`PULLS_FRESH_SECONDS` (how old a repository's pull request list may get before it is read again,
default 180), and, in local mode only, `GITHUB_TOKEN` and `LOCAL_REAL_RUNS=1`.

## Checks

```sh
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/python manage.py check_config
```

Dependencies are locked with hashes. After changing `pyproject.toml`:

```sh
uv pip compile pyproject.toml --generate-hashes --universal --python-version 3.12 -o requirements.txt
uv pip compile pyproject.toml --extra dev --generate-hashes --universal --python-version 3.12 -o requirements-dev.txt
```
