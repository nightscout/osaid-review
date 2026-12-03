###############################################################################
# After the first apply (and whenever these change), run
# infra/scripts/sync_github_secrets.sh to copy them into the GitHub "prod" environment.
###############################################################################

output "project_id" {
  description = "Scaleway project UUID (repo VAR SCW_DEFAULT_PROJECT_ID, set by bootstrap_state.sh)."
  value       = module.service.project_id
}

output "organization_id" {
  description = "Scaleway org UUID (repo VAR SCW_DEFAULT_ORGANIZATION_ID, set by bootstrap_state.sh)."
  value       = module.service.organization_id
}

output "region" {
  description = "-> GitHub env VAR: SCW_DEFAULT_REGION"
  value       = module.service.region
}

output "ci_access_key" {
  description = "-> GitHub env SECRET: SCW_ACCESS_KEY"
  value       = module.service.ci_access_key
  sensitive   = true
}

output "ci_secret_key" {
  description = "-> GitHub env SECRET: SCW_SECRET_KEY"
  value       = module.service.ci_secret_key
  sensitive   = true
}

output "container_id" {
  description = "-> GitHub env VAR: SCW_CONTAINER_ID"
  value       = module.service.container_id
}

output "container_url" {
  description = "The container's own address; the deploy smoke-tests it. -> GitHub env VAR: SCW_CONTAINER_URL"
  value       = module.service.container_url
}

output "registry_endpoint" {
  description = "Registry push endpoint (rg.fr-par.scw.cloud/<ns>). -> GitHub env VAR: SCW_REGISTRY_ENDPOINT"
  value       = module.service.registry_endpoint
}

output "manage_job_definition_id" {
  description = "The job that migrates (region/uuid). -> GitHub env VAR: SCW_JOB_DEFINITION_ID"
  value       = module.service.manage_job_definition_id
}

output "housekeeping_job_definition_id" {
  description = "The job that runs manage.py housekeeping every 6 hours (region/uuid). -> GitHub env VAR: SCW_HOUSEKEEPING_JOB_DEFINITION_ID"
  value       = module.service.housekeeping_job_definition_id
}

output "public_url" {
  description = "Where people open the app; App A's callback URL is <public_url>/accounts/github/login/callback/."
  value       = module.service.public_url
}

output "container_domain_name" {
  description = "CNAME target for a custom domain."
  value       = module.service.container_domain_name
}

output "reports_bucket_name" {
  value = module.service.reports_bucket_name
}

output "database_endpoint" {
  description = "Serverless SQL endpoint (no credentials)."
  value       = module.service.database_endpoint
}

output "runtime_application_id" {
  description = "IAM application the app and the manage job run as (also the database user)."
  value       = module.service.runtime_application_id
}

output "custom_domain_url" {
  description = "The app's own name, once bind_custom_domain is on. App A lists its callback too."
  value       = "https://${local.app_host}"
}

output "domain_registered" {
  description = "Whether osaidprojects.org is bought (TF_DOMAIN_OWNER_CONTACT is set)."
  value       = local.register_domain
}

output "metrics_source_url" {
  description = "The Cockpit data source of the app's Prometheus metrics."
  value       = module.service.metrics_source_url
}
