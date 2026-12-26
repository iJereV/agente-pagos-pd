terraform {
  # >= 1.7 for `removed` blocks (retired_sa_agent.tf).
  required_version = ">= 1.7"

  required_providers {
    # 8.6 is the first release whose access-policy binding takes a resource
    # target, which binding the Agent Gateway's policy needs.
    google = {
      source  = "hashicorp/google"
      version = "~> 8.6"
    }
  }

  # The state bucket is created by infra/bootstrap/bootstrap.sh and passed at init:
  #   terraform init -backend-config="bucket=<PROJECT_ID>-tfstate"
  backend "gcs" {
    prefix = "terraform/state"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Identity Platform, API keys and budgets need a quota project when Terraform
  # runs with user credentials.
  user_project_override = true
  billing_project       = var.project_id
}

data "google_project" "this" {
  project_id = var.project_id
}
