# Deployment

osaid-review runs on Scaleway, in the project `osaid-review` of the Nightscout Foundation's
organisation, in `fr-par`. Terraform (`infra/terraform/`) describes everything, and GitHub Actions
applies it and deploys the code, the same way as trio-support-backend and trio-telemetry. There is
one environment: prod, deployed from `main`.

## What runs where

| Piece | Scaleway resource | Terraform |
|---|---|---|
| The app: gunicorn, 2 workers × 4 threads | Serverless Container `osaid-review-prod`, 2048 MB / 1120 mvCPU, 1–2 instances | `modules/container` |
| Autofills and agentic reviews, with the `claude` command | Private Serverless Container `osaid-review-prod-worker`, the same image, 2048 MB / 1120 mvCPU and 4 GB of disk each, 0–10 instances; started by the queue `osaid-review-prod-worker-tasks`. See [The queue](#the-queue) | `modules/task_worker` |
| Its images | Container Registry namespace `osaid-review-prod` | `modules/container` |
| The database, and the cache of GitHub's replies (table `osaid_review_cache`) | Serverless SQL Database (PostgreSQL), scales to zero | `modules/sql_database` |
| Run reports, `reports/<run id>/report.html` | Private bucket `osaid-review-reports-prod`, served only through the app's gated view | `modules/bucket` |
| Migrations and housekeeping before each deploy, and management commands by hand | Serverless Job `osaid-review-prod-manage`, no schedule | `modules/job` |
| `manage.py housekeeping` every 6 hours (where the Apps are installed, each project's `.gitmodules`) | Serverless Job `osaid-review-prod-housekeeping`, at 00:17, 06:17, 12:17 and 18:17 UTC | `modules/job` |
| Every secret the container gets, also read by the job | Secret Manager, `/osaid-review-prod/` | `modules/secrets` |
| The app's Prometheus metrics, pushed by each gunicorn worker | Cockpit data source `osaid-review-prod-app`, 31 days, and a push-only token | `modules/service` |
| Identities | IAM applications `osaid-review-prod-runtime` (bucket objects, database), `osaid-review-prod-ci` (registry, container, job) and `osaid-review-terraform` | `modules/iam_app`, `bootstrap/` |
| Terraform state | Bucket `osaid-review-tfstate`, versioned | `bootstrap/` |
| The domain `osaidprojects.org`, and `review.osaidprojects.org` pointing at the container | Domains and DNS: the registration, its DNS zone and a CNAME | `environments/prod/domain.tf` |

The app serves on the container's own address, `https://<…>.functions.fnc.fr-par.scw.cloud` (the
`container_url` output), and, once [the domain](#the-domain) is bought and bound, on
`https://review.osaidprojects.org` as well.

The image (`deploy/Dockerfile`) holds the app, its collected static files (served by whitenoise)
and a pinned release of the `claude` command, checked against the SHA-256 Anthropic publishes. It
also holds the static tools agentic review runs, in `/opt/review-tools`
([docs/agentic-review.md](agentic-review.md#the-tools)):
- Semgrep, in a virtualenv of its own;
- pinned and checked releases of TruffleHog and Trivy;
- Trivy's vulnerability database, downloaded while the image is built, so it is as fresh as the
  last deploy;
- git.

These add about 2.5 GB to the image, most of it the database. Its
entrypoint (`deploy/entrypoint.sh`) runs gunicorn, or with `migrate` the migrations and
`createcachetable`. Gunicorn writes no access log: a `/media/` address carries GitHub's signed
URL in its query string.

## The workflows

- `ci.yml`: the tests on SQLite and on PostgreSQL 16, ruff, `check_config`. Every push and pull
  request, and before each deploy.
- `terraform.yml`: a pull request into `main` that touches `infra/terraform/` gets a plan as a
  comment; the merge applies it. A push that also deploys code applies only after that deploy
  succeeded, so code goes out before the settings that configure it. It can be run by hand on
  `main` (with `replace` to rotate a key).
- `deploy.yml`: a push to `main` outside `docs/`, `infra/`, Markdown and the kit runs the tests,
  builds and pushes the image, points the manage job at it and runs it (migrations), runs
  housekeeping with it, switches the container, waits for it, and checks `/healthz`. If the switch
  or the check fails, the container and the job go back to the previous image. Once the new image
  serves, the workers and the scheduled housekeeping job move to it too. It can be run by hand, for any commit
  on `main`.

Both deploying workflows use the GitHub environment `prod`, which accepts only `main`.

## Secrets and variables

Repository level, read by `terraform.yml` (pull request plans need them, so they are not in the
environment):

| Name | Kind | What |
|---|---|---|
| `TF_SCW_ACCESS_KEY`, `TF_SCW_SECRET_KEY` | secret | The Terraform identity's key. Set by `bootstrap_state.sh`. |
| `SCW_DEFAULT_ORGANIZATION_ID`, `SCW_DEFAULT_PROJECT_ID` | variable | Set by `bootstrap_state.sh`. |
| `TF_CONN_NIGHTSCOUT_APP_ID` | variable | App A's ID. |
| `TF_CONN_NIGHTSCOUT_PRIVATE_KEY` | secret | App A's private key, the whole PEM. |
| `TF_CONN_NIGHTSCOUT_INSTALLATION_ID` | variable | Optional: App A's home installation. |
| `TF_GITHUB_APP_CLIENT_ID` | variable | App A's client ID (sign-in). |
| `TF_GITHUB_APP_CLIENT_SECRET` | secret | App A's client secret. |
| `TF_GITHUB_APP_SLUG` | variable | Optional: App A's slug, if GitHub did not make it `osaid-review`. |
| `TF_CONN_TRIO_HARNESS_APP_ID` | variable | App B's ID. |
| `TF_CONN_TRIO_HARNESS_PRIVATE_KEY` | secret | App B's private key, the whole PEM. |
| `TF_CONN_TRIO_HARNESS_INSTALLATION_ID` | variable | App B's installation on the harness repository. |
| `TF_CONN_NOCTURNE_HARNESS_INSTALLATION_ID` | variable | App B's installation on `nightscout/nocturne-test-harness`. Its App ID and key are App B's. |
| `TF_CONN_OSAID_REVIEW_BOT_APP_ID` | variable | Optional: App C's ID. Without it and its key, nothing is posted on pull requests. |
| `TF_CONN_OSAID_REVIEW_BOT_PRIVATE_KEY` | secret | Optional: App C's private key, the whole PEM. |
| `TF_CLAUDE_CODE_OAUTH_TOKEN` | secret | Optional: from `claude setup-token`. Without it there is no Autofill button. |
| `TF_GITHUB_READ_TOKEN` | secret | Optional: `GITHUB_READ_TOKEN`, public read only (README, "To verify once the GitHub Apps exist"). |
| `TF_GITHUB_WEBHOOK_SECRET` | secret | Optional: what App A's webhook signs with. Without it the app takes no webhook. See [GitHub's webhook](#githubs-webhook). |
| `TF_DOMAIN_OWNER_CONTACT` | secret | Optional: the registrant of `osaidprojects.org`, as JSON. Setting it buys the domain at the next apply. See [The domain](#the-domain). |
| `TF_BIND_CUSTOM_DOMAIN` | variable | Optional: `true` serves the app on `review.osaidprojects.org`, once its name resolves. |
| `TF_BUCKET_ADMIN_PRINCIPALS` | variable | Optional, HCL list: turns on the reports bucket's policy. Must include `application_id:<the Terraform application>`. |

Environment `prod`, read by `deploy.yml`, all set by `sync_github_secrets.sh` from Terraform's
outputs: the secrets `SCW_ACCESS_KEY` and `SCW_SECRET_KEY` (the deploy identity), and the
variables `SCW_DEFAULT_REGION`, `SCW_CONTAINER_ID`, `SCW_CONTAINER_URL`, `SCW_REGISTRY_ENDPOINT`,
`SCW_JOB_DEFINITION_ID` and `SCW_HOUSEKEEPING_JOB_DEFINITION_ID`.

Terraform generates the rest: Django's `SECRET_KEY`, the Fernet `SESSION_TOKEN_KEY` (replacing it
makes the GitHub tokens kept for people unreadable, so they have to sign in again for some checks),
the database's credentials and the bucket's keys. They are in the state, which is why its bucket is
private.

## The first deploy

The app refuses to start until both GitHub Apps are configured (`accounts/startup.py`), and so
does every management command but `collectstatic` and `check_config`, `migrate` included. So the
infrastructure comes first, the Apps second, and the first green deploy third.

1. **Bootstrap** (once, by hand, with an organisation admin's own Scaleway key, never the CI one):

   ```sh
   export SCW_ACCESS_KEY=… SCW_SECRET_KEY=… TF_VAR_project_id=92a8ba00-9e4d-4262-9e69-425548f23cda
   infra/scripts/bootstrap_state.sh first-run
   ```

   It creates the state bucket and the Terraform identity, moves its own state into the bucket,
   and sets the repository's `TF_SCW_*` secrets and `SCW_DEFAULT_*` variables. Any project can be
   the key's preferred one: the scripts reach the state bucket as `ACCESS_KEY@PROJECT_ID`.

2. **Infrastructure**: merge the pull request that adds `infra/`. `terraform.yml` applies prod:
   the container starts with a placeholder image (nginx). That push's deploy fails at "check prod
   is provisioned", as it should.

3. **The deploy's inputs**: with the same admin key still exported,

   ```sh
   infra/scripts/sync_github_secrets.sh
   ```

   It creates the `prod` environment (main only) and fills it. It prints the app's address.

4. **The GitHub Apps**: create and install them as [below](#the-github-apps), with the address
   from step 3, and set their secrets and variables, `TF_CLAUDE_CODE_OAUTH_TOKEN` included for
   Autofill ([Setting the secrets and variables](#setting-the-secrets-and-variables)).

5. **Configure and deploy**: run `terraform` by hand on `main` (Actions ▸ terraform ▸ Run
   workflow), which gives the container and the job the App credentials, then run `deploy` by
   hand on `main`. When it is green, open the address and sign in.

After that, merging to `main` is the whole process.

## The GitHub Apps

There are three, because they need different powers. App A only reads, for everyone who signs in.
App B can start workflows, on one repository. ([Adding a strategy](adding-a-strategy.md) says why
a strategy that runs code gets its own App.) App C, the bot, can only comment on pull requests
and change who they are assigned to, and only when a person asks it to.

All three are created under the `nightscout` organisation, by one of its owners or a GitHub App manager:
**github.com/organizations/nightscout/settings/apps ▸ New GitHub App**. All are set to
"Any account", because App B goes on a personal account's repository
(`jwoglom/trio-test-harness`) and App A may go on repositories outside `nightscout`. Anyone could
then install them, but an installation only lets the App into that account's repositories, and
the app reads and starts runs only where `webapp/config/projects.toml` says.

Below, *the address* is the `public_url` output, today
`https://osaidreviewproda9bbed8b-osaid-review-prod.functions.fnc.fr-par.scw.cloud`.
`sync_github_secrets.sh` prints it, and it is the `prod` environment's `SCW_CONTAINER_URL`.

### App A: `osaid-review`

Connection `nightscout`. It signs people in, checks who may start tests, and reads everything the
pull request pages show. It only reads.

**1. Create it**, with these fields of the New GitHub App form:

| Field | Value |
|---|---|
| GitHub App name | `osaid-review`. The name becomes the slug in `github.com/apps/osaid-review`, which the app links to for installing it. If GitHub makes a different slug, set the repository variable `TF_GITHUB_APP_SLUG` to it. |
| Homepage URL | The address. |
| Callback URL | The address followed by `/accounts/github/login/callback/`, trailing slash included. Then Add Callback URL, and the same for the domain: `https://review.osaidprojects.org/accounts/github/login/callback/`. People can sign in at either address; GitHub refuses any other. |
| Expire user authorization tokens | On. The token GitHub gives lasts 8 hours; the app renews it while the person's session lasts ([Signed in for 7 days](#signed-in-for-7-days)). |
| Request user authorization (OAuth) during installation | Off. |
| Enable Device Flow | Off. |
| Setup URL, Redirect on update | Empty, off. |
| Webhook ▸ Active | Off for now. Turn it on once the app is deployed: [GitHub's webhook](#githubs-webhook). |
| Where can this GitHub App be installed? | Any account. |

Permissions, everything else at "No access":

| Repository permission | Access | What the app reads with it |
|---|---|---|
| Actions | Read-only | Job logs, on the pull request's Checks tab |
| Checks | Read-only | Check runs and their annotations |
| Commit statuses | Read-only | Commit statuses |
| Contents | Read-only | Files, `.gitmodules`, commits, comparisons, and the tarball Autofill reads |
| Metadata | Read-only (always on) | Repositories, and a person's permission on one |
| Pull requests | Read-only | Pull requests, their commits and their files |

| Organization permission | Access | What for |
|---|---|---|
| Members | Read-only | Team rules, such as Trio's `nightscout/trio-codeowners` |

No account permissions. In particular the app never asks for email addresses
(`SOCIALACCOUNT_QUERY_EMAIL` is off). A person's token after sign-in can do no more than these
permissions allow, and no more than the person can.

#### Signed in for 7 days

A sign-in lasts 7 days, however much the site is used (`SESSION_COOKIE_AGE`, in seconds, sets
another length). The person's GitHub token lasts 8 hours, so the refresh token that comes with it is
kept too (`accounts_githubrenewal`), encrypted with `SESSION_TOKEN_KEY`. It is deleted at sign-out,
or by the first housekeeping run after the 7 days, and is never used past them. With both tokens
someone can do no more than read, as App A's permissions allow, and only with the App's client
secret can they renew.

- **When it is renewed.** The first page opened after the token expired has it renewed and the
  person's access checked again, in the background. Starting or stopping a test renews it on the
  spot if only the person's own token can say whether they may: where App A is not installed on the
  repository the project's access rule names, as for Loop's `LoopKit/LoopWorkspace`.
- **When GitHub refuses**, because the person revoked the App in their GitHub settings, for one,
  they stay signed in. Their saved access stands where only their own token can say, but starting a
  test there, stopping one or posting its comment asks them to sign in with GitHub again.
- **When GitHub cannot be reached**, nothing is lost, and it is tried again 5 minutes later at the
  earliest.

Access taken away on GitHub is seen within 6 hours where App A can say (housekeeping), and
otherwise at the next check with the person's own token.

**2. Collect its credentials**, from the App's General page:

| On the page | Becomes |
|---|---|
| App ID | Variable `TF_CONN_NIGHTSCOUT_APP_ID` |
| Client ID (starts with `Iv`) | Variable `TF_GITHUB_APP_CLIENT_ID` |
| Client secrets ▸ Generate a new client secret (shown once) | Secret `TF_GITHUB_APP_CLIENT_SECRET` |
| Private keys ▸ Generate a private key (downloads a `.pem`) | Secret `TF_CONN_NIGHTSCOUT_PRIVATE_KEY`: the whole file, `BEGIN` and `END` lines included |

**3. Install it** (Install App, in the App's settings) on `nightscout`. "Only select
repositories" with `Trio` and `nocturne`, the projects' roots, is enough; more can be added later.
Being installed on the organisation is what lets it read team memberships, whichever repositories
are selected.

The installation's ID is the number at the end of its settings page's address,
`github.com/organizations/nightscout/settings/installations/<ID>`. It becomes the variable
`TF_CONN_NIGHTSCOUT_INSTALLATION_ID`. That installation is App A's "home". The app uses it for
public repositories where App A is not installed: submodules owned by other accounts, and
`LoopKit/LoopWorkspace`.

Installing it elsewhere is optional. The owner of another account, for example of `jwoglom` for
`TandemKit`, can install it on their repositories. The app finds every installation itself, so
this needs no setting. It is needed only if the home installation turns out not to read public
repositories outside itself; the alternative is `TF_GITHUB_READ_TOKEN`. See the README, "To
verify once the GitHub Apps exist".

### GitHub's webhook

Optional, on App A only. With it, a new pull request, a push or a finished check shows on the lists
within seconds of GitHub saying so, instead of at the next [sync](#keeping-the-lists-fresh) (up to
5 minutes for a pull request, about 10 for a check). It needs the release that has
`/webhooks/github`, and someone who manages the App in `nightscout`.

**1. Make a secret and give it to the app.** It is the same one in step 2, so keep it until then:

```sh
openssl rand -hex 32                           # copy what it prints
gh secret set TF_GITHUB_WEBHOOK_SECRET         # paste it at the prompt
gh workflow run terraform.yml --ref main       # wait until it is green
```

**2. Turn the webhook on**, at **github.com/organizations/nightscout/settings/apps ▸
`osaid-review`**. On the General page, under Webhook:

| Field | Value |
|---|---|
| Active | On. |
| Webhook URL | `https://review.osaidprojects.org/webhooks/github`, with no slash at the end. |
| Secret | The one from step 1. |

Save changes.

**3. Pick the events**, under Permissions & events ▸ Subscribe to events, and save. The App's read
permissions already cover all four, so no installation has to accept anything:

| Event | Permission | What it refreshes |
|---|---|---|
| Pull request | Pull requests | The repository's list, assignees included |
| Pull request review | Pull requests | The list and its review states |
| Check run | Checks | The checks beside its pull requests |
| Status | Commit statuses | The same, for services that report a commit status |

**4. Check it**: the App's Advanced page lists Recent Deliveries. `202` is an event that was saved,
and `200` one that changes no list here. `403` means the two secrets differ, and `404` that the app
has none (step 1 was not applied). A delivery can be sent again from there.

GitHub sends events only for repositories App A is installed on. The others, and any delivery that
was missed, are caught by the sync, which runs as before.

To turn it off, clear Active. To change the secret, set the new one in step 1, apply, then put it in
the App; what GitHub sends in between is refused, and the sync catches it.

### App B: `osaid-review-harness`

Connections `trio-harness` and `nocturne-harness`. It starts the harnesses' workflows (Trio's and
Loop's in `jwoglom/trio-test-harness`, Rockit's in `jwoglom/rockit-test-harness`, Nocturne's in
`nightscout/nocturne-test-harness`) and reads their results, and nothing else. A connection is one
installation, and those repositories are in two accounts, so the one App is two connections.

**1. Create it** the same way, with these differences:

| Field | Value |
|---|---|
| GitHub App name | `osaid-review-harness`. Its slug is not used. |
| Homepage URL | The address. |
| Callback URL | Empty: nobody signs in with App B. |
| Request user authorization (OAuth) during installation, Enable Device Flow | Off. |
| Webhook ▸ Active | Off. |
| Where can this GitHub App be installed? | Any account. |

Permissions, everything else at "No access":

| Repository permission | Access | What the app does with it |
|---|---|---|
| Actions | Read and write | Starts a workflow (`workflow_dispatch`), finds and cancels its run, downloads its artifacts |
| Metadata | Read-only (always on) | |

No organization or account permissions.

**2. Collect its credentials**: App ID becomes the variable `TF_CONN_TRIO_HARNESS_APP_ID`.
Private keys ▸ Generate a private key becomes the secret `TF_CONN_TRIO_HARNESS_PRIVATE_KEY`.
App B has no client secret.

**3. Install it** only on `jwoglom/trio-test-harness` and `jwoglom/rockit-test-harness`. The
owner of that account opens `github.com/apps/osaid-review-harness`, then Install ▸ their account ▸
Only select repositories ▸ `trio-test-harness` and `rockit-test-harness` (one installation; adding
a repository later is Configure on that installation). The installation's ID is the number at the end of
`github.com/settings/installations/<ID>` (a personal account's installations). It becomes the
variable `TF_CONN_TRIO_HARNESS_INSTALLATION_ID`. It is required: the `trio-harness` connection uses
this installation and no other.

**4. Install it again** in `nightscout`, only on `nocturne-test-harness`: an owner of the
organisation opens `github.com/apps/osaid-review-harness`, then Install ▸ `nightscout` ▸ Only
select repositories ▸ `nocturne-test-harness`. The ID at the end of
`github.com/organizations/nightscout/settings/installations/<ID>` becomes the variable
`TF_CONN_NOCTURNE_HARNESS_INSTALLATION_ID`. Terraform gives the `nocturne-harness` connection App
B's ID and key with it.

The app does not start while a connection in `webapp/config/projects.toml` lacks its credentials,
and a deploy migrates with the new image before Terraform applies (the apply waits for it). So a
new connection lands in this order:

1. The Terraform that passes the connection's variables, on its own: a push that changes only
   `infra/`, docs and the like deploys nothing, so Terraform applies straight away.
2. The installation, and its variable set (`gh variable set` below).
3. Terraform applied again with it: Actions ▸ terraform ▸ Run workflow on `main`.
4. Then the change to `projects.toml` that names the connection. Merged before step 3, its deploy
   fails at the migration and prod keeps the old image; the fix is step 3, then re-running that
   deploy.

That repository runs Claude on a pull request's code, and needs one of its own secrets for it,
set in its settings, never here: `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`) or
`ANTHROPIC_API_KEY`. Only the step that runs the agent reads it; the step that builds the pull
request has no secrets (that repository's README).

### App C: `osaid-review-bot`

Connection `osaid-review-bot`, the one with `comments = true` in `webapp/config/projects.toml`.
It posts an agentic review ([agentic review](agentic-review.md)) or a finished test run's comment
([result contract](result-contract.md#posting-the-comment)) on the pull request, as
`osaid-review-bot[bot]`, when a person who may start that project's tests asks and the project
allows it. It also changes who a pull request is assigned to, when a person with triage access or
more to its repository on GitHub asks ([below](#assignees)). It reads nothing and starts nothing,
and no strategy may use its connection. It is optional: without its credentials the app starts,
each place a comment is asked for says no bot is set up, and assignees are changed on GitHub.

**1. Create it** the same way as App B, with these differences:

| Field | Value |
|---|---|
| GitHub App name | `osaid-review-bot`. Comments show as `osaid-review-bot[bot]`. |
| Homepage URL | The address. |
| Callback URL | Empty: nobody signs in with App C. |
| Request user authorization (OAuth) during installation, Enable Device Flow | Off. |
| Webhook ▸ Active | Off. |
| Where can this GitHub App be installed? | Any account. |

Permissions, everything else at "No access":

| Repository permission | Access | What the app does with it |
|---|---|---|
| Pull requests | Read and write | Posts a comment on a pull request (`POST /repos/{repo}/issues/{n}/comments`) and edits its own status lines ([public-runs.md](public-runs.md)), and adds and removes its assignees (`POST` and `DELETE /repos/{repo}/issues/{n}/assignees`) |
| Metadata | Read-only (always on) | |

No organization or account permissions.

**2. Collect its credentials**: App ID becomes the variable `TF_CONN_OSAID_REVIEW_BOT_APP_ID`.
Private keys ▸ Generate a private key becomes the secret `TF_CONN_OSAID_REVIEW_BOT_PRIVATE_KEY`.
App C has no client secret and no fixed installation.

**3. Install it** on each account whose pull requests it may comment on: Install ▸ the account ▸
All repositories, or Only select repositories with the ones the projects list. Today that is
`nightscout` (Trio, Nocturne), `jwoglom` (TandemKit) and `LoopKit` (Loop), each by an owner of
that account. Like App A, the installation that covers a repository is the one housekeeping last
found, so a new installation is used after the next housekeeping run. Where it is not installed,
the comment is refused and the review or run says so.

#### Assignees

The Assignees card on a pull request's page has **Change** where App C is installed on the
repository, and a link to GitHub where it is not. No permission is needed beyond the one it
comments with. Installed on a new repository or account, it offers the change there after the next
housekeeping run.

The bot could assign people wherever it is installed, so the app asks GitHub about the person each
time: they need triage access or more to that repository. Being let in by an administrator, or
allowed to start a project's tests, does not count. Where App A is not installed on the repository
either, that is asked with the person's own sign-in. GitHub shows the bot as the one who assigned
someone; the audit log says who asked, as `assign` and `assign_refused`.

Unlike App A and App B, the app starts without App C, so its Terraform, its variables and the
change to `projects.toml` can land in any order. Only half of its credentials stops start-up.

### Setting the secrets and variables

At the repository level (`gh`'s default, not `--env prod`), from a checkout:

```sh
gh variable set TF_CONN_NIGHTSCOUT_APP_ID --body <App A's App ID>
gh variable set TF_CONN_NIGHTSCOUT_INSTALLATION_ID --body <its installation on nightscout>
gh variable set TF_GITHUB_APP_CLIENT_ID --body <App A's Client ID>
gh secret set TF_GITHUB_APP_CLIENT_SECRET      # paste it at the prompt, so it is not in the shell's history
gh secret set TF_CONN_NIGHTSCOUT_PRIVATE_KEY < ~/Downloads/osaid-review.<date>.private-key.pem

gh variable set TF_CONN_TRIO_HARNESS_APP_ID --body <App B's App ID>
gh variable set TF_CONN_TRIO_HARNESS_INSTALLATION_ID --body <its installation on the harness>
gh secret set TF_CONN_TRIO_HARNESS_PRIVATE_KEY < ~/Downloads/osaid-review-harness.<date>.private-key.pem
gh variable set TF_CONN_NOCTURNE_HARNESS_INSTALLATION_ID --body <its installation on nocturne-test-harness>

gh variable set TF_CONN_OSAID_REVIEW_BOT_APP_ID --body <App C's App ID>
gh secret set TF_CONN_OSAID_REVIEW_BOT_PRIVATE_KEY < ~/Downloads/osaid-review-bot.<date>.private-key.pem

claude setup-token                             # for Autofill: prints a long-lived token
gh secret set TF_CLAUDE_CODE_OAUTH_TOKEN       # paste it at the prompt
```

Then delete the `.pem` files. GitHub never shows a private key again, so a lost one is
replaced, not recovered: generate a new key, set the secret, apply, and delete the old key in
the App's settings.

Then apply and deploy (step 5 of [the first deploy](#the-first-deploy)), from the Actions tab or:

```sh
gh workflow run terraform.yml --ref main       # wait until it is green
gh workflow run deploy.yml --ref main
```

### Checking

- If the deploy's migrations or `/healthz` fail, the manage job's or the container's log starts
  with `osaid-review cannot start:` and names each missing or malformed variable, never its value
  (see [Logs](#operations)).
- Open the address and sign in with GitHub. The first time, GitHub asks to authorize
  `osaid-review`. Someone whom no project's access rule lets in sees "Access denied", as they
  should.
- Start a Trio test. A run appears in `jwoglom/trio-test-harness`'s Actions, started by
  `osaid-review-harness[bot]`.
- Then go through the README's "To verify once the GitHub Apps exist".

## Operations

**Logs**: Scaleway console ▸ Cockpit ▸ Grafana, the "Serverless Containers" and "Serverless Jobs"
log dashboards (the container's and the manage job's stdout). Each request ends with one
canonical log line, `key=value` throughout, that holds everything needed to explain it (one line,
folded here):

```
canonical-log-line work=request request_id=9f2c41d07a3be815 method=GET view=pull
  route=^pr/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/(?P<number>[0-9]+)/$ path=/pr/<owner>/<repo>/7/
  status=200 worker_active=2 worker_served=84 duration_ms=4210 cpu_ms=380
  db_queries=41 db_ms=310 db_connections=1 db_connect_ms=4 db_slowest_ms=95
  db_slowest="SELECT pulls_keptread" github_calls=3 github_ms=3105 github_wait_ms=620
  github_slowest_ms=2410 github_slowest="POST /graphql 200" step_pull_heading_ms=3300
  step_read_timeline_ms=2425 step_template_ms=290 worker=<host>-17
```

| Key | What |
|---|---|
| `request_id` | Made by the app. Every other line logged for the request ends with it, so `request_id=9f2c…` finds them all. |
| `duration_ms`, `cpu_ms` | The whole time, and the request thread's own processor time: a slow request with little of it was waiting. |
| `db_*` | The queries and the connections taken from the pool, with their time (a connection that had to be opened costs most of a second on Serverless SQL), and the slowest query's verb and table. |
| `github_calls`, `github_ms`, `github_slowest*` | The calls to GitHub. Pool threads add up, so their time can exceed the request's. |
| `github_wait_ms` | How long those calls waited for their turn before they were sent (at most 5 are in flight in a worker), which is not in `github_ms`. |
| `step_<name>_ms`, `step_<name>_n` | The time in each step of the app, longest first, and how often it ran when more than once. A step's time includes the steps, queries and calls inside it. |
| `worker_active`, `worker_served` | How many requests the worker was answering when this one began, and which of its requests this was (1: the first since it started). |
| `worker` | The `instance` label of the worker's metrics. |

The path never has its query string, and the line has nothing from the headers, cookies or body.
The background work writes the same line with another `work`: `pulls_sync` (with `outcome` and
`repositories`), `page_check` (the check of GitHub after a pull request's page is sent), `access_recheck` (the
check of a returning person's access after their sign-in, with `outcome`),
`runs_sync` (only when it asked about a run) and `housekeeping` (a line per `part`).
Reading what GitHub's webhook said changed is `pull_events`, with `events` and `repositories`.

Every request to GitHub is a line of its own, at INFO (WARNING when there was no answer), with the
step that made it:

```
github-request method=GET path=/repos/<owner>/<repo>/pulls status=304 duration_ms=212 wait_ms=0 step=github_open_pulls request_id=9f2c41d07a3be815
```

A person's login in a path is shown as `:login`, and a download's or an image's address as its
host alone. In Grafana, the slowest pages of a time range, then everything one of them did:

```
{...} |= "canonical-log-line work=request" | logfmt | duration_ms > 2000
{...} |= "request_id=9f2c41d07a3be815"
```

To time another step, mark its function `@timing.timed("<name>")`
(`webapp/osaid_review/timing.py`); anything new that sends a request to GitHub goes through a
function marked `@timing.github_call()`.

**A management command** (for example `collect_results <run id>`), with the app's environment:

```sh
scw jobs definition start <job uuid> region=fr-par \
  startup-command.0=python startup-command.1=manage.py \
  startup-command.2=collect_results startup-command.3=<run id>
```

The job's UUID is the part of `SCW_JOB_DEFINITION_ID` after the `/`.

**The first administrator** of the admin at `/admin/` ([admin.md](admin.md)) is made the same
way, with `make_admin` and their GitHub login as the command; they make the others in the admin
itself. The deploy's `migrate` makes each project's group of testers.

**Roll back**: run `deploy` by hand with the `sha` of the commit to go back to. Migrations are not
undone, so keep them backward compatible (add a column in one release, remove the old one in the
next).

**Rotate a key**: run `terraform` by hand with `replace`, for example
`module.service.module.ci_iam.scaleway_iam_api_key.this`, then rerun `sync_github_secrets.sh`.
Replacing `module.service.module.runtime_iam.scaleway_iam_api_key.this` also changes the
database password and the bucket's keys; the container gets them in the same apply. The
Terraform identity's own key is rotated by `bootstrap_state.sh apply`.
An App's private key or client secret: generate a new one in the App's settings, `gh secret set`
it, run `terraform` by hand, and once the container is back, delete the old one in the App's
settings.

**Update the `claude` command**: change `CLAUDE_CODE_VERSION` and `CLAUDE_CODE_SHA256` in
`deploy/Dockerfile` (the `linux-x64` checksum from
`https://downloads.claude.ai/claude-code-releases/<version>/manifest.json`).

**Cost**: the container is up around the clock (`min_scale = 1`), so it is most of the bill. A
second instance starts only under load (`max_scale = 2`). The database scales to zero when idle,
and its first query afterwards waits a few seconds. A worker costs only while it runs, and for the
15 minutes before it stops. Sizes are variables of `modules/service`.

## The queue

Autofills and agentic reviews take minutes, so they run in worker containers of their own, which
exist only while there is work (`webapp/tasks/`, `modules/task_worker`).

1. **Asking** saves a row (`autofill_autofill` or `reviews_agenticreview`) and sends an empty message
   to the Scaleway Queue `osaid-review-prod-worker-tasks`. The rows are the queue: the message only
   says that there is something to do.
2. **Starting**: the queue's trigger posts each message to `/_worker/run` of the private container
   `osaid-review-prod-worker`. Scaleway starts one container for each message being worked on, up to
   10 (`worker_max_scale`): a trigger hands out no more at a time. Past that, the rest wait.
3. **Running**: a worker takes the row that has waited longest, runs it, and takes the next, until
   nothing waits. With nothing to do for 15 minutes, Scaleway stops it.

- **One that a deploy or a crash interrupts starts again**, about two minutes later, once. A session
  holds its row by a lease of 90 seconds, which it renews every 30, and the active run sync
  ([below](#keeping-the-lists-fresh)) queues again one whose lease ran out. A session that lost its
  lease can save nothing more, so a review posts its comment once. One that failed by itself, or ran
  past its time, is not tried again.
- **A lost message** costs a minute: the same sync sends another for a row that still waits. One
  that waited an hour fails.
- **Time**: a request to a worker may take an hour (`worker_timeout`, Scaleway's most). A worker
  starts no session that might not end in that time, and sends itself a new message instead.
- **Credentials**: `osaid-review-prod-worker-publish` sends (`TASKS_WAKE_*`), `-receive` is the
  trigger's, and `-terraform` made the queue. The Claude token is on the workers only.
- **The deploy** moves the workers to each new image once the web container serves it.
- **Locally**, and wherever `TASKS_WAKE_QUEUE_URL` is empty, each session is a process of the server
  that was asked, started at once.

To see one work: the web container logs no `the worker's wake-up was not sent`, and the worker logs
`woken: 1 sessions run` at the end.

## Keeping the lists fresh

Pages read the projects' pull requests from the database; they do not wait for GitHub.

- **The background sync** (`webapp/pulls/background.py`): a thread in each gunicorn worker syncs
  every repository of every project when the worker starts, every 5 minutes
  (`PULLS_SYNC_SECONDS`), and as soon as someone signs in (for someone who has signed in before,
  once the check of their access below is done). Each list is read with its ETag, so
  an unchanged one is a free 304; a pull request's facts (checks, reviews, sizes) are read again
  when the list changed or they are 10 minutes old. Every worker of every instance has a thread,
  and one sync at a time is enough: a run takes a lease (`housekeeping_fact`,
  `pulls_sync:running_until`, at most 6 minutes) and the others skip; a scheduled run is skipped
  too when another one finished less than an interval ago. The scheduled runs stay with the
  worker that finished the last sync (`pulls_sync:done_at` names it): GitHub answers 304 only
  to the token an ETag was given to, and each worker has its own installation tokens, so a list
  another worker read last comes back whole. The others stand by, and one takes over once the
  last sync is a minute more than an interval old; a worker that syncs at its start or after a
  sign-in has the scheduled runs from then on. A list that does come back whole (after such a
  change of worker, or the hourly new token) writes only the pull requests that changed. The
  reads hold no database connection: where the Apps are installed is read once before them. The
  Refresh button still reads the
  repositories shown, at once. `PULLS_BACKGROUND_SYNC=false` turns the thread off, and pages
  then read what is stale themselves, as `runserver` and the tests do.
- **GitHub's webhook** (`webapp/pulls/webhook.py`, `webapp/pulls/events.py`), where it is
  [turned on](#githubs-webhook): `/webhooks/github` checks the signature, saves the event
  (`pulls_githubevent`: the repository, the commit of a check, nothing else of the delivery) and
  answers. A thread of that worker then reads the repository's list, and its facts when a check
  moved on the head commit of an open pull request. It waits 3 seconds for the rest of a burst, and
  reads one repository at most every 20 seconds (`PULLS_EVENT_SECONDS`), because every read of the
  facts costs GraphQL points. An event counts as handled once its read is done: a read that failed is
  tried again every 20 seconds, until the background sync has been round. That sync is unchanged: it
  covers what the webhook missed.
- **The active run sync** (`webapp/runs/background.py`): a second thread in each gunicorn worker
  asks the driver of every queued or in-progress run every 30 seconds
  (`RUN_BACKGROUND_SYNC_SECONDS`), so a run's saved state, which the API and the MCP tools read,
  follows GitHub Actions even when nobody has its page open. It also gives up on a run stuck
  "starting" and collects the result of a run seen completed. A run checked less than an interval
  ago is not asked again, and one pass at a time runs, under a lease of its own
  (`runs_sync:running_until`, at most 5 minutes). `RUN_BACKGROUND_SYNC=false` turns it off; the
  pages, the API and the MCP tools still ask about the runs they show when their state is stale.
- **A pull request's page is drawn from the database** (`webapp/pulls/prdata.py`,
  `webapp/pulls/pagerefresh.py`): what each tab reads first (the pull request, its conversation,
  review threads, commits, files and checks) is saved in `pulls_keptread` when it is read, and
  the page is drawn from those rows, so only a page never opened before waits for GitHub. Its
  heading says when they were synced ("Synced 12m ago"). When one it shows is
  older than its time (a minute for the pull request itself, 30 seconds for the conversation and
  the checks, 10 minutes for the commits and files of a head), the heading says "Syncing…"
  instead, and a thread pool in the worker (2 threads) reads those again with their
  ETags after the page is sent. The page asks `/pr/<owner>/<name>/<number>/sync/` every 2 seconds
  for up to a minute; when the check found something new it loads again, otherwise it says when
  it was synced (and, if so, that GitHub could not be reached). `PULLS_PAGE_REFRESH=inline`
  reads old rows again while the page is drawn instead, as the tests do.
- **Only a first sign-in waits for GitHub** (`webapp/accounts/recheck.py`). It asks about every
  project's access rules and every private repository, and saves the answers. Later sign-ins go by
  the saved answers and ask the same again after the person is in, one person at a time and 3 calls
  at once in a thread of the worker, so that calls are left for the page they open meanwhile. The
  sync of the lists waits for it. Someone whose access is gone is signed out on the first page
  after the check; if GitHub cannot be reached, the saved answers stand. A sign-in asks GitHub
  first, as the first one does, when the saved answers let the person in nowhere, or cannot be used:
  a project was added or removed since, an administrator took away a grant they counted on, or
  the person's GitHub login changed.
- **GitHub sees at most 5 requests in flight** from a worker, from every thread together
  (`github.client.MAX_IN_FLIGHT`); the repositories are read by one pool of 5 threads per
  worker, kept for its life.
- **A pool of database connections** per worker (Django's, on psycopg_pool): `DB_POOL_MIN_SIZE`
  (1), `DB_POOL_MAX_SIZE` (12), `DB_POOL_TIMEOUT` (10 s to wait for a free one) and
  `DB_POOL_MAX_IDLE` (an idle one is closed after 300 s). `DB_POOL=false` goes back to a
  connection kept a minute per thread. Each connection is checked before use, since Serverless
  SQL may drop an idle one. The sync runs every 5 minutes, so the database seldom scales to zero
  while a container is up.

## Housekeeping

`manage.py housekeeping` (`webapp/housekeeping/`) asks GitHub what changes rarely and saves it in
the database, which the app then reads as the truth. No page asks GitHub for any of it. The
steps run in order, each on its own:

| Step | What it saves | Read by |
|---|---|---|
| `installations` | Every installation of each connection's GitHub App: one listing per App (`GET /app/installations`), and the repository list of an installation on selected repositories | The token that reads a repository or organisation, and how an access rule is checked (`github.live.token_for`) |
| `discovery` | Each project's discovered repositories: from its root's `.gitmodules` on its base branch (`discover = "gitmodules"`), or every unarchived repository of its root's owner (`discover = "org"`, `GET /orgs/{org}/repos`, read with App A's installation there, else only the public ones) | Every list of a project's repositories (`pulls.discovery`) |
| `repo_readers` | For everyone who has signed in, whether they may read each private repository the app knows of, asked as App A's installation (`collaborators/{login}/permission`); a repository App A is not installed on keeps the answer from the person's last sign-in, which asks with their own token. Each sign-in checks the same for that person (after the first, in the background) | Every list and page that shows a repository (`accounts.repo_access`): a page only reads these rows. A page of one repository found since the person's last check checks that one repository, once |
| `access_decisions` | For everyone who has signed in, whether they may start tests in each project, read with App A's installations alone: a team rule always, a repository permission rule where App A is installed on the repository. A browser keeps the answer of the person's last sign-in, which asks with their own token, for a project whose rule only that token can answer, unless a team or an administrator now lets them in. API and MCP tokens go by the App's answers. Each sign-in checks the same for that person (after the first, in the background) | The gate and every page that offers a test (`accounts.access`): a page only reads these rows. Starting and cancelling a test still ask GitHub, about that one project |
| `home_reads_public` | Whether App A's home installation reads a public repository it is not installed on, probed on up to three of the projects' own repositories | `token_for`: if it does, the home installation reads every repository App A is not installed on, and GitHub answers 404 for a private one; if not, `GITHUB_READ_TOKEN` does |
| `closed_pulls` | For each pull request the lists' sync marked closed because it left the open list (which does not say whether it was merged), GitHub's own state, read one pull request at a time (`GET /repos/{owner}/{repo}/pulls/{number}`), newest update first, at most 500 a run. The first run after the migration that adds `merge_unread` reads every closed pull request saved as not merged | Every list, page, API answer and MCP tool that shows whether a pull request was merged (`pulls.closed`). Until it has run, the API gives `merged: null` for such a pull request |
| `sessions` | Expired sessions deleted (`clearsessions`), and the GitHub refresh tokens kept for them | |
| `page_reads` | The pull request pages' saved reads (`pulls_keptread`) not read from GitHub for two weeks deleted: their pages have not been opened since | The pull request pages (`pulls.prdata`): one opened again reads GitHub once |
| `github_events` | The webhook's events (`pulls_githubevent`) handled over an hour ago deleted. The webhook's own thread does the same after each read, so this only finds some where no event has come since | |

A step that GitHub fails (an outage, a refusal) keeps what the previous run saved and does not stop
the others, and the run still succeeds, so an outage never blocks a deploy. A step that fails for
any other reason is a bug: the other steps still run, then the run fails, and so does the deploy.
Each run is a row in `housekeeping_run`, with every step's outcome, and a line per step in the
job's log.

It runs:

- **every 6 hours**, as the Serverless Job `osaid-review-prod-housekeeping` (`housekeeping_schedule`
  of `modules/service`);
- **in each deploy**, through the manage job, after the migrations and before the container
  switches, so new code never serves before the state it reads exists;
- **by hand**, when something changed that should not wait for the next run, for example App A
  newly installed somewhere, or a new submodule:

  ```sh
  scw jobs definition start <housekeeping job uuid> region=fr-par
  ```

  The job's UUID is the part of `SCW_HOUSEKEEPING_JOB_DEFINITION_ID` after the `/`. One step on
  its own: add `startup-command.0=/app/deploy/entrypoint.sh startup-command.1=python
  startup-command.2=manage.py startup-command.3=housekeeping startup-command.4=installations`.

A project or an extra repository added to `webapp/config/projects.toml` is listed at once: only
what `.gitmodules` names waits for a run. Locally, `seed_demo` (both `run_local_*.sh` scripts) runs
housekeeping first.

## Metrics

Each gunicorn worker pushes its Prometheus metrics to Cockpit every 60 seconds with remote-write
(`webapp/osaid_review/metrics.py`, started by `deploy/gunicorn.conf.py`). Cockpit does not scrape
Serverless Containers, so there is no `/metrics` page. Terraform creates the data source
(`osaid-review-prod-app`, kept 31 days) and a token that can only push metrics, and gives the
container `COCKPIT_METRICS_PUSH_URL` and the secret `COCKPIT_METRICS_TOKEN`. The manage job pushes
nothing. Grafana lists the source under its name: Explore ▸ `osaid-review-prod-app`.

Every series has `job="osaid-review"` and `instance="<host>-<pid>"`, one per worker. A worker is
replaced after about 1000 requests (gunicorn's `max_requests`), and each deploy brings new hosts,
so sum over `instance`:

| Series | What |
|---|---|
| `osaid_http_requests_total{method,route,status}` | Requests answered. `route` is Django's URL pattern, `unmatched` for none, never a path. |
| `osaid_http_request_duration_seconds{method,route}` | Histogram of the time to answer, middleware included. |
| `osaid_http_request_db_queries_total{route}`, `osaid_http_request_db_seconds_total{route}` | Database queries made for requests, and their time. |
| `osaid_http_request_github_calls_total{route}`, `osaid_http_request_github_seconds_total{route}` | Calls to GitHub made for requests, and their time. |
| `osaid_db_connections_opened_total`, `osaid_db_connect_seconds` | Database connections taken (from the pool, or opened), and a histogram of the time to get one. |
| `osaid_background_sync_seconds{outcome}` | Histogram of one background sync's time, `synced` or `failed`. |
| `osaid_github_requests_total{method,endpoint,status}` | Every call to GitHub. `endpoint` is the API path with names and numbers replaced (`/repos/:owner/:repo/installation`); `[download]` and `[media]` are the hosts downloads and images come from; `status="none"` is no answer. |
| `osaid_github_request_duration_seconds{method,endpoint}` | Histogram of one call's time. |
| `osaid_github_wait_seconds` | Histogram of the time a call waited for its turn before it was sent. |
| `osaid_step_duration_seconds{step}` | Histogram of the time in one step of the app, the log line's `step_<name>_ms`. |
| `process_*`, `python_*` | prometheus_client's own: memory, CPU, open files, garbage collection. |

For example, the slowest pages, and where their time goes:

```
histogram_quantile(0.95, sum by (route, le) (rate(osaid_http_request_duration_seconds_bucket[15m])))
sum by (route) (rate(osaid_http_request_github_seconds_total[15m])) / sum by (route) (rate(osaid_http_requests_total[15m]))
sum by (endpoint, status) (rate(osaid_github_requests_total[15m]))
histogram_quantile(0.95, sum by (step, le) (rate(osaid_step_duration_seconds_bucket[15m])))
```

Cockpit bills custom metrics by the samples it ingests: every push is one sample per series. With
two workers and the pages in use, that is a few hundred series per worker, of which the steps are
at most about 300 (8 for each of 38 steps, once it has run). The variables
`metrics_push_seconds`, `metrics_retention_days` and `metrics_enabled` of `modules/service` trade
it off. Turning metrics on needs `ObservabilityFullAccess` for the Terraform identity
(`bootstrap/main.tf`, applied with `bootstrap_state.sh apply`).

## The domain

`osaidprojects.org` is bought through Scaleway, which then hosts its DNS, all in
`infra/terraform/environments/prod/domain.tf`. The app gets `review.osaidprojects.org`: a
Serverless Container's own domain needs a CNAME, and the bare `osaidprojects.org` cannot have one,
so it stays free for something else. The `*.functions.fnc` address keeps working too.

Nothing is bought until the registrant is given. The registrant is personal data, so it is never
in the repository: it is the repository secret `TF_DOMAIN_OWNER_CONTACT`, and once applied it is
also in the Terraform state, which is private.

1. **Permission**: the Terraform identity needs `DomainsDNSFullAccess` in the project
   (`bootstrap/main.tf`). An organisation admin applies that once, with their own key:

   ```sh
   export SCW_ACCESS_KEY=… SCW_SECRET_KEY=… TF_VAR_project_id=92a8ba00-9e4d-4262-9e69-425548f23cda
   infra/scripts/bootstrap_state.sh apply
   ```

2. **The registrant**, as JSON in a file outside the repository. These are the fields, with
   invented values:

   ```json
   {
     "legal_form": "association",
     "company_name": "Example Foundation",
     "firstname": "Alex",
     "lastname": "Example",
     "email": "domains@example.org",
     "phone_number": "+1.5555550100",
     "address_line_1": "1 Example Street",
     "city": "Exampleville",
     "state": "CA",
     "zip": "90000",
     "country": "US"
   }
   ```

   `legal_form` is `individual`, `corporate`, `association` or `other`. `company_name`,
   `address_line_2` and `state` are optional. `lang` defaults to `en_US`. `whois_opt_in`
   defaults to `false`, which keeps the contact out of public WHOIS. Then:

   ```sh
   gh secret set TF_DOMAIN_OWNER_CONTACT < registrant.json && rm registrant.json
   ```

3. **Buy it**: run `terraform` by hand on `main`. This apply buys the domain, for a year at a time
   with auto-renew, and charges the organisation's Scaleway account. Scaleway checked the price at
   €8.61 for the first year. It then creates the zone and the `review` CNAME. The run's outputs say
   `domain_registered=true`.

4. **Bind it**: once `dig +short review.osaidprojects.org` answers with the container's address
   (a new domain can take from minutes to a few hours), set
   `gh variable set TF_BIND_CUSTOM_DOMAIN --body true` and run `terraform` by hand again. Scaleway
   issues the certificate during that apply. If it fails because the name does not resolve yet,
   rerun it later.

5. **Sign-in**: App A must list the domain's callback URL (see [App A](#app-a-osaid-review)).

The registration can't be undone from Terraform: `prevent_destroy` stops any plan that would
delete it, and removing the secret afterwards makes the plan fail rather than drop the domain. The
contact is changed in the Scaleway console (Domains and DNS), not here, because Terraform ignores
changes to it after the purchase. Renewal is automatic. To stop it, turn auto-renew off in the
console.

## The MCP server

The MCP server ([mcp.md](mcp.md)) needs no setting, secret or GitHub change of its own: it is
served at `/mcp` of whichever address a client uses (`https://review.osaidprojects.org/mcp`), and
its OAuth endpoints at `/oauth/` and `/.well-known/` of the same address. A token is bound to the
address it was asked at, so a client connected through the `*.functions.fnc` address has to
connect again to use the domain.

- **Addresses.** They come from the request: `ALLOWED_HOSTS` decides which hosts there are, and
  the scheme comes from the platform's `X-Forwarded-Proto` (`SECURE_PROXY_SSL_HEADER`), so the
  metadata says `https://`.
- **GitHub.** Nothing changes for App A: people sign in to connect a client as they sign in to
  any page, and App A asks for no OAuth scopes.
- **The registration limit** per address is counted in the cache. Without `CACHE_URL` each
  process counts on its own; the overall limit (60 an hour) is counted in the database.
- **Disconnecting everyone.** Every MCP token is a row in `tokens_apitoken` with `kind`
  `mcp_access` or `mcp_refresh`; setting `revoked_at` on them ends every connection.
