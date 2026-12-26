# Agent Registry: catalogue of the destinations the agents may reach.
#
# The registry enforces nothing by itself. The Agent Gateway (agent_gateway.tf) looks
# the destination up here before routing a call and evaluates its access policy, so
# mcp-shop must be registered before any policy can name it.
#
# Regional, in the same location as the gateway: regional entries take precedence
# over global ones when the gateway resolves a target.
#
# A manually registered MCP server is not introspected, so its tools come from
# services/mcp-shop/toolspec.json, which is generated from the server and kept
# in sync by a test in mcp-shop.
resource "google_agent_registry_service" "mcp_shop" {
  location     = var.region
  service_id   = "mcp-shop"
  display_name = "mcp-shop"
  description  = "Shop domain tools: prepaid balance, orders and transfer receipt verification."

  # The URL the agent calls (output mcp_shop_url), which the gateway matches to
  # this entry.
  interfaces {
    url              = "${local.run_url["mcp-shop"]}/mcp"
    protocol_binding = "JSONRPC"
  }

  mcp_server_spec {
    type    = "TOOL_SPEC"
    content = file("${path.module}/../../services/mcp-shop/toolspec.json")
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}
