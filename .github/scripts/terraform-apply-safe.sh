#!/usr/bin/env bash
# Plans and applies Terraform, refusing any plan that deletes or replaces a
# resource. Cloud Run services and other stateful resources must only ever be
# updated in place; a destroy needs a human running Terraform by hand.
#
# Usage (from infra/terraform): terraform-apply-safe.sh [extra terraform plan args...]
set -euo pipefail

terraform plan -input=false -out=tfplan "$@"

deletes="$(terraform show -json tfplan |
  jq -r '.resource_changes[]? | select(.change.actions | index("delete")) | .address')"

if [ -n "$deletes" ]; then
  echo "::error::The plan deletes or replaces resources; refusing to apply."
  printf '%s\n' "$deletes"
  exit 1
fi

terraform apply -input=false tfplan
