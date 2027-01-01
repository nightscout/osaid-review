# The JSON API

Everything the pages show and every button they have, as JSON under `/api/v1/`. Each write goes
through the same code as its page: the same checks, limits and access questions, the same audit
log, the same sentences when it refuses. The API can do nothing the page would not let that
person do.

## Signing in

Two ways, which pass the same gate as every page: someone who passes no project's access rule is
refused.

- **A browser session.** Signed in with GitHub, the endpoints just work, with CSRF on writes.
- **A personal API token,** for scripts: `Authorization: Bearer osr_...`. Make one on the
  **API tokens** page (the header's link, `/tokens/`). A token is its owner: it can do exactly what
  they can do on the pages, through the same checks and limits, and nothing more.

```sh
curl -H "Authorization: Bearer $OSR_TOKEN" https://review.example.org/api/v1/me/
```

The gate answers in JSON under `/api/`:

| Status | `code` | When |
| --- | --- | --- |
| 401 | `not_authenticated` | No session and no token (the pages redirect to the sign-in page instead) |
| 401 | `invalid_token` | A token that is unknown, revoked or expired. Never treated as no token |
| 403 | `access_denied` | The person passes no project's rule (a session is signed out, as on the pages) |
| 403 | `read_only_token` | A write with a read-only token |
| 503 | `github_unavailable` | GitHub could not be asked about the person's access |

### API tokens

- **Format.** `osr_` and 43 characters from 32 random bytes. It is shown once, on the page that
  makes it; osaid-review keeps only its SHA-256 and its first 10 characters (to tell tokens apart).
- **Life.** 30, 90 (the default) or 365 days. No token lasts for ever.
- **Read and write, or read only.** A read-only token's writes are refused (403).
- **Revoking.** On the page, at once. Only from a browser: a token cannot make or revoke tokens.
- **Last used.** Recorded, at most once a minute.
- **Not for MCP.** MCP clients connect with OAuth and tokens of their own ([mcp.md](mcp.md)),
  which the API does not take; a personal token is not taken at `/mcp`.
- **On record.** Every token made or revoked is in the audit log, and so is every start,
  cancel, refusal and autofill a token asked for, with the token (never its secret). A run
  started with a token keeps which one.

### Your GitHub access, for a token

Your access to each project is read from GitHub when you sign in and on every housekeeping run
(every 6 hours), and again at the moment of each start and cancel. Only your first sign-in waits
for that: later ones go by the saved answers and read them again in the background. Pages and the API read the
saved answers. A token's answers are read and saved separately from the browser's, as below.

What a token does not have is your own GitHub token. That stays in the browser's session, encrypted,
and is never kept for an API token. So a token request's access is read through the osaid-review
GitHub App alone:

- **A team rule** ("members of the team org/team") is always read with the App's installation in
  that organisation, for a session too. It works the same.
- **A repository permission rule** ("write access to owner/repo") is read with the App's
  installation where the App is installed on that repository, for a session too. Where it is not, a
  session asks GitHub with your own token; a token request cannot, and the rule is a no, with a
  sentence saying that only a browser session can confirm it there. When GitHub no longer accepts a
  session's sign-in (you revoked it on GitHub, say), its starts and cancels there are a 403
  `sign_in_again`: sign in on the site again.

A token never gets more than a session would, and someone who loses access on GitHub loses it for
their tokens at the next housekeeping run, or at once for a start or a cancel.

### CSRF

A write from a session needs the CSRF token, as the pages' forms do. `GET /api/v1/me/` (or any
page) sets the `csrftoken` cookie; send its value back in the `X-CSRFToken` header with each
`POST`, with the cookies. Without it the write is a 403 and nothing happens.

```sh
curl -c jar -b jar https://review.example.org/api/v1/me/
curl -c jar -b jar -H "X-CSRFToken: $(awk '/csrftoken/ {print $7}' jar)" \
  -H "Content-Type: application/json" -d '{...}' https://review.example.org/api/v1/runs/preview/
```

A request with a token needs no CSRF token: a script holds no cookie that another site could make
a browser send.

## Errors

Every error is `{"detail": "...", "code": "..."}`, with the page's own sentence as `detail`:

