provider "scaleway" {
  # Credentials and defaults come from the environment:
  #   SCW_ACCESS_KEY, SCW_SECRET_KEY, SCW_DEFAULT_ORGANIZATION_ID,
  #   SCW_DEFAULT_REGION, SCW_DEFAULT_ZONE.
  # The S3 backend reads AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (same key pair).
}
