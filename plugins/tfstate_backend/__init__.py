"""
Terraform State Backend Plugin

Terraform/OpenTofu state kept by Diffplane, in a Postgres database of its own,
stored per resource with transactions and resource-level conflict detection.
Optional: disable with PLUGINS_DISABLED=tfstate_backend.
"""
from .plugin import TerraformStateBackendPlugin, plugin_class

__all__ = ['TerraformStateBackendPlugin', 'plugin_class']
