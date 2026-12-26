# --- Identity and placement ---------------------------------------------------

variable "name" {
  description = "Resource name for this environment, e.g. osaid-review-prod: the container, registry, database, secrets path, job and IAM applications."
  type        = string
}

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "project_id" {
  description = "Scaleway project that holds this environment and nothing else (IAM rules are project-scoped)."
  type        = string
}

# --- Domain -------------------------------------------------------------------

variable "domain" {
  description = "Public hostname, e.g. review.example.org, for ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS. Empty: the container's own *.functions.fnc address only."
  type        = string
  default     = ""
}

variable "bind_custom_domain" {
  description = "Bind domain to the container. Set true only after its CNAME points at the container_domain_name output."
  type        = bool
  default     = false

  validation {
    condition     = !var.bind_custom_domain || var.domain != ""
    error_message = "bind_custom_domain needs domain."
  }
}

# --- Storage and database -------------------------------------------------------

variable "reports_bucket_name" {
  description = "Object Storage bucket for run reports (globally unique in the region)."
  type        = string
}

variable "bucket_admin_principals" {
  description = "Principals with full bucket access once the bucket policy is on, e.g. [\"application_id:<terraform app>\", \"user_id:<operator>\"]. Must include the Terraform identity. Empty: no bucket policy."
  type        = list(string)
  default     = []
}

variable "database_max_cpu" {
  description = "Upper vCPU bound of the Serverless SQL Database; caps cost."
  type        = number
  default     = 2
}

# --- Runtime --------------------------------------------------------------------

variable "min_scale" {
  description = "Web container instances kept running. 1 keeps one up (no cold start, and the background syncs go on); 0 scales to zero."
  type        = number
  default     = 1
}

variable "max_scale" {
  description = "Maximum container instances."
  type        = number
  default     = 2
}

variable "request_timeout" {
  description = "Container request timeout and GUNICORN_TIMEOUT, in seconds."
  type        = number
  default     = 60
}

variable "web_concurrency" {
  description = "Gunicorn workers per instance (WEB_CONCURRENCY)."
  type        = number
  default     = 2
}

variable "gunicorn_threads" {
  description = "Threads per gunicorn worker (GUNICORN_THREADS)."
  type        = number
  default     = 4
}

variable "container_cpu_limit" {
  description = "Web container mvCPU. Scaleway pairs 1120 mvCPU with 2048 MB."
  type        = number
  default     = 1120
}

variable "container_memory_limit" {
  description = "Web container memory in MB: two gunicorn workers."
  type        = number
  default     = 2048
}

variable "container_local_storage_limit" {
  description = "Web container ephemeral disk in MB."
  type        = number
  default     = 4000
}

variable "worker_cpu_limit" {
  description = "mvCPU of one worker container. Scaleway pairs 1120 mvCPU with 2048 MB."
  type        = number
  default     = 1120
}

variable "worker_memory_limit" {
  description = "Memory of one worker container in MB: gunicorn, and one session's claude command or static tools beside it."
  type        = number
  default     = 2048
}

variable "worker_local_storage_limit" {
  description = "Ephemeral disk of one worker container in MB: a session unpacks the pull request's head commit under /data."
  type        = number
  default     = 4000
}

variable "worker_max_scale" {
  description = "Most worker containers at once, one session to each. 10 is as many messages as a Scaleway Queues trigger hands out at a time."
  type        = number
  default     = 10
}

variable "worker_timeout" {
  description = "Worker request timeout in seconds. 3600 is Scaleway's most; an agentic review may take 27 minutes."
  type        = number
  default     = 3600
}

variable "log_level" {
  description = "LOG_LEVEL for the app."
  type        = string
  default     = "INFO"
}

# --- GitHub Apps (webapp/config/projects.toml connections) ---------------------------
# Empty until the Apps exist (docs/deployment.md): Terraform applies without them, the app
# refuses to start until they are set.

variable "conn_nightscout_app_id" {
  description = "CONN_NIGHTSCOUT_APP_ID: App A, which signs people in and reads pull requests."
  type        = string
  default     = ""
}

