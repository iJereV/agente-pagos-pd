# Agent Gateway: the shop agent's egress. Agent Runtime sends every outbound call of
# the agent (agent/deploy.py attaches the engine to this gateway) through it, and the
# gateway asks IAP to authorize each call against the IAM Unified Access Policy below
# before forwarding it.
#
# The gateway terminates TLS and opens a new connection, so the agent's workload
# certificate never reaches mcp-shop and Cloud Run IAM cannot authenticate the agent.
# mcp-shop therefore takes only internal traffic with its invoker IAM check disabled
# (cloud_run.tf), and authorization moves here:
#
#   agent ──▶ Agent Gateway ── authz extension (IAP) ── access policy rules
#                 │
#                 └─▶ network attachment ─▶ VPC agent-egress ─▶ PSC endpoint (all-apis)
#                                                               ─▶ mcp-shop (internal)
#
# The gateway resolves mcp-shop's exact host through DNS peering into the VPC, where a
# private zone points it at the PSC endpoint for Google APIs. Traffic through that
# endpoint counts as internal for Cloud Run ingress. Customer identity is unchanged:
# mcp-shop still verifies X-Turn-Token on every call.
#
# The gateway's service agent (service-<PROJECT_NUMBER>@gcp-sa-agentgateway) and its
# project roles are created by infra/bootstrap/bootstrap.sh, not here: granting them
# would widen the CI deployer's projectIamAdmin condition (wif.tf), which forces a
# replacement CI refuses.

locals {
  agent_gateway_name = "shop-egress"

  # Exact host of mcp-shop's deterministic URL. The private zone and the gateway's DNS
  # peering cover this one name, not all of run.app.
  mcp_shop_host = trimprefix(local.run_url["mcp-shop"], "https://")

  agent_egress_subnet_cidr = "192.168.10.0/28"
  # PSC endpoint for Google APIs: any internal address outside the VPC's subnets.
  google_apis_psc_address = "10.255.0.10"
}

# --- Network -----------------------------------------------------------------------

