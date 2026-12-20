"""
Governed runner plugin

Every deployment runs on a runner an admin defined and another admin approved: an
OpenTofu container that Diffplane starts on ECS Fargate or EKS for one deployment
only, or an existing Receptor node for Ansible. See docs/GOVERNED_RUNNERS.md.
"""
from .plugin import GovernedRunnerPlugin, plugin_class

__all__ = ["GovernedRunnerPlugin", "plugin_class"]
