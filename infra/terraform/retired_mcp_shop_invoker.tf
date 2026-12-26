# run.invoker on mcp-shop for the agent's Agent Identity is retired: mcp-shop takes
# only internal traffic with its invoker IAM check disabled, and the Agent Gateway
# authorizes the agent instead (agent_gateway.tf). CI refuses plans that delete
# anything (.github/scripts/terraform-apply-safe.sh), so this block makes Terraform
# forget the binding without deleting it.
#
# The binding stays on mcp-shop, unused, until it is removed by hand: see "Agent
# Gateway cutover" in docs/ci-cd.md.
#
# Safe to delete this file once every state that had the binding has been applied.

removed {
  from = google_cloud_run_v2_service_iam_binding.mcp_shop_invoker

  lifecycle {
    destroy = false
  }
}
