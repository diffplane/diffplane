"""
Terraform Executor Plugin

GitLab CI Terraform Executor integration for Diffplane
"""
from .plugin import TerraformExecutorPlugin, plugin_class

__all__ = ['TerraformExecutorPlugin', 'plugin_class']