variable "conn_nightscout_installation_id" {
  description = "CONN_NIGHTSCOUT_INSTALLATION_ID: App A's home installation (optional: it is looked up per repository)."
  type        = string
  default     = ""
}

variable "conn_nightscout_private_key" {
  description = "CONN_NIGHTSCOUT_PRIVATE_KEY: App A's private key, PEM."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_trio_harness_app_id" {
  description = "CONN_TRIO_HARNESS_APP_ID: App B, which starts runs on the test harness repository."
  type        = string
  default     = ""
}

variable "conn_trio_harness_installation_id" {
  description = "CONN_TRIO_HARNESS_INSTALLATION_ID: App B's one installation (required)."
  type        = string
  default     = ""
}

variable "conn_trio_harness_private_key" {
  description = "CONN_TRIO_HARNESS_PRIVATE_KEY: App B's private key, PEM."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_osaid_review_bot_app_id" {
  description = "CONN_OSAID_REVIEW_BOT_APP_ID: App C, the bot that posts comments on pull requests (optional)."
  type        = string
  default     = ""
}

variable "conn_osaid_review_bot_private_key" {
  description = "CONN_OSAID_REVIEW_BOT_PRIVATE_KEY: App C's private key, PEM (optional)."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_nocturne_harness_installation_id" {
  description = "CONN_NOCTURNE_HARNESS_INSTALLATION_ID: App B's installation on nightscout/nocturne-test-harness (required). Its App ID and key are App B's."
  type        = string
  default     = ""
}

variable "github_app_client_id" {
  description = "GITHUB_APP_CLIENT_ID: App A's client ID, for sign-in."
  type        = string
  default     = ""
}

variable "github_app_client_secret" {
  description = "GITHUB_APP_CLIENT_SECRET: App A's client secret."
  type        = string
  sensitive   = true
  default     = ""
}

variable "github_app_slug" {
  description = "GITHUB_APP_SLUG: App A's slug, for its install link."
  type        = string
  default     = "osaid-review"
}

variable "github_read_token" {
  description = "GITHUB_READ_TOKEN: optional fine-grained token with public read only, for public repositories the Apps' tokens cannot read."
  type        = string
  sensitive   = true
  default     = ""
}

variable "github_webhook_secret" {
  description = "GITHUB_WEBHOOK_SECRET: what App A's webhook signs its deliveries with. Empty: none is taken."
  type        = string
  sensitive   = true
  default     = ""
}

variable "access_permission_via_user_token" {
  description = "ACCESS_PERMISSION_VIA_USER_TOKEN (README, To verify once the GitHub Apps exist)."
  type        = bool
  default     = true
}

# --- Autofill ---------------------------------------------------------------------

variable "autofill_backend" {
  description = "AUTOFILL_BACKEND: auto (the claude command when claude_code_oauth_token is set), claude, or off."
  type        = string
  default     = "auto"

  validation {
    condition     = contains(["auto", "claude", "off"], var.autofill_backend)
    error_message = "autofill_backend takes auto, claude or off (fake is for local mode)."
  }
}

variable "claude_code_oauth_token" {
  description = "CLAUDE_CODE_OAUTH_TOKEN (from `claude setup-token`) the claude command signs in with. Empty: no Autofill."
  type        = string
  sensitive   = true
  default     = ""
}

variable "metrics_enabled" {
  description = "Create a Cockpit metrics source and a push token, and have the app push its Prometheus metrics there."
  type        = bool
  default     = true
}

variable "metrics_retention_days" {
  description = "How long Cockpit keeps the app's metrics."
  type        = number
  default     = 31
}

variable "metrics_push_seconds" {
  description = "How often each gunicorn worker pushes its metrics (METRICS_PUSH_SECONDS). Every push is one sample per series: halving this doubles what Cockpit ingests."
  type        = number
  default     = 60
}

variable "housekeeping_schedule" {
  description = "When manage.py housekeeping runs (crontab, UTC). Off the hour, so it does not meet other jobs."
  type        = string
  default     = "17 */6 * * *"
}
