"""
GitLab CI/CD Plugin for VeriDiff
"""
from .plugin import GitLabCICDPlugin

plugin_class = GitLabCICDPlugin

__all__ = ["GitLabCICDPlugin", "plugin_class"]
