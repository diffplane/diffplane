"""
GitHub Actions Plugin for Diffplane
"""
from .plugin import GitHubActionsPlugin

plugin_class = GitHubActionsPlugin

__all__ = ["GitHubActionsPlugin", "plugin_class"]
