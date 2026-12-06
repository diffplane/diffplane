"""
Secrets Management Plugin for Diffplane
"""
from .plugin import SecretsManagerPlugin

plugin_class = SecretsManagerPlugin

__all__ = ["SecretsManagerPlugin", "plugin_class"]
