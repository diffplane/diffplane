"""
c3x Plugin

Monthly cost of each OpenTofu/Terraform change, priced by c3x from the plan, as a
policy input (policies/cost.rego) and audit evidence
"""
from .plugin import C3xPlugin, plugin_class

__all__ = ['C3xPlugin', 'plugin_class']
