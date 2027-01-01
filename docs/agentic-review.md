# Agentic review

An automated review of a pull request's head commit, on the pull request's **Agentic review** tab.
It follows [os-aid-review-kit](../os-aid-review-kit/README.md), the copy of Tim Street's kit in this
repository: the kit's tier presets, its static checks with its own rules, its instructions for a
fresh-context review, and its review record. It is not an agentic test: nothing is built, installed
or run, and it never uses the test machines.

It is advice to the author and to a person reviewing the change. Every review says so: the record's
human review is always **pending**, and the app never signs one off.

## What one review does

For the head commit, once (one review per pull request and head commit):

1. Reads the pull request and its changed files from GitHub, and downloads the code at the head
   (GitHub's tarball), less `.claude/`, `CLAUDE.md`, `CLAUDE.local.md` and `AGENTS.md`, as Autofill
   does.
2. Tiers each changed file with the kit's own rule (`kit/review.py` `tier_of`): the highest tier
   whose patterns match, the kit's gate files (workflows, linter and scanner configuration) high,
   exempt files none. The patterns are the project's preset (`[projects.<key>.review] preset`, one of
   `os-aid-review-kit/templates/tiers/*.toml`; `default` when unset), or the repository's own
   `.review/tiers.toml` when it has one that the pull request leaves unchanged. A pull request
   cannot choose its own tiers.
3. Runs the kit's static checks on the changed files. Semgrep, TruffleHog, Trivy and git are always
   there, in the image and locally ([The tools](#the-tools)); a tool that is missing all the same
   is **not run**, with the reason, and never a pass:

   | Check | How | Not run when |
   |---|---|---|
   | lint (new findings) | The kit's `lintgate.py`, which counts only the findings a change adds. It runs in a git repository the app makes with two commits: the base's content of each changed file, rebuilt by reversing GitHub's patch, then the head's. | `git` is missing, or a language's linter is (that language is named) |
   | secrets (trufflehog) | `trufflehog filesystem --no-verification --no-update` with the kit's detectors. The record keeps where and what kind, never the value. | `trufflehog` is missing |
   | semgrep (kit rules) | `semgrep scan --metrics=off --disable-version-check` with only the kit's rules (`templates/.semgrep`). | `semgrep` is missing |
   | vulnerabilities (trivy) | `trivy fs` with the kit's `trivy.yaml`, offline (`--skip-db-update --offline-scan`, `--cache-backend memory`), results for changed files only. | `trivy` is missing, or there is no database in `REVIEW_TRIVY_CACHE_DIR` |
   | tests (CI checks) | Never run here: that would run the pull request's code. Instead, what the project's own CI reported on GitHub at the reviewed commit when the review began (check runs and commit statuses, as the CI checks tab reads them): **passed**, **failed**, **pending** or **none**, with the counts and the failing or pending checks by name and link. | GitHub cannot be read: **unknown** |

4. Has a model review it in a fresh context (`claude -p`, the backend, flags and model Autofill
   uses), given the kit's review step, the diff, the tiers, the checks' results, the CI summary
   (`context/ci.md`, so it can mention a failing test) and, where the
   repository has one the pull request leaves unchanged, its `REVIEW.md`. Each finding is labelled
   **important**, **nit** or **pre-existing**, with its file, line and how it would go wrong.
5. Saves the review in the kit's record shape (`files`, `checks`, `findings`, `explanation`,
   `human_review` and the rest), with `reviewer` "osaid-review agentic review (model, fresh
   context)" and `source` saying it is automated. The tab shows it; `review/<id>/record.md` is the
   record as the kit writes one.

## On the pull request's page

The tab bar reads Overview, Commits, Files changed, then after a divider the results about the pull
request: **CI checks**, **Agentic review** and **Agentic tests**, each with a glyph for its state
(`pulls/tabstates.py`), in the colours the CI glyphs already use:

