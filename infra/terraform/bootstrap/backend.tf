# This root creates the bucket it stores its own state in. The first run uses local state and
# then migrates it here (infra/scripts/bootstrap_state.sh first-run).
terraform {
  backend "s3" {
    bucket = "osaid-review-tfstate"
    key    = "bootstrap/terraform.tfstate"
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
