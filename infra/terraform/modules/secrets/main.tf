# Secret Manager holds every secret env value. The container receives the same values as
# secret_environment_variables; the manage job references these secrets directly.

resource "scaleway_secret" "this" {
  for_each    = toset(var.names)
  name        = each.key
  path        = var.path
  description = "${var.path} ${each.key}"
  project_id  = var.project_id
  region      = var.region
}

resource "scaleway_secret_version" "this" {
  for_each    = toset(var.names)
  secret_id   = scaleway_secret.this[each.key].id
  description = "Managed by Terraform"
  data        = var.values[each.key]
  region      = var.region
}
