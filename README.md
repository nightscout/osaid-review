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
GitHub says which projects you may start tests in and which you are part of, by the same rules as the deployed tool. Every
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
`gunicorn --pythonpath webapp osaid_review.wsgi`. `deploy/` holds the image and its entrypoint,
`infra/` the Terraform and scripts that deploy it ([docs/deployment.md](docs/deployment.md)).
`os-aid-review-kit/` is a separate project.

## GitHub's addresses

Swap `github.com` for this server's name in a pull request's or a repository's address and the app
opens the same thing (`webapp/pulls/github_paths.py`), signing you in first if need be:

| GitHub address | Lands on |
| --- | --- |
| `/<owner>/<repo>/pull/<n>` (with or without a trailing slash) | `/pr/<owner>/<repo>/<n>/` |
| `…/pull/<n>/files`, `…/pull/<n>/changes` | its Files tab |
| `…/pull/<n>/commits` | its Commits tab |
| `…/pull/<n>/commits/<sha>` | that commit in the pull request |
| `…/pull/<n>/checks` | its Checks tab |
| `…/pull/<n>/<anything else>` | its overview |
| `/<owner>/<repo>/pulls`, `/<owner>/<repo>` | `/all/?repo=<owner>/<repo>` |

A pull request opens as a pasted link does in the search box: a fork through its project, in
GitHub's case for the names. A public fork in a project that takes no forks (Trio) opens too
when its owner can use osaid-review, with no test offered on it
([adding a project](docs/adding-a-project.md#forks-and-private-repositories)). On a list, GitHub's `?q=` words `author:@me` (or your own login),
`draft:false` and `sort:updated-asc` become the list's Mine, Hide drafts and oldest-first; other
words are left out. Something the app cannot show (a repository no project lists, one it cannot
read, a pull request that is not there) is a 404 saying why, with a link to the same address on
GitHub; a GitHub outage is the usual 503 page. These routes come after all of the app's own, and
never take a first segment the app uses (`RESERVED` in that file: `pr`, `runs`, `accounts`,
`api`, `tokens`, `mcp`, `oauth` and more); a test fails when a new top-level route is not reserved.

## Autofill

Each test on a pull request's Agentic testing tab has two buttons: Manual opens its form, and
Autofill has an agent fill it in. The agent reads the pull request, its diff, its earlier tests and
the strategy's facts file (`webapp/config/autofill/`), and searches the code at the head commit for
the screen and the action that reach the change. The person checks the values, each with the
agent's reason, and starts the test through the usual confirm page. A value the form refuses goes
back to its default. A strategy offers it with an `autofill` block
([adding a strategy](docs/adding-a-strategy.md)), to people who can start the test, 20 a day each.

It is `claude -p`, run by `manage.py autofill_run <id>` in a process of its own, in `autofill/<id>/`
in the data folder. Two run at once, with agentic reviews, and the others
[wait](docs/deployment.md#the-queue).
The code is GitHub's tarball of the head commit, less `.claude/`, `CLAUDE.md`, `CLAUDE.local.md`
and `AGENTS.md`. The session may only Read, Glob and Grep inside that folder (no shell, writes, web,
MCP servers or settings files) and stops at 40 turns, $3 or 10 minutes. Its environment is HOME,
PATH, USER, LOGNAME, SHELL, LANG, LC_ALL, LC_CTYPE, TMPDIR and `CLAUDE_CODE_OAUTH_TOKEN`, never this
app's secrets or GitHub tokens.

Credentials, as the test harness's CI gives them: `CLAUDE_CODE_OAUTH_TOKEN` (from
`claude setup-token`) when it is set, else the `claude` command's own login on this computer.

`AUTOFILL_BACKEND` is `auto` (default), `claude`, `fake` or `off`. Auto is a stand-in offline (it
reads no code and invents an answer from the title), the `claude` command in live read when it is
installed, and deployed, the `claude` command only with `CLAUDE_CODE_OAUTH_TOKEN` set; otherwise
off, with no Autofill button. `AUTOFILL_MODEL` defaults to `claude-opus-5-5`.

## API

Pull requests, runs, your autofills, the projects and your access, as JSON under `/api/v1/`, and
the pages' buttons: autofill, the confirm step and the start of a test, stopping one, and a list's
Refresh ([docs/api.md](docs/api.md)). It goes through the same code and checks as the pages, with
the same gate, from a browser session or with a personal API token (`/tokens/`).

## MCP

The same as Model Context Protocol tools at `/mcp`, for an MCP client a person connects by
signing in with GitHub ([docs/mcp.md](docs/mcp.md)). osaid-review is its own OAuth authorization
server for it, and issues its own short-lived tokens bound to `/mcp`; starting a test there keeps
the confirm step.

## Admin

Django's admin at `/admin/`, for users with staff status ([docs/admin.md](docs/admin.md)): every
record the app keeps, read-only, and users and groups. Each project has a group there ("Trio
testers", "Loop testers") whose members may start its tests whatever GitHub's access rule says
about them; the rule and the group are two ways to the same access, decided in one place.
`python manage.py make_admin <github-login>` makes the first administrator.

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
| Nocturne's browser test (`nightscout/nocturne-test-harness`) | The strategy's form against a summary of the harness workflow's inputs (`webapp/tests/fixtures/nocturne-browser-test.toml`). The harness's own tests are in its repository. It has not run: that repository does not exist yet |
| Every screen and state in the interface design | The seeded demo data (`docs/local-development.md`) |
| Autofill's `claude -p` session | One small real call with the same flags and another prompt, which showed where `--json-schema`'s answer comes in the stream; a real autofill has not run. Its tests play a recorded stream |
| Autofill's tarball of the head commit | Mocked HTTP only |

## To verify once the GitHub Apps exist

Each is one branch in the code, so either answer needs a setting at most:

- Whether a GitHub App user token reports a person's real `permissions` on a public repository
  where the App is not installed (the write-access rule for Loop and Nocturne). If not, set
  `ACCESS_PERMISSION_VIA_USER_TOKEN=false` and give those projects a team rule or install the App.
- Whether an installation token reads public repositories outside its installation
  (`loopandlearn/*`, `LoopKit/*`). If not, set `GITHUB_READ_TOKEN` (public read only).
- Rockit's repositories (the Nascence-Biomed organisation) are almost all private: they are
  listed, and their pull requests read, only once App A is installed in that organisation.
- UnifiedAID's repositories (the open-source-aid organisation) are mostly public, but several
  drivers are private: those are listed only once App A is installed there too.
- What the forks query returns with a user token (private forks only where the App is installed).
- Whether `/collaborators/{login}/permission` needs more than Metadata read.
- The real OAuth round trip (`LOCAL_REAL_SIGNIN=1` on `http://localhost:8000`, not `127.0.0.1`).
- Whether an installation token reads the check runs, jobs and logs of public repositories
  outside its installation (the pull request page's Checks tab). If not, set
  `GITHUB_READ_TOKEN` (public read only), which is used for them as it is for the rest.
- Whether the `private-user-images` addresses in a description's `body_html` load through the
  media proxy within their expiry (about five minutes; the pull request is cached for four).
- Nocturne's browser test, once `nightscout/nocturne-test-harness` exists and App B is installed
  on it: that Nocturne's e2e images build on a GitHub-hosted runner within the job's time, that the
  agent signs in with the login link, and that the report and verdict come back. The strategy and
  its connection go in only after that repository, its installation and its variable exist
  (`docs/deployment.md`, App B).

## Not done yet

- Phase 3, deployment, is written ([docs/deployment.md](docs/deployment.md)): Terraform for
  Scaleway (a serverless container, PostgreSQL, a private bucket for reports, the cache in a
  database table), and the workflows that apply it and deploy. It waits on the GitHub Apps. A
  reverse proxy put in front of it must keep the query string of `/media/` out of its access log:
  it carries GitHub's short-lived signed address of an image or video (gunicorn logs no requests).
- The follow-ups for the test harness (plan section 11): emit `osaid-review-result`, pin the
  commit, build pull requests that live in a fork, attribution, no secrets in the build step.
- Trio has `forks = false` until the harness is confirmed to build a pull request in a fork.
- The limit check (one test at a time on this computer, per-person limit) is not atomic: two
  simultaneous starts can both pass. It becomes so with `select_for_update` on Postgres. GitHub
  Actions runs have no limit on how many go at once: GitHub queues them.
- Results are collected by the background run sync (`webapp/runs/background.py`), within about
  30 seconds of a run finishing, or when the run is opened first. Where that thread does not run
  (`runserver`, `RUN_BACKGROUND_SYNC=false`), a run nobody opens before the strategy's files
  expire loses its report.
- Autofills and agentic reviews run on the web server itself. The app can hand them to a worker
  container instead ([the queue](docs/deployment.md#the-queue)), which the Terraform does not make
  yet.

## Agentic review

The Agentic review tab of a pull request has an automated review of its head commit that follows
`os-aid-review-kit/`: its tier presets, its static checks with its own rules where the tools are
installed, a model's fresh-context review with findings labelled important, nit or pre-existing,
and a record in the kit's shape with the human review pending. It runs no pull request code; its
tests entry is the pull request's own CI. The tools (Semgrep, TruffleHog, Trivy and its database,
and SwiftLint on Linux) are pinned in `deploy/tools/install.py`, which the image runs and `run_local_gh.sh` and
`run_local_testdata.sh` run into `.tools/`. See [docs/agentic-review.md](docs/agentic-review.md).

## Configuration

`webapp/config/projects.toml` lists the projects, who may start tests in each, and their test strategies.
`webapp/config/projects.example.toml` documents every key. Check a change with
`.venv/bin/python manage.py check_config [path]`; CI runs it too, and a bad file stops start-up.
To add one: [a project](docs/adding-a-project.md), [a strategy](docs/adding-a-strategy.md) (read
its risk review first), and the [result contract](docs/result-contract.md) a strategy's run
should follow.

Settings from the environment: `AUTOFILL_BACKEND`, `AUTOFILL_MODEL` and
`CLAUDE_CODE_OAUTH_TOKEN` ([Autofill](#autofill)), `REVIEW_KIT_DIR`, `REVIEW_TOOL_SECONDS` and
`REVIEW_TRIVY_CACHE_DIR` ([Agentic review](docs/agentic-review.md)), `PROJECTS_CONFIG` (another config file), `GITHUB_APP_SLUG`
(default `osaid-review`, for the install link), `DOCS_BASE_URL` (where the docs are linked from),
`PULLS_FRESH_SECONDS` (how old a repository's pull request list may get before it is read again,
default 180), `PULLS_FACTS_SECONDS` (how old the rows' CI checks and reviews may get while the
list itself has not changed, default 600), `PULLS_REFRESH_COOLDOWN_SECONDS` (how often the lists'
Refresh button may read a repository again, shared by everyone, default 60),
`GITHUB_WEBHOOK_SECRET` (what GitHub's webhook signs with; unset, none is taken:
[docs/deployment.md](docs/deployment.md#githubs-webhook)), `PULLS_EVENT_SECONDS` (how often a
repository its events name may be read, default 20), `TASKS_AT_ONCE` (how many autofills and agentic
reviews run at once, default 2; the rest of [the queue's](docs/deployment.md#the-queue) start with
`TASK`), and, in local mode only, `GITHUB_TOKEN` and
`LOCAL_REAL_SIGNIN=1`.
Phase 2 adds, per connection, `CONN_<NAME>_APP_ID`, `CONN_<NAME>_PRIVATE_KEY` and
`CONN_<NAME>_INSTALLATION_ID`; for the sign-in App, `GITHUB_APP_CLIENT_ID` and
`GITHUB_APP_CLIENT_SECRET`; and `SESSION_TOKEN_KEY` (a Fernet key). Outside local mode a missing
one stops start-up and names the variable. `CACHE_URL` and `CACHE_KEY_PREFIX` choose the cache
(below). `DATABASE_URL` names the database (SQLite by default, PostgreSQL deployed), and
`DB_CONN_MAX_AGE` how long a connection is kept (default 60 seconds). With `S3_BUCKET` set, reports
are kept in that bucket instead of under `data/`, with `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`,
`S3_ENDPOINT_URL` and `S3_REGION` (Scaleway's `fr-par` by default).

### Cache

The app keeps what GitHub said in Django's cache: REST replies with their ETags (so reading one
again is a free 304), a pull request's parsed reads (30 seconds to an hour), and the short pause
after a failed run check. Where the GitHub Apps are installed, whether App A's home installation
reads public repositories, and each project's discovered repositories are not cached: `manage.py
housekeeping` saves them in the database every 6 hours, and the app reads them there
([docs/deployment.md](docs/deployment.md), "Housekeeping"). `CACHE_URL` says where the cache is:

- Unset, as in local development and the tests: each process's own memory, up to 5000 entries,
  lost on restart. Nothing to set up.
- A deployment: a table in the app's own database, `CACHE_URL=dbcache://osaid_review_cache`, as
  the Scaleway deployment does (`manage.py createcachetable` makes it; `deploy/entrypoint.sh
  migrate` runs that). Shared by every process and kept across restarts, at a query per read.
- Or a Redis server, for example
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
