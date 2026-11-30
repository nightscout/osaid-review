# osaid-review

A web app for starting tests of pull requests to open-source automated insulin delivery
software, and reading the results. It is built and run by people who maintain that software.
It is not a medical device and gives no medical or dosing advice.

## Run it locally

```sh
./run_local_testdata.sh   # invented data; needs uv; then open http://localhost:8000/
./run_local_gh.sh         # real GitHub data, read with your GitHub CLI session (gh auth login)
```

`PORT=8800` before either serves on another port.

`run_local_testdata.sh` needs no configuration and no GitHub account. It creates `.venv`,
installs the locked requirements, migrates a SQLite database under `data/`, loads invented demo data (pull requests, and a run in every state
and verdict) and signs you in as an invented user. The footer switches between invented users and
simulates a GitHub outage; a strip at the top of every page marks the data as fake. Modes, commands and a
tour of every screen and state: [docs/local-development.md](docs/local-development.md).

`run_local_gh.sh` reads real repositories, pull requests, checks and forks instead, as the
account the GitHub CLI is signed in to, and starting a test there starts a real run on real
machines, as that account: the confirm page says so, and the pages have no strip. Only the
invented data of `run_local_testdata.sh` has fake runs. You are signed in as that account, and
GitHub says which projects you may start tests in, by the same rules as the deployed tool. Every
GitHub read goes through one gateway (`webapp/github/`), which asks `gh auth token` for the
session's token itself, so a later `gh auth login` or `gh auth switch` is picked up without a
restart. It keeps its data in `data/live-read/`.

## Layout

The Django project is in `webapp/`: the apps, the settings (`webapp/osaid_review/`), templates,
static files, the projects configuration (`webapp/config/`), local-mode fixtures and the tests.
`manage.py`, the two `run_local_*.sh` scripts, `pyproject.toml`, the requirements and `docs/` stay
at the top, and so
do what a running copy keeps: `.venv`, `.env` and `data/`. The apps are imported from `webapp/`
(`manage.py` and pytest put it on the Python path), so a server needs the same, for example
`gunicorn --pythonpath webapp osaid_review.wsgi`. `os-aid-review-kit/` is a separate project.

## Status

Phase 1 (the whole app, locally) is built. Phase 2 (GitHub Apps and real sign-in) is written and
tested against mocks; it has not met a real GitHub App, because none exists yet. What has met real
GitHub, and what has only met mocks and fixtures:

| Part | Checked against |
|---|---|
| Live-read gateway: a repository, `.gitmodules`, open pull requests (with ETag, a 304 on the second read), one pull request, forks through GraphQL | Real GitHub, with a personal token |
| Pull request page reads: detail and `body_html`, timeline, review threads, commits, files and compare (several pages each), checks, annotations, job steps and log tail, list-row facts (GraphQL), media fetched with and without a range | Real GitHub, with a personal token, read only: two public pull requests |
| `github_workflow` driver: `sync` and `artifacts`, read only | One completed real run |
| Dispatch response field names | The current REST documentation only |
| `github_workflow` dispatch and cancel | Mocked HTTP only |
| GitHub App credentials, sign-in, installation tokens | Mocks only |
| Team and permission checks for the access rules | Mocks and invented fixtures only |
| `trio_harness` result adapter | The shape of one real downloaded run, not end to end |
| Every screen and state in the interface design | The seeded demo data (`docs/local-development.md`) |

## To verify once the GitHub Apps exist

Each is one branch in the code, so either answer needs a setting at most:

- Whether a GitHub App user token reports a person's real `permissions` on a public repository
  where the App is not installed (the write-access rule for Loop and Nocturne). If not, set
  `ACCESS_PERMISSION_VIA_USER_TOKEN=false` and give those projects a team rule or install the App.
- Whether an installation token reads public repositories outside its installation
  (`loopandlearn/*`, `LoopKit/*`). If not, set `GITHUB_READ_TOKEN` (public read only).
