output "id" {
  value = scaleway_sdb_sql_database.this.id
}

output "endpoint" {
  description = "Connection endpoint without credentials."
  value       = scaleway_sdb_sql_database.this.endpoint
}

output "database_url" {
  description = "DATABASE_URL for Django (includes credentials)."
  value       = local.database_url
  sensitive   = true
}