resource "google_compute_network" "agent_egress" {
  name                    = "agent-egress"
  description             = "Agent Gateway egress to mcp-shop."
  auto_create_subnetworks = false

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

resource "google_compute_subnetwork" "agent_egress" {
  name                     = "agent-egress-${var.region}"
  region                   = var.region
  network                  = google_compute_network.agent_egress.id
  ip_cidr_range            = local.agent_egress_subnet_cidr
  private_ip_google_access = true
}

# Where the gateway's traffic enters the VPC.
resource "google_compute_network_attachment" "agent_gateway" {
  name                  = "agent-gateway"
  region                = var.region
  description           = "Agent Gateway ${local.agent_gateway_name} egress."
  connection_preference = "ACCEPT_AUTOMATIC"
  subnetworks           = [google_compute_subnetwork.agent_egress.id]
}

resource "google_compute_global_address" "google_apis_psc" {
  name         = "agent-egress-google-apis"
  purpose      = "PRIVATE_SERVICE_CONNECT"
  address_type = "INTERNAL"
  address      = local.google_apis_psc_address
  network      = google_compute_network.agent_egress.id
}

# Private Service Connect endpoint for all Google APIs, Cloud Run included. Its name
# must be 1 to 20 lowercase letters or digits.
resource "google_compute_global_forwarding_rule" "google_apis_psc" {
  name                  = "agentegressapis"
  target                = "all-apis"
  network               = google_compute_network.agent_egress.id
  ip_address            = google_compute_global_address.google_apis_psc.id
  load_balancing_scheme = ""
}

resource "google_dns_managed_zone" "mcp_shop" {
  name        = "mcp-shop-run-app"
  dns_name    = "${local.mcp_shop_host}."
  description = "mcp-shop through the Google APIs PSC endpoint, for the Agent Gateway."
  visibility  = "private"

  private_visibility_config {
    networks {
      network_url = google_compute_network.agent_egress.id
    }
  }
}

resource "google_dns_record_set" "mcp_shop" {
  managed_zone = google_dns_managed_zone.mcp_shop.name
  name         = google_dns_managed_zone.mcp_shop.dns_name
  type         = "A"
  ttl          = 300
  rrdatas      = [google_compute_global_address.google_apis_psc.address]
}

# --- Gateway -----------------------------------------------------------------------

resource "google_network_services_agent_gateway" "shop_egress" {
  name        = local.agent_gateway_name
  location    = var.region
  description = "Egress of the shop agent on Agent Runtime."
  protocols   = ["MCP"]
  # Destinations are resolved in the regional registry, where mcp-shop is registered
  # (agent_registry.tf).
  registries = ["//agentregistry.googleapis.com/projects/${var.project_id}/locations/${var.region}"]

  google_managed {
    governed_access_path = "AGENT_TO_ANYWHERE"
  }

  network_config {
    egress {
      network_attachment = google_compute_network_attachment.agent_gateway.id
    }

    dns_peering_config {
      domains        = [google_dns_managed_zone.mcp_shop.dns_name]
      target_project = var.project_id
      target_network = google_compute_network.agent_egress.id
    }
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
    google_dns_record_set.mcp_shop,
    google_compute_global_forwarding_rule.google_apis_psc,
  ]
}

# Every request through the gateway is sent to IAP, which evaluates the access policy
# bound to the gateway. DRY_RUN only logs the decisions; ENFORCED applies them.
resource "google_network_services_authz_extension" "shop_egress_iap" {
  name        = "${local.agent_gateway_name}-iap"
  location    = var.region
  description = "IAP authorization for Agent Gateway ${local.agent_gateway_name}."
  service     = "iap.googleapis.com"
  fail_open   = false
  timeout     = "1s"

  metadata = {
    iapPolicyVersion   = "V2"
    iamEnforcementMode = var.agent_gateway_enforcement_mode
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

resource "google_network_security_authz_policy" "shop_egress" {
  name           = "${local.agent_gateway_name}-authz"
  location       = var.region
  description    = "Send Agent Gateway ${local.agent_gateway_name} requests to IAP."
  policy_profile = "REQUEST_AUTHZ"
  action         = "CUSTOM"

  # No load_balancing_scheme: it must be unset when the target is an Agent Gateway.
  target {
    resources = [google_network_services_agent_gateway.shop_egress.id]
  }

  custom_provider {
    authz_extension {
      resources = [google_network_services_authz_extension.shop_egress_iap.id]
    }
  }
}

# --- Access policy -----------------------------------------------------------------
# IAM Unified Access Policy rules on iap.googleapis.com/resources.egressViaIAP. A call
# is allowed when an ALLOW rule matches and no DENY rule does.
#
# CEL limits found in practice: an expression is at most 1024 characters and an
# `in [...]` list at most 10 items, so long lists are split into several rules.

locals {
  # Every agent identity in this project. Covers a recreated engine without an update.
  agent_principal_set = "principalSet://agents.global.proj-${local.project_number}.system.id.goog/attribute.platformContainer/aiplatform/projects/${local.project_number}"

  mcp_shop_tools = [for tool in jsondecode(file("${path.module}/../../services/mcp-shop/toolspec.json")).tools : tool]

  # Destructive tools (destructiveHint) the agent may call. Any other destructive tool
  # added to mcp-shop is denied until it is listed here.
  mcp_shop_destructive_tools_allowed = ["create_order"]

  # The registry's MCP server for mcp-shop as the gateway names it. The provider
  # returns it with the project number; the policy is matched with the project id too.
  mcp_shop_mcp_server_names = distinct([
    google_agent_registry_service.mcp_shop.registry_resource,
    replace(
      google_agent_registry_service.mcp_shop.registry_resource,
      "projects/${local.project_number}/",
      "projects/${var.project_id}/",
    ),
  ])
  mcp_shop_destination = join(" && ", [
    "destination.is_registered == true",
    "(${join(" || ", [for name in local.mcp_shop_mcp_server_names : "destination.agent_registry.mcp_server.name == '${name}'"])})",
  ])

  # Google APIs the agent runtime calls through the gateway (model, sessions, auth,
  # telemetry, secrets). Unregistered destinations, matched by host.
  google_api_hosts = flatten([
    for host in flatten([
      [
        for api in [
          "agentregistry", "aiplatform", "cloudresourcemanager", "cloudtrace", "iamcredentials",
          "logging", "monitoring", "oauth2", "secretmanager", "sts", "telemetry",
        ] : ["${api}.googleapis.com", "${api}.mtls.googleapis.com"]
      ],
      "${var.region}-aiplatform.googleapis.com",
      "${var.region}-aiplatform.mtls.googleapis.com",
      "aiplatform.${var.region}.rep.googleapis.com",
    ]) : [host, "${host}:443"]
  ])

  egress_rules = concat(
    [
      {
        description = "Deny MCP prompts and resources"
        effect      = "DENY"
        expression  = "destination.agent_registry.mcp_server.method in ['prompts/list', 'prompts/get', 'resources/list', 'resources/read', 'resources/templates/list', 'resources/subscribe']"
      },
      {
        description = "Deny destructive tools not explicitly allowed"
        effect      = "DENY"
        expression = join(" && ", concat(
          ["destination.agent_registry.mcp_server.tool.annotations.destructive_hint == true"],
          [for name in local.mcp_shop_destructive_tools_allowed : "destination.agent_registry.mcp_server.tool.name != '${name}'"],
        ))
      },
    ],
    [
      for index, chunk in chunklist([for tool in local.mcp_shop_tools : tool.name], 10) : {
        description = "Allow the mcp-shop tools (${index + 1})"
        effect      = "ALLOW"
        expression  = "${local.mcp_shop_destination} && destination.agent_registry.mcp_server.method == 'tools/call' && destination.agent_registry.mcp_server.tool.name in [${join(", ", [for name in chunk : "'${name}'"])}]"
      }
    ],
    [
      {
        description = "Allow MCP session plumbing on mcp-shop"
        effect      = "ALLOW"
        expression  = "${local.mcp_shop_destination} && destination.agent_registry.mcp_server.method in ['initialize', 'notifications/initialized', 'tools/list', 'ping']"
      },
    ],
    [
      for index, chunk in chunklist(local.google_api_hosts, 10) : {
        description = "Allow the Google APIs the agent runtime needs (${index + 1})"
        effect      = "ALLOW"
        expression  = "destination.is_registered == false && destination.unregistered.host in [${join(", ", [for host in chunk : "'${host}'"])}]"
      }
    ],
  )
}

resource "google_iam_project_access_policy" "shop_egress" {
  access_policy_id = local.agent_gateway_name
  location         = "global"
  display_name     = "Shop agent egress through Agent Gateway"

  details {
    dynamic "rules" {
      for_each = local.egress_rules
      content {
        description = rules.value.description
        effect      = rules.value.effect
        principals  = [local.agent_principal_set]

        operation {
          permissions = ["iap.googleapis.com/resources.egressViaIAP"]
        }

        conditions {
          service    = "iap.googleapis.com"
          expression = rules.value.expression
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = alltrue([for rule in local.egress_rules : length(rule.expression) <= 1024])
      error_message = "An access policy condition is longer than 1024 characters; split it into more rules."
    }
    precondition {
      condition = alltrue([
        for name in local.mcp_shop_destructive_tools_allowed :
        contains([for tool in local.mcp_shop_tools : tool.name if try(tool.annotations.destructiveHint, false)], name)
      ])
      error_message = "mcp_shop_destructive_tools_allowed names a tool that is not a destructive tool in services/mcp-shop/toolspec.json."
    }
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

# Bound to the gateway, not the project: only this gateway enforces the policy.
resource "google_iam_projects_policy_binding" "shop_egress" {
  policy_binding_id = local.agent_gateway_name
  location          = "global"
  display_name      = "Shop agent egress through Agent Gateway"
  policy_kind       = "ACCESS"
  policy            = "projects/${var.project_id}/locations/global/accessPolicies/${google_iam_project_access_policy.shop_egress.access_policy_id}"

  target {
    resource = "//networkservices.googleapis.com/${google_network_services_agent_gateway.shop_egress.id}"
  }

  depends_on = [google_project_iam_custom_role.ci_infra_manager]
}
