# The JSON API

What the pages show, as JSON, under `/api/v1/`. It is read only: starting, cancelling and
autofilling a test stay on the pages, behind their confirm steps.

## Signing in

The API uses the session that signing in with GitHub sets, and passes the same gate as every page:
someone who passes no project's access rule is refused. There are no API tokens. From a browser
that is signed in, the endpoints just work; a script can send that browser's `sessionid` cookie.

The gate answers in JSON under `/api/`:

| Status | `code` | When |
| --- | --- | --- |
| 403 | `not_authenticated` | Nobody is signed in (the pages redirect to the sign-in page instead) |
| 403 | `access_denied` | The person passes no project's rule (and is signed out, as on the pages) |
| 503 | `github_unavailable` | GitHub could not be asked about the person's access |

Every write method (`POST`, `PUT`, `PATCH`, `DELETE`) answers 405.

## Reading

The API reads only the database, as the pages do where the background sync runs: no request asks
GitHub about a pull request or a driver about a run. A pull request list is as fresh as the last
sync (every 5 minutes). A run's state is what was saved when it was last checked (`checked_at`);
its page, and `/runs/<id>/status.json`, ask the driver for news.

## Pages

Lists come in pages of `PULLS_PAGE_SIZE` (50) unless `?page_size=` asks for another size (at most
200). Use `?page=N`:

```json
{"count": 132, "next": ".../api/v1/pulls/?page=2", "previous": null, "results": [...]}
```

A page past the end is a 404. A filter with a value it does not know is a 400 naming the filter.

## Endpoints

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

`/pulls/`:

- `project`: a project key (`trio`)
- `scope`: `all` (the default) or `yours`, the projects with a test you may start (the home page)
- `repo`: `owner/name`, in any case
- `number`
- `state`: `open` (the default), `closed` or `all`
- `author`: a GitHub login
- `draft`: `true` or `false`

`/runs/`, as on the Runs page:

- `who`: `mine`
- `project`: a project key, or `key/strategy`
- `state`: `any` (the default), `active`, `finished`, `failed` or `cancelled`
- `pull`: a pull request's `id` from `/pulls/`
- `repo`, `number`

`/autofills/`:

- `pull`: a pull request's `id`
- `status`: `queued`, `running`, `succeeded` or `failed`

## What it leaves out

A pull request's sync bookkeeping (ETags, timestamps of reads), a run's driver state and the raw
inputs sent to the strategy (`options` and `field_values` say what was chosen), an autofill's
process, work folder and raw trace (`recent_steps` gives its last steps, as its page does), and any
GitHub or session token.
