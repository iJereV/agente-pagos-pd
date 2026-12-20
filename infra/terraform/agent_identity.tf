# The shop agent runs on Agent Runtime as its Agent Identity: a per-engine principal
# issued by the platform (no service account, no key). agent/deploy.py creates the
# engine with identity_type AGENT_IDENTITY; var.agent_resource_name names it.
#
# Without an organization the principal is
#   principal://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/resources/aiplatform/<engine>
# where <engine> is projects/<PROJECT_NUMBER>/locations/<region>/reasoningEngines/<id>.
#
# Model calls, sessions, logs, traces and metrics need no grant here: the platform
# gives every agent identity in the project roles/aiplatform.agentDefaultAccess and
# roles/aiplatform.agentContextEditor. Do not grant project roles such as
# roles/aiplatform.user to an agent identity: they would let it manage other agents.
#
# A new engine is a new principal. Its grants appear on the apply that sets
# agent_resource_name to it, a few seconds after the engine itself was created.

locals {
  project_number = data.google_project.this.number

  # Agent Runtime names engines by project number; accept the project id too.
  agent_engine = replace(
    var.agent_resource_name,
    "projects/${var.project_id}/",
    "projects/${local.project_number}/",
  )

  agent_principal = "principal://agents.global.proj-${local.project_number}.system.id.goog/resources/aiplatform/${local.agent_engine}"
}

# Only the agent may invoke mcp-shop. Authoritative for run.invoker on mcp-shop, so
# pointing agent_resource_name at a new engine swaps the member in place (an
# iam_member would be replaced, which CI refuses) and drops any other invoker.
resource "google_cloud_run_v2_service_iam_binding" "mcp_shop_invoker" {
  count = var.agent_resource_name == "" ? 0 : 1

  name     = google_cloud_run_v2_service.this["mcp-shop"].name
  location = var.region
  role     = "roles/run.invoker"
  members  = [local.agent_principal]
}
