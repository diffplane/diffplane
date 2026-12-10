# Network changes for ONE datacenter. Diffplane sends this repository, at the approved
# commit, to that datacenter's Terraform executor; the executor's environment holds
# the datacenter's credentials (TF_VAR_dc_api_token), which never leave it.
terraform {
  required_version = ">= 1.6"
}

variable "datacenter" {
  type        = string
  description = "Set by the executor of the datacenter (TF_VAR_datacenter)"
}

variable "dc_api_token" {
  type      = string
  sensitive = true
}

variable "vlan" {
  type    = number
  default = 120
}

# terraform_data needs no provider download: the demo runs offline.
resource "terraform_data" "vlan" {
  input = {
    datacenter = var.datacenter
    vlan       = var.vlan
    name       = "payments-${var.datacenter}-${var.vlan}"
    credential = sha256(var.dc_api_token) # proves which datacenter's credential was used
  }
}

output "applied" {
  value = terraform_data.vlan.output
}
