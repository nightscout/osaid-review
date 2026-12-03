# State lives in the bucket infra/terraform/bootstrap creates (docs/deployment.md). It holds
# every secret the stack has: keep it private.
terraform {
  backend "s3" {
    bucket = "osaid-review-tfstate"
    key    = "prod/terraform.tfstate"
    region = "fr-par"

    endpoints = {
      s3 = "https://s3.fr-par.scw.cloud"
    }

    skip_credentials_validation = true
    skip_region_validation      = true
    skip_requesting_account_id  = true
    skip_metadata_api_check     = true
    skip_s3_checksum            = true

    use_lockfile = true
  }
}