- What the forks query returns with a user token (private forks only where the App is installed).
- Whether `/collaborators/{login}/permission` needs more than Metadata read.
- The real OAuth round trip (`LOCAL_REAL_SIGNIN=1` on `http://localhost:8000`, not `127.0.0.1`).
- Whether an installation token reads the check runs, jobs and logs of public repositories
  outside its installation (the pull request page's Checks tab). If not, set
  `GITHUB_READ_TOKEN` (public read only), which is used for them as it is for the rest.
- Whether the `private-user-images` addresses in a description's `body_html` load through the
  media proxy within their expiry (about five minutes; the pull request is cached for four).

## Not done yet

- Phase 3, deployment: Postgres, object storage, container, infrastructure. Nothing is written.
  When it is, the reverse proxy must keep the query string of `/media/` out of its access log:
  it carries GitHub's short-lived signed address of an image or video. It also needs a shared
  cache: `CACHE_URL` pointing at Redis, and the `redis` package in the image (see
  [Cache](#cache)).
- The follow-ups for the test harness (plan section 11): emit `osaid-review-result`, pin the
  commit, build pull requests that live in a fork, attribution, no secrets in the build step.
- Trio has `forks = false` until the harness is confirmed to build a pull request in a fork.
- The limit check (one test at a time on this computer, per-person per-day) is not atomic: two
  simultaneous starts can both pass. It becomes so with `select_for_update` on Postgres. GitHub
  Actions runs have no limit on how many go at once: GitHub queues them.
- Results are collected when a run is first opened after it finishes; there is no background job,
  so a run nobody opens before the strategy's files expire loses its report.

## Configuration

`webapp/config/projects.toml` lists the projects, who may start tests in each, and their test strategies.
`webapp/config/projects.example.toml` documents every key. Check a change with
`.venv/bin/python manage.py check_config [path]`; CI runs it too, and a bad file stops start-up.
To add one: [a project](docs/adding-a-project.md), [a strategy](docs/adding-a-strategy.md) (read
its risk review first), and the [result contract](docs/result-contract.md) a strategy's run
should follow.

Settings from the environment: `PROJECTS_CONFIG` (another config file), `GITHUB_APP_SLUG`
(default `osaid-review`, for the install link), `DOCS_BASE_URL` (where the docs are linked from),
`PULLS_FRESH_SECONDS` (how old a repository's pull request list may get before it is read again,
default 180), `PULLS_FACTS_SECONDS` (how old the rows' CI checks and reviews may get while the
list itself has not changed, default 600), `PULLS_REFRESH_COOLDOWN_SECONDS` (how often the lists'
Refresh button may read a repository again, shared by everyone, default 60), and, in local mode
only, `GITHUB_TOKEN` and `LOCAL_REAL_SIGNIN=1`.
Phase 2 adds, per connection, `CONN_<NAME>_APP_ID`, `CONN_<NAME>_PRIVATE_KEY` and
`CONN_<NAME>_INSTALLATION_ID`; for the sign-in App, `GITHUB_APP_CLIENT_ID` and
`GITHUB_APP_CLIENT_SECRET`; and `SESSION_TOKEN_KEY` (a Fernet key). Outside local mode a missing
one stops start-up and names the variable. `CACHE_URL` and `CACHE_KEY_PREFIX` choose the cache
(below).

### Cache

The app keeps what GitHub said in Django's cache: REST replies with their ETags (so reading one
again is a free 304), a pull request's parsed reads (30 seconds to an hour), which installation
of the App covers a repository or organisation and whether the home installation reads a public
repository (10 minutes), and the short pause after a failed run check. `CACHE_URL` says where:

- Unset, as in local development and the tests: each process's own memory, up to 5000 entries,
  lost on restart. Nothing to set up.
- A deployment: a Redis server, shared by every process and kept across restarts, for example
  `CACHE_URL=redis://cache.internal:6379/0`, or `rediss://:password@cache.internal:6380/0` for
  TLS with a password. This is Django's built-in `RedisCache`, which needs the `redis` package.
  It is not in `requirements.txt`: install it in the deployment's image, pinned with its hash.
  Backend options go in the query string (`?socket_timeout=2`); connect and read timeouts
  default to 1 second. `CACHE_KEY_PREFIX` (default `osaid-review`) keeps two deployments that
  share a server apart. Other django-environ cache URLs work too, such as memcached through
  `pymemcache://host:11211` with the `pymemcache` package.

No token goes in the cache, because a cache server is usually reachable without authentication
or encryption by anything on its network. App installation tokens and the personal token of the
local modes stay in each process's memory, so each process asks GitHub for its own installation
tokens. The token GitHub gives a person at sign-in stays encrypted in their session, in the
database.

A cache server that is down or slow costs misses, and a warning in the log at most once a
minute, never an error page. After a connection error or a timeout each process leaves the cache
alone for 30 seconds, so a server that does not answer costs one timeout rather than one per
read. (allauth's own rate limits use the cache directly; they guard its password and signup
forms, which sign-in with GitHub alone does not show.)

Code reaches the cache only through `osaid_review/caching.py`, whose `key()` hashes anything
built from a URL or a name. When the shape of a cached value changes (the dataclasses in
`github/gateway.py`), bump `VERSION` in `osaid_review/cacheconfig.py` so that a shared cache
that outlives the deploy is not read by the new code.

### GitHub App permissions

The read App (App A) reads everything the pull request page shows, so besides Metadata,
Pull requests and Organization Members (all read) it needs Contents: read (commits and
comparisons), Checks: read, Actions: read (workflow runs, jobs and logs) and Commit statuses:
read. An installation that has not accepted the new permissions cannot show checks, logs or
commit diffs: GitHub answers 404, which the page treats as "not available".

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
