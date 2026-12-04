"""
Ansible Facts Plugin

Facts gathered before and after each Ansible deployment: what a release changed
per environment, and a Hiera-like view of where each value lives.
"""
from .plugin import AnsibleFactsPlugin, plugin_class

__all__ = ['AnsibleFactsPlugin', 'plugin_class']
