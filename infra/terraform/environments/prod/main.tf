module "service" {
  source = "../../modules/service"

  name       = "osaid-review-prod"
  region     = var.region
  project_id = var.project_id

  # No custom domain yet: the app serves on the container's *.functions.fnc address
  # (container_url output). To add one: set domain, merge, point its CNAME at the
  # container_domain_name output, then set bind_custom_domain = true in a second PR.
  domain             = ""
  bind_custom_domain = false

  reports_bucket_name     = "osaid-review-reports-prod"
  bucket_admin_principals = var.bucket_admin_principals

  conn_nightscout_app_id            = var.conn_nightscout_app_id
  conn_nightscout_installation_id   = var.conn_nightscout_installation_id
  conn_nightscout_private_key       = var.conn_nightscout_private_key
  conn_trio_harness_app_id          = var.conn_trio_harness_app_id
  conn_trio_harness_installation_id = var.conn_trio_harness_installation_id
  conn_trio_harness_private_key     = var.conn_trio_harness_private_key
  github_app_client_id              = var.github_app_client_id
  github_app_client_secret          = var.github_app_client_secret
  github_app_slug                   = var.github_app_slug
  github_read_token                 = var.github_read_token

  claude_code_oauth_token = var.claude_code_oauth_token
}
