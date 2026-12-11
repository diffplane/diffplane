# Example OpenTofu configuration
terraform {
  required_version = ">= 1.0"
  
  required_providers {
    local = {
      source  = "hashicorp/local"
      version = "~> 2.0"
    }
  }
}

# Simple example: Create a local file
resource "local_file" "example" {
  content  = "Hello from the Diffplane OpenTofu executor!"
  filename = "${path.module}/hello.txt"
}

output "file_path" {
  value = local_file.example.filename
}
