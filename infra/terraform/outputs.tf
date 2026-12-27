output "service_urls" {
  description = "Cloud Run service URLs."
  value       = { for name, svc in google_cloud_run_v2_service.this : name => svc.uri }
}

output "wa_webhook_url" {
  description = "Callback URL to configure in the Meta app (WhatsApp > Configuration)."
  value       = "${google_cloud_run_v2_service.this["wa-webhook"].uri}/webhook"
}

output "mcp_shop_url" {
  description = "MCP endpoint on mcp-shop's deterministic URL, the one the agent calls through the Agent Gateway."
  value       = "${local.run_url["mcp-shop"]}/mcp"
}

output "agent_gateway" {
  description = "Agent Gateway the agent's engine is attached to (AGENT_GATEWAY for agent/deploy.py)."
  value       = google_network_services_agent_gateway.shop_egress.id
}

output "agent_ingress_gateway" {
  description = "Agent Gateway in front of the agent's engine, screening with Model Armor (AGENT_INGRESS_GATEWAY for agent/deploy.py)."
  value       = google_network_services_agent_gateway.shop_ingress.id
}

output "agent_principal" {
  description = "IAM principal of the agent's Agent Identity (empty until agent_resource_name is set)."
  value       = var.agent_resource_name == "" ? "" : local.agent_principal
}

output "mcp_shop_registry_resource" {
  description = "Agent Registry MCP server resource for mcp-shop, as named by Agent Gateway policies."
  value       = google_agent_registry_service.mcp_shop.registry_resource
}

output "link_web_url" {
  description = "Public URL of link-web as passed to main-worker (LINK_WEB_URL)."
  value       = local.run_url["link-web"]
}

output "topics" {
  description = "Pub/Sub topic ids."
  value       = { for name, topic in google_pubsub_topic.this : name => topic.name }
}

output "dead_letter_topics" {
  description = "Dead-letter topic ids."
  value       = { for name, topic in google_pubsub_topic.dead_letter : name => topic.name }
}

output "service_account_emails" {
  description = "Service account e-mails."
  value       = local.sa
}

output "media_bucket" {
  description = "Media bucket (orders/, receipts/)."
  value       = google_storage_bucket.media.name
}

output "agent_staging_bucket" {
  description = "Staging bucket for agent deployments."
  value       = google_storage_bucket.agent_staging.name
}

output "image_registry" {
  description = "Artifact Registry prefix for service images."
  value       = local.image_registry
}

output "firestore_databases" {
  description = "Firestore database ids."
  value       = { for name, db in google_firestore_database.this : name => db.name }
}

output "workload_identity_provider" {
  description = "Full WIF provider name, for the GCP_WIF_PROVIDER repository variable."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "ci_deployer_email" {
  description = "Deployer service account, for the GCP_DEPLOYER_SA repository variable."
  value       = local.sa["sa-ci-deployer"]
}