| Status | `code` | When |
| --- | --- | --- |
| 400 | `invalid` | The body or a filter is not what the endpoint takes (`errors` says which field) |
| 400 | `invalid_values` | The values do not fit the strategy's form (`errors`, by input) |
| 400 | `refused` | It cannot start anything: a closed pull request, no such strategy, a runner that only gives a command, more than 10 assignees, ... |
| 400 | `confirm_required` | A start without `"confirm": true` |
| 403 | `forbidden` | The person may not do this: their access (asked of GitHub at the moment of a start, a cancel or a change of assignees), someone else's run, autofill off |
| 404 | `not_found` | No such object, or a pull request no project lists |
| 405 | `method_not_allowed` | Nothing is ever edited or deleted |
| 409 | `duplicate` | The same test with the same options is already active (`duplicate` links it) |
| 409 | `ended`, `cannot_cancel` | A cancel of a run that has ended, or whose strategy cannot stop |
| 409 | `not_available` | osaid-review's bot is not installed on the repository, so its assignees are changed on GitHub |
| 429 | `limit` | The person's limit (`active_runs` when tests are already running) |
| 502 | `not_sent` | The backend would not take the request to stop a run |
| 502 | `not_assigned` | GitHub did not take the change, or not all of it; `assignees` says who is assigned now |
| 503 | `github_unavailable` | GitHub could not be asked, so nothing was done |

## Reading

The reads use only the database, as the pages do where the background sync runs: no read asks
GitHub about a pull request. A pull request list is as fresh as the last sync (every 5 minutes)
or the last Refresh. A run's state is what was saved when it was last checked (`checked_at`). A
thread in each web worker checks every active run every 30 seconds (`RUN_BACKGROUND_SYNC_SECONDS`),
and a read asks the driver about a run it shows whose saved state is stale, as the pages do:
`/runs/<id>/` when it is older than 4 seconds (`RUN_SYNC_SECONDS`), and `/runs/` for the active
runs of the page older than 60 seconds (`RUN_LIST_SYNC_SECONDS`), at most 10 per request. A
driver that cannot be reached leaves the saved state as it was.

Lists come in pages of `PULLS_PAGE_SIZE` (50) unless `?page_size=` asks for another size (at most
200). Use `?page=N`:

```json
{"count": 132, "next": ".../api/v1/pulls/?page=2", "previous": null, "results": [...]}
```

