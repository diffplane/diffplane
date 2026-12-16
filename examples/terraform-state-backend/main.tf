# A stand-in for your configuration. terraform_data needs no provider, so this
# example runs anywhere OpenTofu / Terraform >= 1.4 does.
terraform {
  required_version = ">= 1.6"
}

variable "release" {
  type    = string
  default = "1"
}

resource "terraform_data" "network" {
  input = { cidr = "10.20.0.0/16" }
}

resource "terraform_data" "app" {
  input = { release = var.release, network = terraform_data.network.output.cidr }
}

resource "terraform_data" "database" {
  input = { size = "small" }
}

output "release" {
  value = terraform_data.app.output.release
}
