# Run reports (runs/results.py saves reports/<run id>/report.html through Django's default
# storage). Private: the app reads them with its own key and serves them through a gated view;
# nothing is ever served from the bucket to a browser, so no CORS and no public access.
# Versioning off, so a deleted report is gone.

resource "scaleway_object_bucket" "this" {
  name       = var.name
  project_id = var.project_id
  region     = var.region

  versioning {
    enabled = false
  }

  lifecycle_rule {
    id                                     = "abort-incomplete-multipart"
    enabled                                = true
    abort_incomplete_multipart_upload_days = 1
  }
}

# Optional: once a bucket policy exists, only listed principals can reach the bucket (console
# users included). Leave admin_principals empty to skip it.
resource "scaleway_object_bucket_policy" "this" {
  count      = length(var.admin_principals) > 0 ? 1 : 0
  bucket     = scaleway_object_bucket.this.id
  project_id = var.project_id
  region     = var.region

  policy = jsonencode({
    Version = "2023-04-17"
    Id      = "${var.name}-policy"
    Statement = [
      {
        Sid       = "RuntimeObjects"
        Effect    = "Allow"
        Principal = { SCW = "application_id:${var.runtime_application_id}" }
        Action    = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
        Resource  = [var.name, "${var.name}/*"]
      },
      {
        Sid       = "Admins"
        Effect    = "Allow"
        Principal = { SCW = var.admin_principals }
        Action    = ["s3:*"]
        Resource  = [var.name, "${var.name}/*"]
      },
    ]
  })
}
