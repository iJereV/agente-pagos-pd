# Alert on Agent Gateway policy denials. A denied call never reaches its destination,
# and the agent only tells the customer the action is not possible (`not_allowed`), so
# without this a broken or too strict rule in the access policy (agent_gateway.tf)
# would go unnoticed.

resource "google_logging_metric" "agent_gateway_denials" {
  name        = "agent_gateway_denials"
  description = "Agent Gateway requests whose access policy decision was not ALLOWED."
  # The existence check keeps out entries without a policy decision.
  filter = join(" AND ", [
    "log_id(\"networkservices.googleapis.com/gateway_requests\")",
    "jsonPayload.authzPolicyInfo.result:*",
    "jsonPayload.authzPolicyInfo.result!=\"ALLOWED\"",
  ])

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"
  }

  # CI creates these with the custom role, which gains the permissions in the same apply.
  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

resource "google_monitoring_alert_policy" "agent_gateway_denials" {
  display_name = "Agent Gateway policy denial"
  combiner     = "OR"

  conditions {
    display_name = "Any request denied by the access policy"

    condition_threshold {
      # Monitoring requires a resource type; the metric keeps the gateway log's own.
      filter = join(" AND ", [
        "metric.type=\"logging.googleapis.com/user/${google_logging_metric.agent_gateway_denials.name}\"",
        "resource.type=\"networkservices.googleapis.com/Gateway\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_DELTA"
        cross_series_reducer = "REDUCE_SUM"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "1800s"
  }

  # Empty by default: the incident still shows in Cloud Monitoring > Alerting.
  notification_channels = var.alert_notification_channels

  documentation {
    mime_type = "text/markdown"
    content   = <<-EOT
      The Agent Gateway `${local.agent_gateway_name}` denied at least one request of the
      shop agent. The customer was told the action is not possible (`not_allowed`).

      Find the call in Cloud Logging, log `networkservices.googleapis.com/gateway_requests`,
      field `jsonPayload.authzPolicyInfo` (its `result` and the matched policy). Ignore the
      IAP audit logs: they show `granted` even for a denied call.

      A denial of a call the agent should make means the access policy in
      `infra/terraform/agent_gateway.tf` is missing an allow rule; anything else may be an
      attempt to make the agent call something it must not.
    EOT
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}
