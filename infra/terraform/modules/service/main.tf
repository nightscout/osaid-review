# One environment of osaid-review: identities, report bucket, database, secrets, the web
# container, the worker containers and the job that migrates. environments/prod calls this module.

data "scaleway_account_project" "this" {
  project_id = var.project_id
}

locals {
  organization_id = data.scaleway_account_project.this.organization_id
}

# --- Identities --------------------------------------------------------------
# The project holds nothing but this service, so project-scoped rules reach only this bucket
# and this database.

module "runtime_iam" {
  source             = "../iam_app"
  organization_id    = local.organization_id
  name               = "${var.name}-runtime"
  description        = "Runtime identity for ${var.name}: report objects and the Serverless SQL database"
  default_project_id = var.project_id

  rules = [
    {
      project_ids = [var.project_id]
      permission_set_names = [
        "ObjectStorageObjectsRead",
        "ObjectStorageObjectsWrite",
        "ObjectStorageObjectsDelete",
        # HEAD of a report that is not there answers 404 only with list rights; 403 otherwise
        "ObjectStorageBucketsRead",
        "ServerlessSQLDatabaseReadWrite",
      ]
    },
  ]
}

module "ci_iam" {
  source             = "../iam_app"
  organization_id    = local.organization_id
  name               = "${var.name}-ci"
  description        = "GitHub Actions deploy identity for ${var.name} (image push, container and job update)"
  default_project_id = var.project_id

  rules = [
    {
      project_ids = [var.project_id]
      permission_set_names = [
        "ContainerRegistryFullAccess",
        "ContainersFullAccess",
        "ServerlessJobsFullAccess",
      ]
    },
  ]
}

# --- Data --------------------------------------------------------------------

module "reports_bucket" {
  source                 = "../bucket"
  name                   = var.reports_bucket_name
  project_id             = var.project_id
  region                 = var.region
  runtime_application_id = module.runtime_iam.application_id
  admin_principals       = var.bucket_admin_principals
}

module "database" {
  source         = "../sql_database"
  name           = var.name
  project_id     = var.project_id
  region         = var.region
  max_cpu        = var.database_max_cpu
  application_id = module.runtime_iam.application_id
  secret_key     = module.runtime_iam.secret_key
}

# --- Configuration -----------------------------------------------------------

resource "random_password" "django_secret_key" {
  length  = 64
  special = false
}

# SESSION_TOKEN_KEY: a Fernet key (url-safe base64 of 32 bytes) for the GitHub token kept
# encrypted in each person's session. Replacing it signs everyone out.
resource "random_bytes" "session_token_key" {
  length = 32
}

