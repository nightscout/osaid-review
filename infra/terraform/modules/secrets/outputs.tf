output "secret_ids" {
  description = "Secret IDs keyed by env var name. Available only once every secret has a version: the manage job reads \"latest\" when it is created."
  value       = { for name, s in scaleway_secret.this : name => s.id }
  depends_on  = [scaleway_secret_version.this]
}
