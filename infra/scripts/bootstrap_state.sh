#!/usr/bin/env bash
# Apply infra/terraform/bootstrap (state bucket + the CI Terraform identity) and load
# the results into the repo's GitHub Actions secrets and variables.
#
# Usage, with an operator's own admin key (never the CI key this creates):
#   export SCW_ACCESS_KEY=... SCW_SECRET_KEY=... TF_VAR_project_id=<project uuid>
#   infra/scripts/bootstrap_state.sh first-run   # once: bucket does not exist yet
#   infra/scripts/bootstrap_state.sh apply       # later: rotate the key, change policy
#
# first-run applies with local state, then migrates that state into the bucket it just
# created; rerunning it is safe. Object Storage looks buckets up in the key's preferred project,
# so the backend is given ACCESS_KEY@PROJECT_ID, which names the project whatever the key prefers.
#
# Requires: terraform, gh (authenticated, admin on the repo).
set -euo pipefail

MODE="${1:?first-run|apply}"
case "$MODE" in first-run|apply) ;; *) echo "unknown mode: $MODE" >&2; exit 1 ;; esac
: "${SCW_ACCESS_KEY:?}" "${SCW_SECRET_KEY:?}" "${TF_VAR_project_id:?}"

TERRAFORM="${TERRAFORM:-terraform}"
cd "$(dirname "$0")/../terraform/bootstrap"

export SCW_DEFAULT_PROJECT_ID="$TF_VAR_project_id"
export SCW_DEFAULT_REGION=fr-par SCW_DEFAULT_ZONE=fr-par-1
# The S3 backend reads AWS_* (same key pair, aimed at this project).
export AWS_ACCESS_KEY_ID="$SCW_ACCESS_KEY@$TF_VAR_project_id" AWS_SECRET_ACCESS_KEY="$SCW_SECRET_KEY"

if [[ "$MODE" == "first-run" ]]; then
  # *_override.tf replaces the s3 backend with local state until the bucket exists.
  printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf
  "$TERRAFORM" init -input=false -reconfigure
  "$TERRAFORM" apply -input=false
  rm backend_override.tf
  "$TERRAFORM" init -input=false -migrate-state -force-copy
  rm -f terraform.tfstate terraform.tfstate.backup
else
  "$TERRAFORM" init -input=false
  "$TERRAFORM" apply -input=false
fi

# Straight from state into GitHub, never printed.
"$TERRAFORM" output -raw terraform_access_key | gh secret set TF_SCW_ACCESS_KEY
"$TERRAFORM" output -raw terraform_secret_key | gh secret set TF_SCW_SECRET_KEY
gh variable set SCW_DEFAULT_ORGANIZATION_ID --body "$("$TERRAFORM" output -raw organization_id)"
gh variable set SCW_DEFAULT_PROJECT_ID --body "$TF_VAR_project_id"

echo "done. Terraform application: $("$TERRAFORM" output -raw terraform_application_id)"
