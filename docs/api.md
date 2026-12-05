# The JSON API

Everything the pages show and every button they have, as JSON under `/api/v1/`. Each write goes
through the same code as its page: the same checks, limits and access questions, the same audit
log, the same sentences when it refuses. The API can do nothing the page would not let that
person do.

## Signing in

The API uses the session that signing in with GitHub sets, and passes the same gate as every page:
someone who passes no project's access rule is refused. From a browser that is signed in, the
endpoints just work.

The gate answers in JSON under `/api/`:

| Status | `code` | When |
| --- | --- | --- |
| 403 | `not_authenticated` | Nobody is signed in (the pages redirect to the sign-in page instead) |
| 403 | `access_denied` | The person passes no project's rule (and is signed out, as on the pages) |
| 503 | `github_unavailable` | GitHub could not be asked about the person's access |

### CSRF

A write from a session needs the CSRF token, as the pages' forms do. `GET /api/v1/me/` (or any
page) sets the `csrftoken` cookie; send its value back in the `X-CSRFToken` header with each
`POST`, with the cookies. Without it the write is a 403 and nothing happens.

```sh
curl -c jar -b jar https://review.example.org/api/v1/me/
curl -c jar -b jar -H "X-CSRFToken: $(awk '/csrftoken/ {print $7}' jar)" \
  -H "Content-Type: application/json" -d '{...}' https://review.example.org/api/v1/runs/preview/
```

## Errors

Every error is `{"detail": "...", "code": "..."}`, with the page's own sentence as `detail`:

| Status | `code` | When |
| --- | --- | --- |
| 400 | `invalid` | The body or a filter is not what the endpoint takes (`errors` says which field) |
| 400 | `invalid_values` | The values do not fit the strategy's form (`errors`, by input) |
| 400 | `refused` | It cannot start anything: a closed pull request, no such strategy, a runner that only gives a command, ... |
| 400 | `confirm_required` | A start without `"confirm": true` |
| 403 | `forbidden` | The person may not do this: their access (asked of GitHub at the moment of a start or a cancel), someone else's run, autofill off |
| 404 | `not_found` | No such object, or a pull request no project lists |
| 405 | `method_not_allowed` | Nothing is ever edited or deleted |
| 409 | `duplicate` | The same test with the same options is already active (`duplicate` links it) |
| 409 | `ended`, `cannot_cancel` | A cancel of a run that has ended, or whose strategy cannot stop |
| 429 | `limit` | The person's limit (`active_runs` when tests are already running) |
| 502 | `not_sent` | The backend would not take the request to stop a run |
| 503 | `github_unavailable` | GitHub could not be asked, so nothing was done |

## Reading

The reads use only the database, as the pages do where the background sync runs: no read asks
GitHub about a pull request or a driver about a run. A pull request list is as fresh as the last
sync (every 5 minutes) or the last Refresh. A run's state is what was saved when it was last
checked (`checked_at`); its page, and `/runs/<id>/status.json`, ask the driver for news.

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
| `GET /api/v1/runs/<id>/` | One run: what was asked (options, field values, instructions), its steps, verdict, summary and report link |
| `GET /api/v1/autofills/` | Your own autofills, newest first |
| `GET /api/v1/autofills/<id>/` | One of yours (anyone else's is a 404, as its page is) |
| `GET /api/v1/projects/` | The projects: repositories, access rules, strategies with their runners and form fields, and whether you may start each project's tests |
| `GET /api/v1/projects/<key>/` | One project |
| `GET /api/v1/me/` | Your login, and for each project whether you may start its tests and why |

### Filters

`/pulls/`: `project` (a key), `scope` (`all`, the default, or `yours`: the projects with a test
you may start, as on the home page), `repo` (`owner/name`, any case), `number`, `state` (`open`,
the default, `closed` or `all`), `author`, `draft` (`true` or `false`).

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
| `takes` | How long it usually takes |
| `real_run_elsewhere`, `runs_here_for_real`, `token_account` | What the confirm page says about real runs from a laptop |

The start's answer is 201 with the run (as `GET /api/v1/runs/<id>/`). A driver that refused the
start leaves the run as `start_failed` with its `failure_reason`, as its page shows it.

### Stopping a run

`POST /api/v1/runs/<id>/cancel/` with no body. Only the person who started the run, only while it
is active, only when its strategy can stop, and only while they still pass their project's rule,
asked of GitHub now. 200 with the run.

### Autofill

`POST /api/v1/autofills/` with `repo`, `number`, `project` and `strategy`. 201 with the new
autofill; 200 with the one already under way for the same test of the same commit (the page opens
that one too). Then read it with `GET /api/v1/autofills/<id>/` until `pending` is false: its
`values` are for `values` in a preview and a start.

### Refresh

`POST /api/v1/pulls/refresh/` with `project` (a key), or `scope` (`all`, the default, or `yours`),
and optionally `repo`: the list it refreshes, as `/p/<key>/`, `/all/` or `/` with its repository
filter. It reads those repositories from GitHub now, except one refreshed by anyone within the
cooldown: then `held_back_since` says when. 200 with `repos`, the repositories it covered.

## Not in the API

- **Signing in and out, and local mode's user switcher and outage switch.** These are the
  session itself.
- **The confirm page's Back button and the command page's Back.** They only draw the form again.

## What it leaves out

A pull request's sync bookkeeping (ETags, timestamps of reads), a run's driver state and the raw
inputs sent to the strategy (`options` and `field_values` say what was chosen), an autofill's
process, work folder and raw trace (`recent_steps` gives its last steps, as its page does), and any
GitHub or session token.
