# Serverless SQL Database (PostgreSQL). Authentication is IAM: user = application ID,
# password = that application's API secret key.

resource "scaleway_sdb_sql_database" "this" {
  name       = var.name
  project_id = var.project_id
  region     = var.region
  min_cpu    = var.min_cpu
  max_cpu    = var.max_cpu
}

locals {
  database_url = format(
    "postgres://%s:%s@%s",
    var.application_id,
    var.secret_key,
    trimprefix(scaleway_sdb_sql_database.this.endpoint, "postgres://"),
  )
}
