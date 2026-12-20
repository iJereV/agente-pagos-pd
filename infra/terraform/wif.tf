# GitHub Actions deploys through Workload Identity Federation: no JSON keys.
# Only workflows from one repository, running on one branch, can impersonate
# sa-ci-deployer.

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  description               = "OIDC identities issued by GitHub Actions."

  depends_on = [google_project_service.this]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github-oidc"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }

  # Tokens from any other repository or branch are rejected at the STS exchange.
  attribute_condition = "assertion.repository == \"${var.github_repository}\" && assertion.ref == \"refs/heads/${var.github_branch}\""

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "ci_deployer_wif" {
  service_account_id = google_service_account.this["sa-ci-deployer"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository/${var.github_repository}"
}

# --- Deployer permissions --------------------------------------------------------
# CI runs `terraform apply` over this whole stack, so it must manage the
# resources here, but it must not read data or secret values. Predefined admin
# roles for Secret Manager, Firestore, Storage and Pub/Sub include data access,
# so those are covered by a custom role with metadata-only permissions.

resource "google_project_iam_custom_role" "ci_infra_manager" {
  role_id     = local.ci_infra_manager_role_id
  title       = "CI infrastructure manager"
  description = "Manage secrets, Firestore databases, buckets, topics and subscriptions without reading their data."

  permissions = [
    # Secret Manager: containers and IAM, never versions.
    "secretmanager.locations.get",
    "secretmanager.locations.list",
    "secretmanager.secrets.create",
    "secretmanager.secrets.delete",
    "secretmanager.secrets.get",
    "secretmanager.secrets.getIamPolicy",
    "secretmanager.secrets.list",
    "secretmanager.secrets.setIamPolicy",
    "secretmanager.secrets.update",
    # Firestore: databases and indexes, never documents.
    "datastore.databases.create",
    "datastore.databases.delete",
    "datastore.databases.get",
    "datastore.databases.getMetadata",
    "datastore.databases.list",
    "datastore.databases.update",
    "datastore.indexes.create",
    "datastore.indexes.delete",
    "datastore.indexes.get",
    "datastore.indexes.list",
    "datastore.indexes.update",
    # Cloud Storage: buckets, never objects.
    "storage.buckets.create",
    "storage.buckets.delete",
    "storage.buckets.get",
    "storage.buckets.getIamPolicy",
    "storage.buckets.list",
    "storage.buckets.setIamPolicy",
    "storage.buckets.update",
    # Pub/Sub: topics and subscriptions, never publish or consume.
    "pubsub.subscriptions.create",
    "pubsub.subscriptions.delete",
    "pubsub.subscriptions.get",
    "pubsub.subscriptions.getIamPolicy",
    "pubsub.subscriptions.list",
    "pubsub.subscriptions.setIamPolicy",
    "pubsub.subscriptions.update",
    "pubsub.topics.attachSubscription",
    "pubsub.topics.create",
    "pubsub.topics.delete",
    "pubsub.topics.get",
    "pubsub.topics.getIamPolicy",
    "pubsub.topics.list",
    "pubsub.topics.setIamPolicy",
    "pubsub.topics.update",
    # Agent Registry: register services such as mcp-shop. Kept here instead of
    # granting roles/agentregistry.editor, because a new predefined role changes
    # the projectIamAdmin condition below and forces a replacement CI refuses.
    "agentregistry.mcpServers.get",
    "agentregistry.operations.get",
    "agentregistry.services.create",
    "agentregistry.services.delete",
    "agentregistry.services.get",
    "agentregistry.services.list",
    "agentregistry.services.update",
    # Identity Platform: configuration, never users. getSecret lets Terraform
    # refresh the Google provider config, whose client secret CI already holds.
    "firebaseauth.configs.create",
    "firebaseauth.configs.get",
    "firebaseauth.configs.getSecret",
    "firebaseauth.configs.update",
  ]

  depends_on = [google_project_service.this]
}

locals {
  ci_infra_manager_role_id = "ciInfraManager"

  deployer_project_roles = toset([
    "roles/aiplatform.user",                # deploy and update the agent on Agent Runtime
    "roles/artifactregistry.admin",         # manage the repository and push images
    "roles/browser",                        # read project metadata
    "roles/iam.roleAdmin",                  # manage the custom role above
    "roles/iam.serviceAccountAdmin",        # manage service accounts and their IAM
    "roles/iam.workloadIdentityPoolAdmin",  # manage this pool
    "roles/run.admin",                      # deploy Cloud Run services
    "roles/serviceusage.apiKeysAdmin",      # manage the link-web browser key
    "roles/serviceusage.serviceUsageAdmin", # enable APIs
    # Built from static values so for_each keys are known at plan time.
    "projects/${var.project_id}/roles/${local.ci_infra_manager_role_id}",
  ])

  # Project-level roles this configuration grants. CI may add or remove these
  # and nothing else (see the condition on projectIamAdmin below).
  grantable_project_roles = setunion(
    local.deployer_project_roles,
    ["roles/datastore.user"],
    # Telemetry roles of the retired sa-agent. Nothing grants them any more, but the
    # condition below cannot change in place (CI would have to replace the binding,
    # which terraform-apply-safe.sh refuses), so they stay listed.
    ["roles/cloudtrace.agent", "roles/logging.logWriter", "roles/monitoring.metricWriter"],
  )
}

resource "google_project_iam_member" "ci_deployer" {
  for_each = local.deployer_project_roles

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${local.sa["sa-ci-deployer"]}"

  depends_on = [google_project_iam_custom_role.ci_infra_manager]
}

# Project IAM is managed by Terraform, so CI needs projectIamAdmin. The condition
# limits which roles it can grant or revoke; it cannot grant Owner/Editor or
# widen this binding itself.
resource "google_project_iam_member" "ci_deployer_iam_admin" {
  project = var.project_id
  role    = "roles/resourcemanager.projectIamAdmin"
  member  = "serviceAccount:${local.sa["sa-ci-deployer"]}"

  condition {
    title       = "only-managed-roles"
    description = "Grant or revoke only the project roles managed by this configuration."
    # IAM conditions allow at most 10 elements per hasOnly() list, so the roles
    # are split into chunks. Each change touches one role, so OR-ing is enough.
    expression = join(" || ", [
      for chunk in chunklist(sort(tolist(local.grantable_project_roles)), 10) :
      "api.getAttribute('iam.googleapis.com/modifiedGrantsByRole', []).hasOnly([${join(", ", [for role in chunk : "'${role}'"])}])"
    ])
  }
}

# Act as the runtime accounts (deploy Cloud Run) and as the Pub/Sub
# push identity (create push subscriptions with OIDC tokens).
resource "google_service_account_iam_member" "ci_deployer_acts_as" {
  for_each = toset(concat(local.runtime_service_accounts, ["sa-pubsub-push"]))

  service_account_id = google_service_account.this[each.value].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.sa["sa-ci-deployer"]}"
}

# Terraform state and agent staging: object access on these two buckets only.
resource "google_storage_bucket_iam_member" "ci_deployer_tfstate" {
  bucket = coalesce(var.tfstate_bucket, "${var.project_id}-tfstate")
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${local.sa["sa-ci-deployer"]}"
}

resource "google_storage_bucket_iam_member" "ci_deployer_agent_staging" {
  bucket = google_storage_bucket.agent_staging.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${local.sa["sa-ci-deployer"]}"
}
