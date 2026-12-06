import inspect
import json
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, Any, List, Optional
from fastapi import APIRouter

logger = logging.getLogger(__name__)

class BasePlugin(ABC):
    """
    Base class for Diffplane plugins
    
    Plugins can extend Diffplane with:
    - New API endpoints
    - Database models
    - Background tasks
    - Integration with external services
    - A page in the UI: a web/ directory next to plugin.py with a manifest.json
      (see load_ui_manifest), served at /plugins/<name>/ and loaded by the UI
      only while the plugin is enabled
    """
    
    # Plugin metadata (must be set by subclasses)
    name: str = "base_plugin"
    version: str = "0.1.0"
    description: str = "Base plugin class"
    author: str = "Diffplane"
    
    def __init__(self):
        self.app = None
        self.db_session = None
        self.router: Optional[APIRouter] = None
        self.enabled = True
        
    def initialize(self, app, db_session):
        """
        Initialize the plugin with FastAPI app and database session
        
        Args:
            app: FastAPI application instance
            db_session: SQLAlchemy session factory
        """
        self.app = app
        self.db_session = db_session

        # Schema is managed by Alembic, not by the plugin. Plugin tables are declared
        # as ORM models on the shared Base, so `alembic revision --autogenerate` picks
        # them up along with everything else.
        #
        # Plugins previously shipped a migration.sql executed here on every startup.
        # That path was unledgered, split statements naively on ";" and string-replaced
        # Postgres types for SQLite, so a plugin could silently disagree with the
        # schema the rest of the application was built against.

        # Setup the plugin
        self.setup()
        
        # Register API routes if router is defined
        if self.router:
            self.register_routes()
        self.register_web()


    @abstractmethod
    def setup(self):
        """
        Setup plugin resources (database models, clients, etc.)
        This method must be implemented by subclasses
        """
        pass
    
    def register_routes(self):
        """Register plugin API routes with the main application"""
        if self.router and self.app:
            self.app.include_router(
                self.router,
                prefix=f"/api/plugins/{self.name}",
                tags=[self.name]
            )
    
    @property
    def web_dir(self) -> Path:
        return Path(inspect.getfile(type(self))).parent / "web"

    def register_web(self):
        """Serve the plugin's web/ directory, if it has one, at /plugins/<name>/."""
        if not self.app or not (self.web_dir / "manifest.json").is_file():
            return
        from core.static_files import RevalidatingStaticFiles
        self.app.mount(f"/plugins/{self.name}", RevalidatingStaticFiles(directory=str(self.web_dir)), name=f"plugin-web-{self.name}")
        logger.info(f"Serving UI for plugin {self.name} at /plugins/{self.name}/")

    def load_ui_manifest(self) -> Optional[Dict[str, Any]]:
        """The UI page this plugin adds, from web/manifest.json:

            {
              "section": "tfstate",              # page id: nav-<id>, <id>-section
              "nav": {"label": "...", "icon": "i-layers", "group": "Infrastructure"},
              "html": "section.html",            # the page's markup
              "scripts": ["page.js"], "styles": ["page.css"]
            }

        File names are returned as URLs under /plugins/<name>/.
        """
        path = self.web_dir / "manifest.json"
        if not path.is_file():
            return None
        try:
            manifest = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            logger.error(f"Plugin {self.name} has an unreadable web/manifest.json: {e}")
            return None
        base = f"/plugins/{self.name}/"
        return {
            "section": manifest["section"],
            "nav": manifest.get("nav", {}),
            "html": base + manifest["html"] if manifest.get("html") else None,
            "scripts": [base + f for f in manifest.get("scripts", [])],
            "styles": [base + f for f in manifest.get("styles", [])],
        }

    def get_info(self) -> Dict[str, Any]:
        """Get plugin information"""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "enabled": self.enabled,
            "ui": self.load_ui_manifest(),
        }
    
    def health_check(self) -> Dict[str, Any]:
        """
        Perform health check for the plugin
        Returns status and details
        """
        return {
            "status": "healthy" if self.enabled else "disabled",
            "name": self.name
        }
    
    def get_config(self) -> Dict[str, Any]:
        """Get plugin configuration"""
        return {}
    
    def shutdown(self):
        """Cleanup resources when plugin is disabled or application shuts down"""
        pass
