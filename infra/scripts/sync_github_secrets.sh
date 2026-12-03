#!/usr/bin/env bash
# Copy the prod root's outputs into the GitHub Actions environment "prod" that deploy.yml runs
# in: the deploy identity's key, and the IDs it deploys to. Creates the environment if it does
# not exist yet, limited to the main branch. The project and organisation IDs are repo
# variables (bootstrap_state.sh), not repeated here.
#
# Usage, after the first apply and whenever these outputs change, with a key that can read the
# state bucket (an admin's own, as for bootstrap_state.sh):
#   export SCW_ACCESS_KEY=... SCW_SECRET_KEY=...
#   infra/scripts/sync_github_secrets.sh
#
# Outputs go straight from state into GitHub; nothing is written to disk or printed.
#
# Requires: terraform, gh (authenticated, admin on the repo), jq.
set -euo pipefail

ENV_NAME=prod
PROJECT_ID=92a8ba00-9e4d-4262-9e69-425548f23cda
: "${SCW_ACCESS_KEY:?}" "${SCW_SECRET_KEY:?}"
# The S3 backend reads AWS_*. ACCESS_KEY@PROJECT_ID: the state bucket is looked up in this
# project, whatever project the key prefers.
export AWS_ACCESS_KEY_ID="$SCW_ACCESS_KEY@$PROJECT_ID" AWS_SECRET_ACCESS_KEY="$SCW_SECRET_KEY"
TERRAFORM="${TERRAFORM:-terraform}"
cd "$(dirname "$0")/../terraform/environments/prod"
"$TERRAFORM" init -input=false >/dev/null
OUTPUTS="$("$TERRAFORM" output -json)"
val() { jq -r ".${1}.value" <<< "$OUTPUTS"; }

REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
# Deployments to prod only from main (deploy.yml and terraform.yml check this too)
gh api --method PUT "repos/$REPO/environments/$ENV_NAME" --input - >/dev/null <<JSON
{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
if ! gh api "repos/$REPO/environments/$ENV_NAME/deployment-branch-policies" \
    --jq '.branch_policies[].name' | grep -qx main; then
  gh api --method POST "repos/$REPO/environments/$ENV_NAME/deployment-branch-policies" \
    -f name=main -f type=branch >/dev/null
fi

set_secret() {
  local name="$1" value="$2"
  if [[ -z "$value" || "$value" == "null" ]]; then
    echo "skip secret $name (empty)" >&2
    return
  fi
  gh secret set "$name" --env "$ENV_NAME" --body "$value"
  echo "secret $name set"
}

set_var() {
  local name="$1" value="$2"
  if [[ -z "$value" || "$value" == "null" ]]; then
    echo "skip var $name (empty)" >&2
    return
  fi
  gh variable set "$name" --env "$ENV_NAME" --body "$value"
  echo "var $name=$value"
}

set_secret SCW_ACCESS_KEY "$(val ci_access_key)"
set_secret SCW_SECRET_KEY "$(val ci_secret_key)"

set_var SCW_DEFAULT_REGION    "$(val region)"
set_var SCW_CONTAINER_ID      "$(val container_id)"
set_var SCW_CONTAINER_URL     "$(val container_url)"
set_var SCW_REGISTRY_ENDPOINT "$(val registry_endpoint)"
set_var SCW_JOB_DEFINITION_ID "$(val manage_job_definition_id)"
set_var SCW_HOUSEKEEPING_JOB_DEFINITION_ID "$(val housekeeping_job_definition_id)"

echo "done. The app: $(val public_url)"
