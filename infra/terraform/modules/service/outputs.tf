output "project_id" {
  value = var.project_id
}

output "organization_id" {
  value = local.organization_id
}

output "region" {
  value = var.region
}

output "ci_access_key" {
  value     = module.ci_iam.access_key
  sensitive = true
}

output "ci_secret_key" {
  value     = module.ci_iam.secret_key
  sensitive = true
}

output "runtime_application_id" {
  value = module.runtime_iam.application_id
}

output "container_id" {
  value = module.container.container_id
}

output "container_domain_name" {
  value = module.container.domain_name
}

output "container_url" {
  value = module.container.url
}

output "custom_domain_url" {
  value = module.container.custom_domain_url
}

output "public_url" {
  value = var.bind_custom_domain ? module.container.custom_domain_url : module.container.url
}

output "registry_endpoint" {
  value = module.container.registry_endpoint
}

output "manage_job_definition_id" {
  value = module.manage_job.job_definition_id
}

output "housekeeping_job_definition_id" {
  value = module.housekeeping_job.job_definition_id
}

output "reports_bucket_name" {
  value = module.reports_bucket.name
}

output "database_endpoint" {
  value = module.database.endpoint
}

output "metrics_source_url" {
  description = "The Cockpit data source of the app's metrics (Prometheus query API), empty when metrics are off."
  value       = var.metrics_enabled ? scaleway_cockpit_source.metrics[0].url : ""
}
