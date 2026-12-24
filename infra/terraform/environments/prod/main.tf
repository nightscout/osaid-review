module "service" {
  source = "../../modules/service"

  name       = "osaid-review-prod"
  region     = var.region
  project_id = var.project_id

  # review.osaidprojects.org (domain.tf). It is in ALLOWED_HOSTS from the start; the
  # container answers on it once bind_custom_domain is on (TF_BIND_CUSTOM_DOMAIN), after its
  # CNAME resolves. The *.functions.fnc address keeps working either way.
  domain             = local.app_host
  bind_custom_domain = var.bind_custom_domain

  reports_bucket_name     = "osaid-review-reports-prod"
  bucket_admin_principals = var.bucket_admin_principals

  conn_nightscout_app_id                = var.conn_nightscout_app_id
  conn_nightscout_installation_id       = var.conn_nightscout_installation_id
  conn_nightscout_private_key           = var.conn_nightscout_private_key
  conn_trio_harness_app_id              = var.conn_trio_harness_app_id
  conn_trio_harness_installation_id     = var.conn_trio_harness_installation_id
  conn_trio_harness_private_key         = var.conn_trio_harness_private_key
  conn_nocturne_harness_installation_id = var.conn_nocturne_harness_installation_id
  conn_osaid_review_bot_app_id          = var.conn_osaid_review_bot_app_id
  conn_osaid_review_bot_private_key     = var.conn_osaid_review_bot_private_key
  github_app_client_id                  = var.github_app_client_id
  github_app_client_secret              = var.github_app_client_secret
  github_app_slug                       = var.github_app_slug
  github_read_token                     = var.github_read_token
  github_webhook_secret                 = var.github_webhook_secret

  claude_code_oauth_token = var.claude_code_oauth_token
}
