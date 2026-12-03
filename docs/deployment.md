# Deployment

osaid-review runs on Scaleway, in the project `osaid-review` of the Nightscout Foundation's
organisation, in `fr-par`. Terraform (`infra/terraform/`) describes everything, and GitHub Actions
applies it and deploys the code, the same way as trio-support-backend and trio-telemetry. There is
one environment: prod, deployed from `main`.

## What runs where

| Piece | Scaleway resource | Terraform |
|---|---|---|
| The app: gunicorn, 2 workers × 4 threads, and Autofill's `claude` command beside it | Serverless Container `osaid-review-prod`, 2048 MB / 1120 mvCPU, 1–2 instances, 4 GB of disk for autofill work folders | `modules/container` |
| Its images | Container Registry namespace `osaid-review-prod` | `modules/container` |
| The database, and the cache of GitHub's replies (table `osaid_review_cache`) | Serverless SQL Database (PostgreSQL), scales to zero | `modules/sql_database` |
| Run reports, `reports/<run id>/report.html` | Private bucket `osaid-review-reports-prod`, served only through the app's gated view | `modules/bucket` |
| Migrations before each deploy, and management commands by hand | Serverless Job `osaid-review-prod-manage`, no schedule | `modules/job` |
| Every secret the container gets, also read by the job | Secret Manager, `/osaid-review-prod/` | `modules/secrets` |
| Identities | IAM applications `osaid-review-prod-runtime` (bucket objects, database), `osaid-review-prod-ci` (registry, container, job) and `osaid-review-terraform` | `modules/iam_app`, `bootstrap/` |
| Terraform state | Bucket `osaid-review-tfstate`, versioned | `bootstrap/` |

The app serves on the container's own address, `https://<…>.functions.fnc.fr-par.scw.cloud` (the
`public_url` output). A custom domain is two pull requests later: see [A custom domain](#a-custom-domain).

The image (`deploy/Dockerfile`) holds the app, its collected static files (served by whitenoise)
and a pinned release of the `claude` command, checked against the SHA-256 Anthropic publishes. Its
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
  builds and pushes the image, points the manage job at it and runs it (migrations), switches the
  container, waits for it, and checks `/healthz`. If the switch or the check fails, the container
  and the job go back to the previous image. It can be run by hand, for any commit on `main`.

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
| `TF_CONN_TRIO_HARNESS_APP_ID` | variable | App B's ID. |
| `TF_CONN_TRIO_HARNESS_PRIVATE_KEY` | secret | App B's private key, the whole PEM. |
| `TF_CONN_TRIO_HARNESS_INSTALLATION_ID` | variable | App B's installation on the harness repository. |
| `TF_CLAUDE_CODE_OAUTH_TOKEN` | secret | Optional: from `claude setup-token`. Without it there is no Autofill button. |
| `TF_GITHUB_READ_TOKEN` | secret | Optional: `GITHUB_READ_TOKEN`, public read only (README, "To verify once the GitHub Apps exist"). |
| `TF_BUCKET_ADMIN_PRINCIPALS` | variable | Optional, HCL list: turns on the reports bucket's policy. Must include `application_id:<the Terraform application>`. |

Environment `prod`, read by `deploy.yml`, all set by `sync_github_secrets.sh` from Terraform's
outputs: the secrets `SCW_ACCESS_KEY` and `SCW_SECRET_KEY` (the deploy identity), and the
variables `SCW_DEFAULT_REGION`, `SCW_CONTAINER_ID`, `SCW_CONTAINER_URL`, `SCW_REGISTRY_ENDPOINT`
and `SCW_JOB_DEFINITION_ID`.

Terraform generates the rest: Django's `SECRET_KEY`, the Fernet `SESSION_TOKEN_KEY` (replacing it
signs everyone out), the database's credentials and the bucket's keys. They are in the state,
which is why its bucket is private.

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

4. **The GitHub Apps**: create them as [below](#the-github-apps), with the address from step 3, and
   set their secrets and variables (table above). Set `TF_CLAUDE_CODE_OAUTH_TOKEN` too, for
   Autofill.

5. **Configure and deploy**: run `terraform` by hand on `main` (Actions ▸ terraform ▸ Run
   workflow), which gives the container and the job the App credentials, then run `deploy` by
   hand on `main`. When it is green, open the address and sign in.

After that, merging to `main` is the whole process.

## The GitHub Apps

Both belong to the organisation that owns the projects (`nightscout`). Neither needs a webhook:
untick Active.

**App A** (connection `nightscout`, slug `osaid-review`): signs people in and reads everything the
pull request pages show.

- Callback URL: `<public_url>/accounts/github/login/callback/`. Leave "Request user
  authorization (OAuth) during installation" off, and "Expire user authorization tokens" on.
- Repository permissions, all read-only: Metadata, Contents, Pull requests, Checks, Actions,
  Commit statuses. Organization permissions: Members, read-only.
- Install it on the organisations and repositories of the projects in
  `webapp/config/projects.toml`.
- Generate a client secret and a private key.

**App B** (connection `trio-harness`): starts runs on the test harness and reads their results,
nothing else.

- No callback URL, no user authorization.
- Repository permissions: Actions read and write, Metadata read. Nothing else.
- Install it only on `jwoglom/trio-test-harness`; its installation ID is in the address of the
  installation's settings page.
- Generate a private key. See [adding a strategy](adding-a-strategy.md) for why this is a separate
  App.

The README's "To verify once the GitHub Apps exist" lists what to check once they do.

## Operations

**Logs**: Scaleway console ▸ Cockpit ▸ Grafana, the "Serverless Containers" and "Serverless Jobs"
log dashboards (the container's and the manage job's stdout).

**A management command** (for example `collect_results <run id>`), with the app's environment:

```sh
scw jobs definition start <job uuid> region=fr-par \
  startup-command.0=python startup-command.1=manage.py \
  startup-command.2=collect_results startup-command.3=<run id>
```

The job's UUID is the part of `SCW_JOB_DEFINITION_ID` after the `/`.

**Roll back**: run `deploy` by hand with the `sha` of the commit to go back to. Migrations are not
undone, so keep them backward compatible (add a column in one release, remove the old one in the
next).

**Rotate a key**: run `terraform` by hand with `replace`, for example
`module.service.module.ci_iam.scaleway_iam_api_key.this`, then rerun `sync_github_secrets.sh`.
Replacing `module.service.module.runtime_iam.scaleway_iam_api_key.this` also changes the
database password and the bucket's keys; the container gets them in the same apply. The
Terraform identity's own key is rotated by `bootstrap_state.sh apply`.

**Update the `claude` command**: change `CLAUDE_CODE_VERSION` and `CLAUDE_CODE_SHA256` in
`deploy/Dockerfile` (the `linux-x64` checksum from
`https://downloads.claude.ai/claude-code-releases/<version>/manifest.json`).

**Cost**: the container is up around the clock (`min_scale = 1`), so it is most of the bill. A
second instance starts only under load (`max_scale = 2`). The database scales to zero when idle,
and its first query afterwards waits a few seconds. Sizes are variables of `modules/service`.

## A custom domain

1. In `infra/terraform/environments/prod/main.tf`, set `domain`. Merge: it goes into
   `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`.
2. Point the name's CNAME at the `container_domain_name` output. Once it resolves, set
   `bind_custom_domain = true` and merge; Scaleway issues the certificate during that apply.
3. Change App A's callback URL to the new address.