locals {
  session_token_key = replace(replace(random_bytes.session_token_key.base64, "+", "-"), "/", "_")

  # The app's settings (webapp/osaid_review/settings.py, README "Configuration"). Empty values
  # are left out, so an unset installation ID is unset rather than "".
  app_environment_variables = { for name, value in {
    DEBUG                = "false"
    ALLOWED_HOSTS        = join(",", compact([var.domain, ".functions.fnc.${var.region}.scw.cloud", "localhost"]))
    CSRF_TRUSTED_ORIGINS = var.domain != "" ? "https://${var.domain}" : ""
    LOG_LEVEL            = var.log_level
    # GitHub's replies, shared by every process (osaid_review/cacheconfig.py); the table is made
    # by `deploy/entrypoint.sh migrate`
    CACHE_URL       = "dbcache://osaid_review_cache"
    S3_ENDPOINT_URL = module.reports_bucket.endpoint
    S3_REGION       = module.reports_bucket.region
    S3_BUCKET       = module.reports_bucket.name
    # The connections of webapp/config/projects.toml: App A (nightscout) signs people in and
    # reads; App B (trio-harness) starts runs on the harness repositories in jwoglom's account,
    # and the same App B (nocturne-harness) on nightscout/nocturne-test-harness, from its
    # installation in nightscout: one App, two installations, so two connections. App C
    # (osaid-review-bot) posts comments on pull requests: looked up per repository, so it has no
    # installation ID, and optional: without it nothing is posted
    CONN_NIGHTSCOUT_APP_ID                = var.conn_nightscout_app_id
    CONN_NIGHTSCOUT_INSTALLATION_ID       = var.conn_nightscout_installation_id
    CONN_TRIO_HARNESS_APP_ID              = var.conn_trio_harness_app_id
    CONN_TRIO_HARNESS_INSTALLATION_ID     = var.conn_trio_harness_installation_id
    CONN_NOCTURNE_HARNESS_APP_ID          = var.conn_trio_harness_app_id
    CONN_NOCTURNE_HARNESS_INSTALLATION_ID = var.conn_nocturne_harness_installation_id
    CONN_OSAID_REVIEW_BOT_APP_ID          = var.conn_osaid_review_bot_app_id
    GITHUB_APP_CLIENT_ID                  = var.github_app_client_id
    GITHUB_APP_SLUG                       = var.github_app_slug
    ACCESS_PERMISSION_VIA_USER_TOKEN      = tostring(var.access_permission_via_user_token)
    # auto would look for the claude token, which only the worker has
    AUTOFILL_BACKEND = var.autofill_backend == "auto" ? (nonsensitive(var.claude_code_oauth_token != "") ? "claude" : "off") : var.autofill_backend
  } : name => value if value != "" }

  metrics_environment_variables = var.metrics_enabled ? {
    # Each gunicorn worker pushes its Prometheus metrics here (osaid_review.metrics)
    COCKPIT_METRICS_PUSH_URL = scaleway_cockpit_source.metrics[0].push_url
    METRICS_PUSH_SECONDS     = tostring(var.metrics_push_seconds)
  } : {}

  # Where a message starts a worker (webapp/tasks/wake.py)
  wake_environment_variables = {
    TASKS_WAKE_QUEUE_URL        = module.task_worker.queue_url
    TASKS_WAKE_SQS_ENDPOINT_URL = module.task_worker.sqs_endpoint
    TASKS_WAKE_REGION           = var.region
  }

  web_environment_variables = merge(
    local.app_environment_variables,
    local.metrics_environment_variables,
    local.wake_environment_variables,
    {
      WEB_CONCURRENCY  = tostring(var.web_concurrency)
      GUNICORN_THREADS = tostring(var.gunicorn_threads)
      GUNICORN_TIMEOUT = tostring(var.request_timeout)
    },
  )

  worker_environment_variables = merge(
    local.app_environment_variables,
    local.metrics_environment_variables,
    local.wake_environment_variables,
    {
      WEB_CONCURRENCY      = "1"
      GUNICORN_TIMEOUT     = tostring(var.worker_timeout)
      TASK_TIMEOUT_SECONDS = tostring(var.worker_timeout)
    },
  )

  # Set once the GitHub Apps exist (docs/deployment.md), or optional. Left out while empty, since
  # Secret Manager stores no empty versions. The app does not start without the App ones.
  optional_secret_values = {
    CONN_NIGHTSCOUT_PRIVATE_KEY       = var.conn_nightscout_private_key
    CONN_TRIO_HARNESS_PRIVATE_KEY     = var.conn_trio_harness_private_key
    CONN_NOCTURNE_HARNESS_PRIVATE_KEY = var.conn_trio_harness_private_key # the same App B
    CONN_OSAID_REVIEW_BOT_PRIVATE_KEY = var.conn_osaid_review_bot_private_key
    GITHUB_APP_CLIENT_SECRET          = var.github_app_client_secret
    GITHUB_READ_TOKEN                 = var.github_read_token
    GITHUB_WEBHOOK_SECRET             = var.github_webhook_secret
    CLAUDE_CODE_OAUTH_TOKEN           = var.claude_code_oauth_token
  }

  # Names are listed separately: for_each keys may not be sensitive
  secret_names = concat(
    ["SECRET_KEY", "SESSION_TOKEN_KEY", "DATABASE_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"],
    ["TASKS_WAKE_ACCESS_KEY_ID", "TASKS_WAKE_SECRET_ACCESS_KEY"],
    [for name, value in local.optional_secret_values : name if nonsensitive(value != "")],
    var.metrics_enabled ? ["COCKPIT_METRICS_TOKEN"] : [],
  )

  secret_values = merge(
    {
      SECRET_KEY                   = random_password.django_secret_key.result
      SESSION_TOKEN_KEY            = local.session_token_key
      DATABASE_URL                 = module.database.database_url
      S3_ACCESS_KEY_ID             = module.runtime_iam.access_key
      S3_SECRET_ACCESS_KEY         = module.runtime_iam.secret_key
      TASKS_WAKE_ACCESS_KEY_ID     = module.task_worker.publish_access_key
      TASKS_WAKE_SECRET_ACCESS_KEY = module.task_worker.publish_secret_key
    },
    { for name, value in local.optional_secret_values : name => value if nonsensitive(value != "") },
    var.metrics_enabled ? { COCKPIT_METRICS_TOKEN = scaleway_cockpit_token.metrics_push[0].secret_key } : {},
  )

  # The secrets the jobs do not get: no command they run needs the claude token or starts a
  # worker, they push no metrics, and GitHub's webhook calls the web container
  container_only_secrets = [
    "CLAUDE_CODE_OAUTH_TOKEN", "COCKPIT_METRICS_TOKEN", "GITHUB_WEBHOOK_SECRET",
    "TASKS_WAKE_ACCESS_KEY_ID", "TASKS_WAKE_SECRET_ACCESS_KEY",
  ]
}

