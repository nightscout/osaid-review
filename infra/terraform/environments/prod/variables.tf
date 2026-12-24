# In CI these come from repo-level secrets and variables as TF_VAR_* (.github/workflows/terraform.yml).
# The GitHub App inputs may stay empty until the Apps exist (docs/deployment.md): Terraform
# applies without them, and the app does not start until they are set.

variable "region" {
  description = "Scaleway region."
  type        = string
  default     = "fr-par"
}

variable "project_id" {
  description = "Scaleway project UUID (CI: vars.SCW_DEFAULT_PROJECT_ID)."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.project_id))
    error_message = "project_id must be a project UUID."
  }
}

variable "bucket_admin_principals" {
  description = "Enables the reports bucket policy with these admins, e.g. [\"application_id:<terraform app>\", \"user_id:<operator>\"]. Must include the Terraform identity. Empty: no bucket policy."
  type        = list(string)
  default     = []
}

variable "conn_nightscout_app_id" {
  description = "App A's ID."
  type        = string
  default     = ""
}

variable "conn_nightscout_installation_id" {
  description = "App A's home installation ID (optional)."
  type        = string
  default     = ""
}

variable "conn_nightscout_private_key" {
  description = "App A's private key, PEM contents."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_trio_harness_app_id" {
  description = "App B's ID."
  type        = string
  default     = ""
}

variable "conn_trio_harness_installation_id" {
  description = "App B's installation ID on the harness repository."
  type        = string
  default     = ""
}

variable "conn_trio_harness_private_key" {
  description = "App B's private key, PEM contents."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_osaid_review_bot_app_id" {
  description = "App C's ID: the bot that posts comments on pull requests."
  type        = string
  default     = ""
}

variable "conn_osaid_review_bot_private_key" {
  description = "App C's private key, PEM contents."
  type        = string
  sensitive   = true
  default     = ""
}

variable "conn_nocturne_harness_installation_id" {
  description = "App B's installation ID on nightscout/nocturne-test-harness."
  type        = string
  default     = ""
}

variable "github_app_client_id" {
  description = "App A's client ID (sign-in)."
  type        = string
  default     = ""
}

variable "github_app_slug" {
  description = "App A's slug, the last part of https://github.com/apps/<slug>, for its install link."
  type        = string
  default     = "osaid-review"
}

variable "github_app_client_secret" {
  description = "App A's client secret."
  type        = string
  sensitive   = true
  default     = ""
}

variable "github_read_token" {
  description = "Optional public-read-only GitHub token (GITHUB_READ_TOKEN)."
  type        = string
  sensitive   = true
  default     = ""
}

variable "github_webhook_secret" {
  description = "What App A's webhook signs its deliveries with (GITHUB_WEBHOOK_SECRET). Empty: no webhook."
  type        = string
  sensitive   = true
  default     = ""
}

variable "claude_code_oauth_token" {
  description = "CLAUDE_CODE_OAUTH_TOKEN for Autofill. Empty: no Autofill."
  type        = string
  sensitive   = true
  default     = ""
}

variable "domain_owner_contact" {
  description = "Registrant of osaidprojects.org, as JSON (docs/deployment.md, \"The domain\"). Empty: nothing is bought."
  type        = string
  sensitive   = true
  default     = ""
}

variable "bind_custom_domain" {
  description = "Serve the app on review.osaidprojects.org. Turn on once its CNAME resolves."
  type        = bool
  default     = false
}
