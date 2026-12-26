# sa-agent, the service account the agent used to run as, is retired: the agent runs
# as its Agent Identity (agent_identity.tf). CI refuses plans that delete anything
# (.github/scripts/terraform-apply-safe.sh), so these blocks make Terraform forget
# sa-agent and its grants without deleting them. A `removed` block cannot name one
# for_each instance, so those are first moved to a standalone address.
#
# The objects stay in GCP until they are deleted by hand: see "Agent Identity
# cutover" in docs/ci-cd.md. sa-agent's run.invoker on mcp-shop needs no cleanup: the
# authoritative binding that replaced it dropped it (since retired as well, see
# retired_mcp_shop_invoker.tf).
#
# Safe to delete this file once every state that had sa-agent has been applied.

moved {
  from = google_service_account.this["sa-agent"]
  to   = google_service_account.retired_sa_agent
}

removed {
  from = google_service_account.retired_sa_agent

  lifecycle {
    destroy = false
  }
}

moved {
  from = google_project_iam_member.vertex_user["sa-agent"]
  to   = google_project_iam_member.retired_sa_agent_vertex_user
}

removed {
  from = google_project_iam_member.retired_sa_agent_vertex_user

  lifecycle {
    destroy = false
  }
}

moved {
  from = google_service_account_iam_member.ci_deployer_acts_as["sa-agent"]
  to   = google_service_account_iam_member.retired_ci_deployer_acts_as_sa_agent
}

removed {
  from = google_service_account_iam_member.retired_ci_deployer_acts_as_sa_agent

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_project_iam_member.agent_telemetry

  lifecycle {
    destroy = false
  }
}

removed {
  from = google_cloud_run_v2_service_iam_member.agent_invokes_mcp_shop

  lifecycle {
    destroy = false
  }
}