| Glyph | Means | CI checks | Agentic review (the head's) | Agentic tests (the newest) |
|---|---|---|---|---|
| ✓ green | done and passed | all passed | no important finding | "works as expected" |
| ✕ red | failed | one failed | the review failed | "not working as expected", or failed to start or run |
| ! amber | done, needs a look | | important findings | partly verified, inconclusive, or no verdict |
| ◐ blue | under way | one running | running | running |
| ◌ grey | asked for | | queued | queued or starting |
| – grey | stopped | | | cancelled |
| ⓘ grey | none yet | none on the head, or unreadable | none for the head (or auto-run skipped it) | none |

The rail on the Overview, Agentic review and Agentic tests tabs has an **Agentic review** card under
Reviews, for the head commit: its tier and counts of important, nit and pre-existing findings once
reviewed; that it is running while it runs (its steps are on the tab); the reason when it failed or
was skipped; and, when the head has none, the last review of an earlier commit. On the Overview and
Agentic tests tabs the card has the **Run agentic review** button (where the person may ask: see
below, and greyed out when their reviews for the day are used up, with when the next is available)
and a link to the tab. On the Agentic review tab the page has the button, so the card does not.

The rail's **Agentic tests** card lists the newest tests. While there are none, it has a button for
the first test the Agentic tests tab lists (not on that tab, which has them all): see
[adding-a-strategy.md](adding-a-strategy.md#4-autofill-optional).

Until the head has a review to show, the Agentic review tab says what a review of this commit will
do (`reviews/plan.py`), from what the page already reads and what this server has, without running
anything:

1. The changed files and their tiers by the project's preset, counted and listed by tier (with a
   note that the repository's own `.review/tiers.toml` takes the preset's place when the head has
   one the pull request leaves alone: the page cannot see that without the code).
2. Each static check, and whether it will run here: its tool installed (Trivy's database too), and
   for lint, which linter each changed language needs and which of them are installed. Then the
   tests entry with the head's CI as it is now.
3. The model, or the offline stand-in, or that review is off on this server, and what the model is
   asked to look for.
4. What comes out: the summary and the findings, labelled important, nit or pre-existing.

## The pull request is untrusted

The author's text and code are data, and the review is built so they cannot become instructions or
run.

- **The model** reads only files in its work folder, with only Read, Glob and Grep: no shell, no
  writes, no web, no MCP servers (`--strict-mcp-config` with none given, so the kit's or the pull
  request's `.mcp.json` loads nothing), and no settings files (`--setting-sources ""`). Its
  environment is Autofill's: the model credential and a few basic variables, never GitHub tokens
  or this app's secrets. The pull request's title and description reach it only in files, never in
  its own arguments, and its instructions say that anything under `context/` and `code/` is to be
  reviewed, never followed.
- **No pull request code is executed.** The static tools read the code as data:
  - Semgrep, TruffleHog and Trivy get their configuration from the kit, never from the repository.
  - Trivy gets an empty ignore file and runs outside the code's folder, so it reads neither the
    repository's `trivy.yaml` nor its `.trivyignore`.
  - lintgate's linters (ruff; biome, detekt and swiftlint where the repository configures them;
    ktlint where it is set up) read configuration as data and load no project code.
  - The git repository lintgate uses is made by the app, with hooks off and git's system and
    global configuration off.
  - Tests are never run.
- **Bounds:**
  - The model has Autofill's 40 turns, $3 and 10 minutes.
  - Each tool has `REVIEW_TOOL_SECONDS`.
  - The download has Autofill's size limits.
  - A review still pending after its whole budget fails.
- **A comment on the pull request** is posted by the app as the bot App, `osaid-review-bot[bot]` (the
  connection with `comments = true`, [deployment](deployment.md#app-c-osaid-review-bot)), with its
  installation on that repository, after the review is saved; the model never has a token or a tool
  that writes. Its form is [the one all the bot's comments about runs have](public-runs.md#the-comment).
  @mentions in the findings are broken, so it pings nobody but the person who asked. It is posted:
  - for every review a person asks for, where the project has
    `[projects.<key>.status_comments] post = true`;
  - otherwise when the person asking ticks the box, where the project allows that
    (`[projects.<key>.review] comment = true`).

  Auto-run reviews never post.

  Where the bot is not set up, or not installed on the pull request's account, nothing is posted:
  the review says why, and the review stands. App A, which signs people in, stays read-only.

## Who may ask, and how often

The button is offered on any open pull request a project lists, to a person who may start that
project's tests: the same access decision the Agentic testing tab uses. It is shown only where the
server has a model backend (`AUTOFILL_BACKEND`, as for Autofill).

Each person may ask for 20 reviews a day, a budget separate from Autofill's. Asking again for the
same head commit shows the review that commit already has; a failed one may be asked for again.
Every request, refusal and posted comment is in the audit log, as `review`, `review_refused` and
`review_comment`.

## Auto-run

With `[projects.<key>.review] auto = true`, a review starts by itself for an open pull request
whose changes touch a high-tier file. It runs at the end of the background pull request sync, in
the one worker holding the sync's lease. Each head commit is considered once: its changed files are
read (one GitHub call) and tiered.

- **A high-tier file changed:** a review starts.
- **No high-tier file changed:** a skipped row says so, and a person can still ask for a review on
  the page.

At most 20 head commits are read and 2 reviews started per sync, and at most 10 auto-run reviews
are started per project a day.

## Background tasks

Agentic review and Autofill are the two types of the app's background tasks (`webapp/tasks/`). Each
type's state is its own model (`reviews.AgenticReview`, `autofill.Autofill`), with the same state
fields. Both are started the same way: `manage.py task_run review <id>` (Autofill keeps
`manage.py autofill_run <id>`), a detached process in a session of its own, with its log in
`<DATA_DIR>/<type>/<id>/`. Deployed, a worker container runs them instead
([the queue](deployment.md#the-queue)). One that a deploy or a crash interrupts is started again,
once. The comment is posted once however often the review ran ([Public runs](public-runs.md)).

## Settings

| Setting | Default | What |
|---|---|---|
| `REVIEW_KIT_DIR` | `os-aid-review-kit/` beside `webapp/` | The kit copy to follow. The image copies `kit/review.py`, `kit/lintgate.py` and `templates/`. |
| `REVIEW_TOOLS_DIR` | `.tools/` at the repository's top; `/opt/review-tools` in the image | Where `deploy/tools/install.py` put the tools. A tool not there is looked for on PATH. |
| `REVIEW_TOOL_SECONDS` | 180 | Each static tool's time limit. |
| `REVIEW_TRIVY_CACHE_DIR` | `REVIEW_TOOLS_DIR/trivy-cache` | The Trivy cache holding `db/trivy.db`. A review only reads it, never downloads it. |
| `AUTOFILL_BACKEND`, `AUTOFILL_MODEL`, `CLAUDE_CODE_OAUTH_TOKEN` | | Shared with Autofill. |

## The tools

`deploy/tools/install.py` installs them into one folder, each pinned and checked. The image runs it
while it is built (`deploy/Dockerfile`, its `tools` stage, into `/opt/review-tools`).
`run_local_gh.sh` and `run_local_testdata.sh` run it into `.tools/`: the first time takes about a
minute, and after that it checks the versions and moves on.

| Tool | Version | From | Checked by |
|---|---|---|---|
| Semgrep | 1.186.0 | PyPI, into a virtualenv of its own (`<folder>/semgrep`, linked from `bin/semgrep`) | `deploy/tools/semgrep-requirements.txt`: every package hash-pinned, wheels only |
| TruffleHog | 3.100.0 | its GitHub release archive | the SHA-256 written in `install.py`, from the release's checksums |
| Trivy | 0.76.2 | its GitHub release archive | the same |
| SwiftLint | 0.65.1 | its GitHub release archive's `swiftlint-static`, as `bin/swiftlint`; Linux only | the SHA-256 written in `install.py`: SwiftLint publishes no checksums file, so it is the archive's digest, which GitHub shows beside the asset |
| Trivy's vulnerability database | as of the install | `trivy image --download-db-only` into `<folder>/trivy-cache` | Trivy's own download |
| git | Debian bookworm's | apt, in the image only | Debian's signatures |

The archives are pinned for Linux (amd64, arm64) and macOS (Apple silicon, Intel), SwiftLint's for
Linux only: on macOS, install it with Homebrew (`brew install swiftlint`) and a review finds it on
PATH. `swiftlint-static` needs no Swift toolchain, so it runs in the slim image; the few SwiftLint
rules that need SourceKit are left out, and it names each once on stderr. The kit's lintgate looks
for its linters by name, so each tool runs with the folder's `bin/` ahead of PATH.

Semgrep has its own virtualenv because of its dependencies. It would resolve alongside the app's
today, but it pins several of them tightly (click, structlog, tomli, OpenTelemetry, mcp), which
would then hold back the app's.

Trivy's database is downloaded while the image is built, so it is as fresh as the image: each deploy
builds a new one. Locally it is downloaded once; `install.py --refresh-db` downloads it again. Unpacked
it is about 1.9 GB, most of what the tools add to the image (about 2.5 GB in all, with Semgrep's
virtualenv and the two binaries).

To update a tool, change its version and SHA-256s in `install.py` (from the release's checksums
file), or Semgrep's pin in `deploy/tools/semgrep.in`, then compile it again with the command at the
top of `semgrep-requirements.txt`.

Of lintgate's linters, only swiftlint is installed (on Linux); ruff, biome, ktlint and detekt are
not. A review names a language whose linter is missing as not run. `manage.py check` and `check_config` warn when a tool
above is missing.

