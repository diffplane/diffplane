"""
Diffplane Plugin System

This module provides a plugin architecture for extending Diffplane
with new integrations and capabilities without modifying the core application.
"""
import os
import importlib
import logging
from typing import Dict, List, Type
from pathlib import Path

logger = logging.getLogger(__name__)

class PluginRegistry:
    """Registry for managing Diffplane plugins"""
    
    def __init__(self):
        self.plugins: Dict[str, 'BasePlugin'] = {}
        self.plugin_classes: Dict[str, Type['BasePlugin']] = {}
        
    def register(self, plugin_class: Type['BasePlugin']):
        """Register a plugin class"""
        plugin_name = plugin_class.name
        self.plugin_classes[plugin_name] = plugin_class
        logger.info(f"Registered plugin class: {plugin_name}")
        
    def initialize_plugin(self, plugin_name: str, app, db_session):
        """Initialize a plugin instance"""
        if plugin_name in self.plugin_classes:
            plugin_class = self.plugin_classes[plugin_name]
            plugin_instance = plugin_class()
            plugin_instance.initialize(app, db_session)
            self.plugins[plugin_name] = plugin_instance
            logger.info(f"Initialized plugin: {plugin_name}")
            return plugin_instance
        else:
            logger.warning(f"Plugin class not found: {plugin_name}")
            return None
    
    def get_plugin(self, plugin_name: str):
        """Get an initialized plugin instance"""
        return self.plugins.get(plugin_name)
    
    def list_plugins(self) -> List[str]:
        """List all registered plugins"""
        return list(self.plugins.keys())

# Global plugin registry
registry = PluginRegistry()

# Plugins that failed to import, kept so startup and /api/plugins can report
# them instead of leaving an operator to infer absence from a missing row.
discovery_failures: Dict[str, str] = {}

# Plugins skipped because PLUGINS_ENABLED / PLUGINS_DISABLED turned them off.
disabled_plugins: List[str] = []


def _name_list(env_var: str) -> List[str]:
    return [n.strip() for n in os.getenv(env_var, "").split(",") if n.strip()]


def is_plugin_enabled(plugin_name: str) -> bool:
    """Whether configuration allows this plugin to load.

    PLUGINS_ENABLED, when set, is an allowlist: only the plugins it names load.
    PLUGINS_DISABLED names plugins to skip, and wins over PLUGINS_ENABLED. With
    neither set, every plugin loads, which was the only behaviour before.
    """
    if plugin_name in _name_list("PLUGINS_DISABLED"):
        return False
    enabled = _name_list("PLUGINS_ENABLED")
    return not enabled or plugin_name in enabled


def discover_plugins(plugins_dir: str = None, strict: bool = None, include_disabled: bool = False):
    """
    Discover and load all plugins from the plugins directory

    Args:
        plugins_dir: Path to plugins directory (defaults to ./plugins)
        strict: Raise if any plugin fails to import. Defaults to the
                PLUGINS_STRICT env var, off by default so one broken optional
                plugin cannot take the whole control plane down.
        include_disabled: Import plugins that configuration has turned off. Alembic
                needs this: a disabled plugin's tables still exist, and must stay
                in the metadata so autogenerate does not propose dropping them.
    """
    if plugins_dir is None:
        plugins_dir = os.path.join(os.path.dirname(__file__))

    if strict is None:
        strict = os.getenv("PLUGINS_STRICT", "false").strip().lower() in ("1", "true", "yes", "on")

    plugins_path = Path(plugins_dir)
    if not plugins_path.exists():
        logger.warning(f"Plugins directory not found: {plugins_dir}")
        return

    logger.info(f"Discovering plugins in: {plugins_dir}")
    failures = discovery_failures
    failures.clear()
    disabled_plugins.clear()
    
    # Iterate through subdirectories in plugins/
    for item in plugins_path.iterdir():
        if item.is_dir() and not item.name.startswith('_') and not item.name.startswith('.'):
            plugin_name = item.name
            plugin_module_path = f"plugins.{plugin_name}.plugin"

            # Skipped before import, so a disabled plugin's dependencies need not
            # be installed.
            if not include_disabled and not is_plugin_enabled(plugin_name):
                disabled_plugins.append(plugin_name)
                logger.info(f"⏸ Plugin disabled by configuration: {plugin_name}")
                continue
            
            try:
                # Try to import the plugin module
                module = importlib.import_module(plugin_module_path)

                # Look for plugin class in the module
                if hasattr(module, 'plugin_class'):
                    plugin_class = module.plugin_class
                    registry.register(plugin_class)
                    logger.info(f"✓ Loaded plugin: {plugin_name}")
                else:
                    logger.warning(f"Plugin module {plugin_name} does not expose 'plugin_class'")
                    failures[plugin_name] = "module does not expose 'plugin_class'"

            except Exception as e:
                # Import errors were previously logged at DEBUG, so a plugin with
                # a missing dependency or a typo'd import silently vanished and
                # /api/plugins reported the remainder as the intended set.
                logger.error(f"❌ Failed to load plugin '{plugin_name}': {e.__class__.__name__}: {e}")
                logger.debug("Plugin load traceback for %s", plugin_name, exc_info=True)
                failures[plugin_name] = f"{e.__class__.__name__}: {e}"

    if failures:
        logger.error(
            "%d plugin(s) failed to load: %s",
            len(failures),
            ", ".join(f"{name} ({reason})" for name, reason in failures.items()),
        )
        if strict:
            raise RuntimeError(
                f"PLUGINS_STRICT is set and {len(failures)} plugin(s) failed to load: "
                + ", ".join(failures)
            )


def initialize_plugins(app, db_session):
    """Initialize all registered plugins"""
    for plugin_name in list(registry.plugin_classes.keys()):
        registry.initialize_plugin(plugin_name, app, db_session)
