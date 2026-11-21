terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
}

variable "project_id" {
  type = string
}
variable "region" {
  type    = string
  default = "us-central1"
}
variable "api_image" {
  type = string
}
variable "web_image" {
  type = string
}
variable "database_url" {
  type      = string
  sensitive = true
}
variable "redis_url" {
  type      = string
  sensitive = true
}
variable "jwt_secret" {
  type      = string
  sensitive = true
}
variable "meili_master_key" {
  type      = string
  sensitive = true
}
variable "meili_url" {
  type        = string
  description = "URL of self-managed Meilisearch; Cloud Run has no durable local disk."
}

provider "google" {
  project = var.project_id
  region  = var.region
}
resource "google_project_service" "run" {
  service = "run.googleapis.com"
}
resource "google_service_account" "runtime" {
  account_id   = "sd4-runtime"
  display_name = "SD4 Cloud Run runtime"
}
resource "google_cloud_run_v2_service" "api" {
  name     = "sd4-api"
  location = var.region
  template {
    service_account = google_service_account.runtime.email
    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }
    containers {
      image = var.api_image
      ports { container_port = 8000 }
      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
        cpu_idle = true
      }
      env {
        name  = "DATABASE_URL"
        value = var.database_url
      }
      env {
        name  = "REDIS_URL"
        value = var.redis_url
      }
      env {
        name  = "MEILI_URL"
        value = var.meili_url
      }
      env {
        name  = "MEILI_MASTER_KEY"
        value = var.meili_master_key
      }
      env {
        name  = "JWT_SECRET"
        value = var.jwt_secret
      }
      env {
        name  = "BLOB_DIR"
        value = "/tmp/blobs"
      }
    }
  }
  depends_on = [google_project_service.run]
}
resource "google_cloud_run_v2_service" "web" {
  name     = "sd4-web"
  location = var.region
  template {
    containers {
      image = var.web_image
      ports { container_port = 3000 }
    }
  }
  depends_on = [google_project_service.run]
}
output "api_url" { value = google_cloud_run_v2_service.api.uri }
output "web_url" { value = google_cloud_run_v2_service.web.uri }
