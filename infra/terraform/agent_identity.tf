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
# The agent holds no grant on mcp-shop either: it reaches mcp-shop through the Agent
# Gateway, whose access policy names every agent identity of the project
# (agent_gateway.tf), so a new engine needs no Terraform change to call it.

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
