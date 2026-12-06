"""
GitLab CI/CD Plugin for Diffplane
"""
from .plugin import GitLabCICDPlugin

plugin_class = GitLabCICDPlugin

__all__ = ["GitLabCICDPlugin", "plugin_class"]