| Endpoint | What |
| --- | --- |
| `GET /api/v1/` | The endpoints below, by name |
| `GET /api/v1/pulls/` | Open pull requests of every repository a project lists (and those opened by link in a fork of one), newest update first |
| `GET /api/v1/pulls/<id>/` | One of them, with its description (`body`) |
| `GET /api/v1/runs/` | Every run, newest first, as the Runs page lists them |
| `GET /api/v1/runs/<id>/` | One run: what was asked (options, field values, instructions), its steps, verdict, what the verdict leaves open (`gap`), summary and report link |
| `GET /api/v1/autofills/` | Your own autofills, newest first |
| `GET /api/v1/autofills/<id>/` | One of yours (anyone else's is a 404, as its page is) |
| `GET /api/v1/projects/` | The projects: repositories, access rules, strategies with their runners and form fields, and whether you may start each project's tests |
| `GET /api/v1/projects/<key>/` | One project |
| `GET /api/v1/me/` | Your login, and for each project whether you may start its tests and why |

### Filters

`/pulls/`: `project` (a key), `scope` (`all`, the default, or `yours`: the projects you are part of,
as in Your projects: you have write access to the root repository or are in an access team, or
GitHub has asked you to review one of their pull requests, plus the projects you added under
Projects on that page and minus those you left out), `repo` (`owner/name`, any case),
`number`, `state` (`open`, the default, `closed` or `all`), `author`, `assignee` (a GitHub login,
any case, `@me` or `@none`: assigned to nobody), `draft` (`true` or `false`), `all_branches` (`true`
or `false`). With `project` or `scope=yours`, a submodule a project follows on a branch (`branch =`
in the root's `.gitmodules`) lists only the pull requests into that branch, unless `all_branches` is
`true`.

`project` and `scope=yours` list the repositories your tabs on the website do. Where you changed
a project's in the menu on its tab (some left out, or only the ones you chose, which may include
other projects' repositories), these filters follow it. `scope=yours` also follows the choices made
for Your projects alone in its menu, which `project` does not. `scope=all` with no `project`
follows none of them, and neither does `GET /api/v1/projects/`, which describes the projects themselves.

A pull request's `merged` is `true` or `false` as GitHub says, or `null` for a closed one whose merge
has not been read yet: it left the open list since housekeeping's `closed_pulls` step last ran, and
the list does not say whether it was merged.

`/runs/`, as on the Runs page: `who=mine`, `project` (a key, or `key/strategy`), `state` (`any`,
the default, `active`, `finished`, `failed` or `cancelled`), `pull` (an `id` from `/pulls/`),
`repo`, `number`.

`/autofills/`: `pull`, `status` (`queued`, `running`, `succeeded` or `failed`).

## Writing

| Endpoint | The page's button |
| --- | --- |
| `POST /api/v1/runs/preview/` | The strategy form's "Review and start": the confirm page. Starts nothing |
| `POST /api/v1/runs/` | The confirm page's "Start test" |
| `POST /api/v1/runs/<id>/cancel/` | The run page's "Stop" |
| `POST /api/v1/autofills/` | A test's "Autofill" |
| `POST /api/v1/pulls/refresh/` | A list's "Refresh" |
| `POST /api/v1/pulls/<id>/assignees/` | The Assignees card's "Change" |

### Starting a test: the confirm step

On the pages a test starts in two steps: the form posts to the confirm page, which restates what
will run (and warns about a fork or a first-time contributor), and its Start button starts it. The
confirm page keeps nothing on the server and carries no token: Start sends the same values again
and checks everything from nothing, with the pull request and the person's access read from
GitHub there and then. The API has the same two steps:

1. `POST /api/v1/runs/preview/` with the test: everything the confirm page checks (the strategy
   applies to the pull request, the runner, the values against the form, the person's access as
   the session last knew it, a duplicate, the limits) and what the confirm page shows. It starts
   nothing. A refusal here is a refusal at the start too.
2. `POST /api/v1/runs/` with the same body and `"confirm": true`. Without `confirm` it is a 400
   and nothing starts: the flag is the Start button, a deliberate second act. The server then
   checks everything again, as the page's start does.

```json
{
  "repo": "owner/name",
  "number": 123,
  "project": "trio",
  "strategy": "simulator",
  "runner": "actions",
  "values": {"agent_instructions": "Open the pump settings and change the basal rate."},
  "confirm": true
}
```

- `runner` is optional; without it, the first way to run the test that starts something and that
  the person can use, as on the page.
- `values` are by the form's inputs (`GET /api/v1/projects/<key>/` lists each strategy's fields).
  A value left out is the field's default; `true`/`false` for a checkbox.
- `outcome` (offline local mode only) is how the stand-in run ends, as the confirm page's field.

The preview's answer (200):

| Field | What |
| --- | --- |
| `starts` | `false` for a runner that only gives a command; then `command` is the command |
| `pull`, `project`, `strategy`, `runner` | What it is about, and how it runs |
| `options`, `instructions`, `values` | What would be asked, as the confirm page lists it |
| `warning` | `{title, text}` for a fork or a first-time contributor's pull request, else `null` |
| `status_comment` | What the bot will post on the pull request when the test ends, and what anyone can then open; empty for nothing ([the bot's comments](public-runs.md)) |
| `takes` | How long it usually takes |
| `real_run_elsewhere`, `runs_here_for_real`, `token_account` | What the confirm page says about real runs from a laptop |

The start's answer is 201 with the run (as `GET /api/v1/runs/<id>/`). A driver that refused the
start leaves the run as `start_failed` with its `failure_reason`, as its page shows it.

### Stopping a run

`POST /api/v1/runs/<id>/cancel/` with no body. Only the person who started the run, only while it
is active, only when its strategy can stop, and only while they still pass their project's rule,
asked of GitHub now. 200 with the run. A 403 `sign_in_again`, here and for a start, is a browser
session that has to sign in with GitHub again for that to be asked.

### Autofill

`POST /api/v1/autofills/` with `repo`, `number`, `project` and `strategy`. 201 with the new
autofill; 200 with the one already under way for the same test of the same commit (the page opens
that one too). Then read it with `GET /api/v1/autofills/<id>/` until `pending` is false: its
`values` are for `values` in a preview and a start.

### Refresh

`POST /api/v1/pulls/refresh/` with `project` (a key), or `scope` (`all`, the default, or `yours`),
and optionally `repo`: the list it refreshes, as `/p/<key>/`, `/all/` or `/` with its repository
filter, with your choices of repositories applied as above. It reads those repositories from GitHub now, except one refreshed by anyone within the
cooldown: then `held_back_since` says when. 200 with `repos`, the repositories it covered.

### Changing assignees

Every pull request has its `assignees`, as GitHub logins. `POST /api/v1/pulls/<id>/assignees/`
changes them on GitHub, which notifies the people added:

```json
{"add": ["example-dev", "@me"], "remove": ["sample-contributor"]}
```

Give `add`, `remove` or both, at most 10 logins each; `@me` is you, and anyone else assigned stays.
You need triage access or more to the repository, asked of GitHub now, and osaid-review's bot has to
be installed on it ([deployment.md](deployment.md#assignees)). Who is assigned is read from GitHub
first, and only the difference is sent. 200 with the pull request as it is assigned now. The audit
log says who asked, and with which token.

GitHub leaves out anyone who cannot be assigned: that is a 502 `not_assigned` naming them, and the
rest of the change stands.

## Not in the API

- **Signing in and out, and local mode's user switcher and outage switch.** These are the
  session itself.
- **The confirm page's Back button and the command page's Back.** They only draw the form again.

## What it leaves out

A pull request's sync bookkeeping (ETags, timestamps of reads), a run's driver state and the raw
inputs sent to the strategy (`options` and `field_values` say what was chosen), an autofill's
process, work folder and raw trace (`recent_steps` gives its last steps, as its page does), and any
GitHub or session token.
