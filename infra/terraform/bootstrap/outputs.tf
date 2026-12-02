output "state_bucket_name" {
  value = scaleway_object_bucket.state.name
}

output "organization_id" {
  description = "-> repo VAR: SCW_DEFAULT_ORGANIZATION_ID"
  value       = data.scaleway_account_project.this.organization_id
}

output "terraform_application_id" {
  description = "Use as \"application_id:<id>\" in TF_BUCKET_ADMIN_PRINCIPALS."
  value       = scaleway_iam_application.terraform.id
}

output "terraform_access_key" {
  description = "-> repo SECRET: TF_SCW_ACCESS_KEY"
  value       = scaleway_iam_api_key.terraform.access_key
  sensitive   = true
}

output "terraform_secret_key" {
  description = "-> repo SECRET: TF_SCW_SECRET_KEY"
  value       = scaleway_iam_api_key.terraform.secret_key
  sensitive   = true
}
