# DNS records for ONE datacenter, applied by that datacenter's OpenTofu executor. In the
# demo this change is deployed from the Diffplane UI rather than by a pipeline.
terraform {
  required_version = ">= 1.6"
}

variable "datacenter" {
  type = string
}

variable "dc_api_token" {
  type      = string
  sensitive = true
}

variable "records" {
  type = map(string)
  default = {
    "payments" = "10.20.0.15"
    "api"      = "10.20.0.16"
  }
}

resource "terraform_data" "record" {
  for_each = var.records
  input = {
    fqdn = "${each.key}.${var.datacenter}.example.internal"
    a    = each.value
  }
}

output "records" {
  value = { for k, r in terraform_data.record : k => r.output }
}
