resource "scaleway_iam_application" "this" {
  organization_id = var.organization_id
  name            = var.name
  description     = var.description
}

resource "scaleway_iam_policy" "this" {
  organization_id = var.organization_id
  name            = var.name
  description     = var.description
  application_id  = scaleway_iam_application.this.id

  dynamic "rule" {
    for_each = var.rules
    content {
      project_ids          = rule.value.project_ids
      organization_id      = rule.value.organization_id
      permission_set_names = rule.value.permission_set_names
    }
  }
}

resource "scaleway_iam_api_key" "this" {
  application_id     = scaleway_iam_application.this.id
  description        = var.description
  default_project_id = var.default_project_id
  expires_at         = null
}