# --- Metrics -----------------------------------------------------------------
# A Cockpit data source of the app's own Prometheus metrics, which each gunicorn worker pushes
# to with remote-write, and a token that can only push metrics (osaid_review/metrics.py,
# docs/deployment.md "Metrics"). Grafana shows the source under its name.

resource "scaleway_cockpit_source" "metrics" {
  count          = var.metrics_enabled ? 1 : 0
  project_id     = var.project_id
  region         = var.region
  name           = "${var.name}-app"
  type           = "metrics"
  retention_days = var.metrics_retention_days
}

resource "scaleway_cockpit_token" "metrics_push" {
  count      = var.metrics_enabled ? 1 : 0
  project_id = var.project_id
  region     = var.region
  name       = "${var.name}-metrics-push"

  scopes {
    write_metrics = true
  }
}

module "secrets" {
  source     = "../secrets"
  project_id = var.project_id
  region     = var.region
  path       = "/${var.name}"
  names      = local.secret_names
  values     = local.secret_values
}

# --- Compute -----------------------------------------------------------------

module "container" {
  source              = "../container"
  name                = var.name
  project_id          = var.project_id
  region              = var.region
  memory_limit        = var.container_memory_limit
  cpu_limit           = var.container_cpu_limit
  local_storage_limit = var.container_local_storage_limit
  min_scale           = var.min_scale
  max_scale           = var.max_scale
  timeout             = var.request_timeout
  max_concurrency     = var.web_concurrency * var.gunicorn_threads
  custom_domain       = var.bind_custom_domain ? var.domain : ""

  environment_variables = local.web_environment_variables
  # The claude command runs only on the workers
  secret_environment_variables = { for name, value in local.secret_values : name => value if name != "CLAUDE_CODE_OAUTH_TOKEN" }
}

# Autofills and agentic reviews: none runs while nothing waits, and each waiting one starts a
# container (webapp/tasks).
module "task_worker" {
  source              = "../task_worker"
  name                = "${var.name}-worker"
  project_id          = var.project_id
  region              = var.region
  namespace_id        = module.container.namespace_id
  memory_limit        = var.worker_memory_limit
  cpu_limit           = var.worker_cpu_limit
  local_storage_limit = var.worker_local_storage_limit
  max_scale           = var.worker_max_scale
  timeout             = var.worker_timeout
  # As the housekeeping job's below: the deploy that this applies after has pushed it
  image = "${module.container.registry_endpoint}/osaid-review:latest"

  environment_variables        = local.worker_environment_variables
  secret_environment_variables = { for name, value in local.secret_values : name => value if name != "GITHUB_WEBHOOK_SECRET" }
}

# Migrations, before each deploy switches the image, and any management command by hand. Not
# the claude token: no command it runs needs one.
module "manage_job" {
  source                = "../job"
  name                  = "${var.name}-manage"
  description           = "Runs deploy/entrypoint.sh migrate for each deploy (deploy.yml), or a management command by hand."
  project_id            = var.project_id
  region                = var.region
  command               = ["/app/deploy/entrypoint.sh", "migrate"]
  environment_variables = local.app_environment_variables
  secret_ids            = { for name, id in module.secrets.secret_ids : name => id if !contains(local.container_only_secrets, name) }
}

# manage.py housekeeping every 6 hours: where the GitHub Apps are installed, each project's
# .gitmodules, whether App A's home installation reads public repositories, expired sessions
# (webapp/housekeeping). Saved in the database, which the app reads as the truth. Each deploy
# also runs it once, through the manage job, before the container switches.
module "housekeeping_job" {
  source        = "../job"
  name          = "${var.name}-housekeeping"
  description   = "Runs manage.py housekeeping every 6 hours (webapp/housekeeping)."
  project_id    = var.project_id
  region        = var.region
  command       = ["/app/deploy/entrypoint.sh", "python", "manage.py", "housekeeping"]
  cron_schedule = var.housekeeping_schedule
  # The app's image as the deploy that added this job pushed it (it applies after that deploy),
  # so the schedule never runs a placeholder; deploy.yml moves it to each new image after.
  bootstrap_image       = "${module.container.registry_endpoint}/osaid-review:latest"
  environment_variables = local.app_environment_variables
  secret_ids            = { for name, id in module.secrets.secret_ids : name => id if !contains(local.container_only_secrets, name) }
}
