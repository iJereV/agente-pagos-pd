#!/usr/bin/env bash
# One-time bootstrap: Terraform state bucket, minimum APIs and `terraform init`.
# Safe to run again: every step checks before it creates.
#
# Usage: infra/bootstrap/bootstrap.sh <PROJECT_ID> [REGION]

set -euo pipefail

PROJECT_ID="${1:-${PROJECT_ID:-}}"
REGION="${2:-${REGION:-us-central1}}"

if [ -z "$PROJECT_ID" ]; then
  echo "usage: $0 <PROJECT_ID> [REGION]" >&2
  exit 1
fi

STATE_BUCKET="${PROJECT_ID}-tfstate"
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
TF_DIR=$(cd "${SCRIPT_DIR}/../terraform" && pwd)

step() { printf '\n==> %s\n' "$*"; }

for tool in gcloud terraform; do
  command -v "$tool" >/dev/null 2>&1 || { echo "missing required tool: $tool" >&2; exit 1; }
done

step "Project ${PROJECT_ID}"
gcloud projects describe "$PROJECT_ID" --format="value(projectId)" >/dev/null
gcloud config set project "$PROJECT_ID" >/dev/null

step "Enabling the APIs Terraform needs to start (the rest are managed in apis.tf)"
gcloud services enable \
  cloudresourcemanager.googleapis.com \
  serviceusage.googleapis.com \
  iam.googleapis.com \
  storage.googleapis.com \
  --project "$PROJECT_ID"

# The Agent Gateway's service agent reads the egress network attachment and peers DNS
# into the VPC (infra/terraform/agent_gateway.tf). Granted here, by an owner, because
# CI's projectIamAdmin condition (wif.tf) only covers the roles Terraform grants, and
# widening it forces a replacement CI refuses. IAM takes a minute or two to propagate,
# so run this before the apply that creates the gateway.
step "Agent Gateway service agent"
gcloud services enable networkservices.googleapis.com --project "$PROJECT_ID"
gcloud beta services identity create --service=networkservices.googleapis.com \
  --project "$PROJECT_ID" >/dev/null
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")
GATEWAY_AGENT="service-${PROJECT_NUMBER}@gcp-sa-agentgateway.iam.gserviceaccount.com"
for role in roles/agentgateway.serviceAgent roles/compute.networkViewer roles/dns.reader; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${GATEWAY_AGENT}" --role="$role" --condition=None >/dev/null
done
echo "${GATEWAY_AGENT}: agentgateway.serviceAgent, compute.networkViewer, dns.reader"

# Model Armor screens every query to the agent at the ingress Agent Gateway
# (infra/terraform/model_armor.tf), calling out as the Reasoning Engine service agent.
# Same projectIamAdmin limit as above, so an owner grants it. The service agent is
# created with the project's first Agent Runtime engine: on a new project, run this
# script again after the first agent deploy.
step "Reasoning Engine service agent: Model Armor"
RE_AGENT="service-${PROJECT_NUMBER}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"
re_roles_granted=true
for role in roles/modelarmor.calloutUser roles/modelarmor.user; do
  if ! gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${RE_AGENT}" --role="$role" --condition=None >/dev/null 2>&1; then
    re_roles_granted=false
  fi
done
if [ "$re_roles_granted" = true ]; then
  echo "${RE_AGENT}: modelarmor.calloutUser, modelarmor.user"
else
  echo "${RE_AGENT} could not be granted (it exists only after the first agent deploy): run this script again after it"
fi

# Creating the gateway needs compute.networkAttachments.use on the egress network
# attachment, and Google only honours it through roles/compute.networkAdmin: the same
# permission in CI's custom role is rejected. Same projectIamAdmin limit as above, so
# an owner grants it. sa-ci-deployer is created by the first apply (wif.tf): on a new
# project, run this script again after that apply.
step "CI deployer: Compute Network Admin"
CI_DEPLOYER="sa-ci-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
if gcloud iam service-accounts describe "$CI_DEPLOYER" --project "$PROJECT_ID" >/dev/null 2>&1; then
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${CI_DEPLOYER}" --role=roles/compute.networkAdmin \
    --condition=None >/dev/null
  echo "${CI_DEPLOYER}: compute.networkAdmin"
else
  echo "${CI_DEPLOYER} does not exist yet: run this script again after the first apply"
fi

# mcp-shop screens every receipt image with Model Armor before Gemini reads it
# (infra/terraform/model_armor.tf, template shop-receipts). Same projectIamAdmin limit as
# above, so an owner grants it. sa-mcp-shop is created by the first apply
# (service_accounts.tf): on a new project, run this script again after that apply.
step "mcp-shop: Model Armor user"
MCP_SHOP="sa-mcp-shop@${PROJECT_ID}.iam.gserviceaccount.com"
if gcloud iam service-accounts describe "$MCP_SHOP" --project "$PROJECT_ID" >/dev/null 2>&1; then
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${MCP_SHOP}" --role=roles/modelarmor.user \
    --condition=None >/dev/null
  echo "${MCP_SHOP}: modelarmor.user"
else
  echo "${MCP_SHOP} does not exist yet: run this script again after the first apply"
fi

step "Terraform state bucket gs://${STATE_BUCKET}"
if gcloud storage buckets describe "gs://${STATE_BUCKET}" --project "$PROJECT_ID" >/dev/null 2>&1; then
  echo "already exists"
else
  gcloud storage buckets create "gs://${STATE_BUCKET}" \
    --project "$PROJECT_ID" \
    --location "$REGION" \
    --uniform-bucket-level-access \
    --public-access-prevention
fi
gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning >/dev/null
echo "versioning on"

step "Application Default Credentials quota project"
if gcloud auth application-default print-access-token >/dev/null 2>&1; then
  gcloud auth application-default set-quota-project "$PROJECT_ID" >/dev/null 2>&1 || true
  echo "ok"
else
  echo "no ADC found: run 'gcloud auth application-default login' before terraform plan/apply"
fi

step "terraform init"
(cd "$TF_DIR" && terraform init -input=false -reconfigure -backend-config="bucket=${STATE_BUCKET}")

step "Done"
cat <<EOF
Next:
  cd infra/terraform
  cp terraform.tfvars.example terraform.tfvars   # then edit it
  terraform apply
See SETUP.md for the full sequence.
EOF
