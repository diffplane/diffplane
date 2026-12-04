"""
GitHub Actions Plugin for VeriDiff
"""
from .plugin import GitHubActionsPlugin

plugin_class = GitHubActionsPlugin

__all__ = ["GitHubActionsPlugin", "plugin_class"]
