# Agent Gateway ingress: Model Armor in front of the shop agent on Agent Runtime.
# agent/deploy.py attaches the engine to this gateway (client_to_agent_config), so every
# query to the engine (each customer turn and system event main-worker sends through
# streamQuery) and the agent's reply go through it. The gateway sends both to Model
# Armor, which blocks them when a filter matches:
#
#   main-worker ──▶ Agent Gateway (ingress) ── authz extension (Model Armor) ──▶ agent
#
# A blocked query never reaches the agent: the caller gets a 403 PERMISSION_DENIED
# ("Model Armor: Prompt violates content security configurations"), which main-worker
# answers with a fixed reply. Every sanitize operation is logged with its full prompt
# and response text (log name modelarmor.googleapis.com/sanitize_operations), so those
# logs hold customer messages.
#
# Model Armor calls out as the Reasoning Engine service agent
# (service-<PROJECT_NUMBER>@gcp-sa-aiplatform-re), whose project roles are granted by
# infra/bootstrap/bootstrap.sh for the same reason as the egress gateway's service agent
# (agent_gateway.tf).

locals {
  agent_ingress_gateway_name = "shop-ingress"
  model_armor_template_id    = "shop-ingress"
}

resource "google_model_armor_template" "shop_ingress" {
  location    = var.region
  template_id = local.model_armor_template_id

  filter_config {
    rai_settings {
      dynamic "rai_filters" {
        for_each = ["HATE_SPEECH", "HARASSMENT", "DANGEROUS", "SEXUALLY_EXPLICIT"]
        content {
          filter_type      = rai_filters.value
          confidence_level = "MEDIUM_AND_ABOVE"
        }
      }
    }

    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }

    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }
  }

  template_metadata {
    # Blocking from the start, not inspect-only.
    enforcement_type        = "INSPECT_AND_BLOCK"
    log_template_operations = true
    # Logs the full prompt and response text of every screened turn (customer data).
    log_sanitize_operations = true

    # Customers write in Spanish.
    multi_language_detection {
      enable_multi_language_detection = true
    }
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

resource "google_network_services_agent_gateway" "shop_ingress" {
  name        = local.agent_ingress_gateway_name
  location    = var.region
  description = "Ingress of the shop agent on Agent Runtime, screened by Model Armor."
  protocols   = ["MCP"]

  google_managed {
    governed_access_path = "CLIENT_TO_AGENT"
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

# Screens each request and response through the gateway with the template above. A
# Model Armor failure or timeout rejects the request (fail_open = false).
resource "google_network_services_authz_extension" "shop_ingress_model_armor" {
  name        = "${local.agent_ingress_gateway_name}-model-armor"
  location    = var.region
  description = "Model Armor screening for Agent Gateway ${local.agent_ingress_gateway_name}."
  service     = "modelarmor.${var.region}.rep.googleapis.com"
  fail_open   = false
  timeout     = "1s"

  metadata = {
    # Template names with the project id, not the number.
    model_armor_settings = jsonencode([{
      request_template_id  = "projects/${var.project_id}/locations/${var.region}/templates/${google_model_armor_template.shop_ingress.template_id}"
      response_template_id = "projects/${var.project_id}/locations/${var.region}/templates/${google_model_armor_template.shop_ingress.template_id}"
    }])
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}

resource "google_network_security_authz_policy" "shop_ingress" {
  name           = "${local.agent_ingress_gateway_name}-authz"
  location       = var.region
  description    = "Screen Agent Gateway ${local.agent_ingress_gateway_name} traffic with Model Armor."
  policy_profile = "CONTENT_AUTHZ"
  action         = "CUSTOM"

  # No load_balancing_scheme: it must be unset when the target is an Agent Gateway.
  target {
    resources = [google_network_services_agent_gateway.shop_ingress.id]
  }

  custom_provider {
    authz_extension {
      resources = [google_network_services_authz_extension.shop_ingress_model_armor.id]
    }
  }
}

# Receipt screening: mcp-shop sends every receipt image to this template before Gemini
# reads it, so instructions written in a receipt cannot steer the extractor. A flagged
# receipt goes to manual review (reason suspicious_content). Image screening is only
# served in the "us" and "eu" multi-regions, not in us-central1, so this template lives
# in "us" and mcp-shop calls modelarmor.us.rep.googleapis.com. mcp-shop calls it as
# sa-mcp-shop, whose roles/modelarmor.user is granted by infra/bootstrap/bootstrap.sh
# (CI's projectIamAdmin condition in wif.tf does not cover it). Sanitize logs hold no
# image bytes, only the verdicts.
locals {
  receipt_screening_location    = "us"
  receipt_screening_template_id = "shop-receipts"
}

resource "google_model_armor_template" "shop_receipts" {
  location    = local.receipt_screening_location
  template_id = local.receipt_screening_template_id

  filter_config {
    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }

    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }
  }

  template_metadata {
    enforcement_type        = "INSPECT_AND_BLOCK"
    log_template_operations = true
    log_sanitize_operations = true
    modalities              = ["MODALITY_TEXT", "MODALITY_IMAGE"]

    # Receipts are printed in Spanish.
    multi_language_detection {
      enable_multi_language_detection = true
    }
  }

  depends_on = [
    google_project_service.this,
    google_project_iam_custom_role.ci_infra_manager,
  ]
}
