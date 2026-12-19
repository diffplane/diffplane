# Plugin Development Guide for Diffplane

## Overview

Diffplane uses a modular plugin architecture that allows you to integrate new infrastructure tools (like Pulumi, Puppet, Chef, SaltStack, etc.) without modifying the core application. This guide will walk you through creating your own plugin.

## Plugin Architecture

### Core Components

1. **Plugin Registry** (`plugins/__init__.py`): Auto-discovers and initializes all plugins
2. **Base Plugin** (`plugins/base.py`): Abstract base class that all plugins must inherit from
3. **Plugin Modules**: Individual plugin directories containing the plugin implementation

### How It Works

1. At startup, Diffplane scans the `plugins/` directory
2. For each subdirectory, it tries to import `plugins.{name}.plugin`
3. It looks for a `plugin_class` export in that module
4. The plugin class is registered and initialized
5. Plugin routes are automatically mounted at `/api/plugins/{plugin_name}/`

## Import from `core`, never from `main`

A plugin gets its database session, declarative `Base` and RBAC dependency from the
`core` package:

```python
from core import Base, get_db, require_role      # correct
from core.models import Change                   # core domain models
from core.policy import get_opa_client           # shared OPA client
```

Plugins used to import these from `main`, which created a cycle: `main` imports
`plugins`, and every plugin imported `main`. It only resolved because discovery was
deferred until startup. The cost was real — no plugin could be imported without
building a database engine and mounting the entire route table, so plugins could not
be unit-tested, packaged or distributed independently.

`core` imports nothing from the application, so this works:

```bash
python -c "import plugins.gitlab_cicd.plugin as p; print(p.plugin_class.name)"
```

Reaching for `from main import ...` in a plugin is a bug. The one legacy case,
`from main import opa_client`, still resolves through a module `__getattr__` shim,
but new code should call `core.policy.get_opa_client()`.

## Database migrations

Declare your tables as ORM models on the shared `Base` and let Alembic generate the
migration. There is nothing plugin-specific to do:

```bash
alembic revision --autogenerate -m "add my_plugin tables"
alembic upgrade head
```

`alembic/env.py` discovers every plugin before comparing, so your models are in the
metadata. Review the generated revision before committing it.

Plugins used to ship a `migration.sql` executed on every initialisation. That path is
gone: it was unledgered, split statements naively on `;`, and rewrote Postgres types
for SQLite, so a plugin could silently disagree with the schema the rest of the
application was built against. The archived files are under `migrations/legacy/`.

One caveat inherited from the environment: `env.py` refuses to run if any plugin fails
to import, because a missing plugin contributes no tables and autogenerate would
propose dropping them.

## Creating a New Plugin

### Step 1: Create Plugin Directory Structure

```bash
plugins/
├── my_plugin/
│   ├── __init__.py
│   └── plugin.py
```

### Step 2: Create the Plugin Class

In `plugins/my_plugin/plugin.py`:

```python
"""
My Plugin for Diffplane

Description of what this plugin does.
"""
import os
import logging
from typing import Dict, List, Optional, Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, Text
from sqlalchemy.dialects.postgresql import JSONB

from plugins.base import BasePlugin
from core import Base, get_db, require_role

logger = logging.getLogger(__name__)

# Database Models (if needed)
class MyResource(Base):
    __tablename__ = "my_resources"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    resource_id = Column(String, unique=True, nullable=False)
    name = Column(String, nullable=False)
    status = Column(String, nullable=False)
    metadata = Column(JSONB, nullable=True)
    created_at = Column(DateTime, server_default='now()')

# Pydantic Models (for API validation)
class MyResourceModel(BaseModel):
    id: int
    resource_id: str
    name: str
    status: str
    metadata: Optional[Dict[str, Any]] = None

    class Config:
        from_attributes = True

class MyResourceRequest(BaseModel):
    resource_id: str
    name: str
    metadata: Optional[Dict[str, Any]] = None

# Plugin Implementation
class MyPlugin(BasePlugin):
    """My Custom Plugin"""
    
    name = "my_plugin"
    version = "1.0.0"
    description = "Integration with My Infrastructure Tool"
    author = "Your Name"
    
    def __init__(self):
        super().__init__()
        self.client = None
        self.router = APIRouter()
        
    def setup(self):
        """Setup plugin - called once at startup"""
        # Initialize your client/connection
        server_url = os.getenv("MY_PLUGIN_SERVER", "http://localhost:8000")
        self.client = MyClient(server_url)
        
        logger.info(f"My Plugin initialized (server: {server_url})")
        
        # Setup API routes
        self._setup_routes()
    
    def _setup_routes(self):
        """Define API endpoints for this plugin"""
        
        @self.router.get("/resources", response_model=List[MyResourceModel])
        async def list_resources(
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all resources"""
            resources = db.query(MyResource).all()
            return resources
        
        @self.router.post("/resources", response_model=MyResourceModel)
        async def create_resource(
            request: MyResourceRequest,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Create a new resource"""
            resource = MyResource(
                resource_id=request.resource_id,
                name=request.name,
                status="active",
                metadata=request.metadata
            )
            db.add(resource)
            db.commit()
            db.refresh(resource)
            
            logger.info(f"Created resource: {request.resource_id}")
            return resource
        
        @self.router.get("/resources/{resource_id}", response_model=MyResourceModel)
        async def get_resource(
            resource_id: str,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get resource details"""
            resource = db.query(MyResource).filter(
                MyResource.resource_id == resource_id
            ).first()
            
            if not resource:
                raise HTTPException(status_code=404, detail="Resource not found")
            
            return resource
        
        @self.router.delete("/resources/{resource_id}")
        async def delete_resource(
            resource_id: str,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a resource"""
            resource = db.query(MyResource).filter(
                MyResource.resource_id == resource_id
            ).first()
            
            if not resource:
                raise HTTPException(status_code=404, detail="Resource not found")
            
            db.delete(resource)
            db.commit()
            
            logger.info(f"Deleted resource: {resource_id}")
            return {"status": "deleted"}
    
    def health_check(self) -> Dict[str, Any]:
        """Check if the plugin is healthy"""
        try:
            # Perform health check (e.g., ping your service)
            return {
                "status": "healthy",
                "name": self.name,
                "version": self.version
            }
        except Exception as e:
            return {
                "status": "unhealthy",
                "name": self.name,
                "error": str(e)
            }
    
    def shutdown(self):
        """Cleanup when plugin is stopped"""
        logger.info(f"Shutting down {self.name} plugin")
        if self.client:
            self.client.close()

# Export plugin class for discovery
plugin_class = MyPlugin
```

### Step 3: Create Plugin Package Init

In `plugins/my_plugin/__init__.py`:

```python
"""
My Plugin

My Infrastructure Tool integration for Diffplane
"""
from .plugin import MyPlugin, plugin_class

__all__ = ['MyPlugin', 'plugin_class']
```

### Step 4: Create Database Migration (if needed)

If your plugin uses custom database tables, create a migration file:

`plugins/my_plugin/migration.sql`:

```sql
-- My Plugin Tables
CREATE TABLE IF NOT EXISTS my_resources (
    id SERIAL PRIMARY KEY,
    resource_id VARCHAR NOT NULL UNIQUE,
    name VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_my_resources_status ON my_resources(status);
```

Then add it to `migrate.py`:

```python
migrations = [
    # ... existing migrations ...
    "plugins/my_plugin/migration.sql",
]
```

### Step 5: Add Environment Variables (if needed)

Update `docker-compose.yml` to add plugin-specific environment variables:

```yaml
services:
  app:
    environment:
      # ... existing env vars ...
      - MY_PLUGIN_SERVER=http://my-service:8000
      - MY_PLUGIN_API_KEY=${MY_PLUGIN_API_KEY}
```

### Step 6: Rebuild and Test

```bash
# Rebuild the Docker container
docker compose up -d --build app

# Check logs to verify plugin loaded
docker compose logs app | grep -i "my_plugin"

# Test the plugin API
curl http://localhost:8080/api/plugins/my_plugin/resources
```

## Plugin API Reference

### BasePlugin Class

All plugins must inherit from `BasePlugin` and implement the following:

#### Required Attributes

- `name` (str): Unique plugin identifier (use lowercase with underscores)
- `version` (str): Plugin version (semver format)
- `description` (str): Brief description of what the plugin does
- `author` (str): Plugin author name

#### Required Methods

- `setup()`: Called once at startup to initialize the plugin
- `health_check()`: Returns plugin health status

#### Optional Methods

- `shutdown()`: Called when the plugin is being stopped
- `register_routes()`: Override to customize route registration (default auto-mounts)

#### Available Properties

- `self.router` (APIRouter): FastAPI router for defining endpoints
- Plugin routes are automatically mounted at `/api/plugins/{plugin_name}/`

### Authentication and Authorization

Use the `require_role()` dependency to protect endpoints:

```python
from core import require_role

@self.router.get("/admin-only")
async def admin_endpoint(user = Depends(require_role("admin"))):
    """Only accessible to admins"""
    return {"message": "Admin access granted"}
```

Available roles (in order of privilege):
- `"viewer"`: Read-only access
- `"auditor"`: Reads everything an admin reads, changes nothing (same level as viewer)
- `"editor"`: Can modify resources
- `"admin"`: Full access

A route that only **reads** something admins may see uses `require_read("admin")`,
which admits admins and auditors. Routes that change anything use `require_role`, which
an auditor never passes above viewer. If what you return holds secrets, mask them for
auditors (`is_auditor(user)`). See [Roles and permissions](ROLES_AND_PERMISSIONS.md).

```python
from core import is_auditor, require_read

@self.router.get("/settings")
async def settings_view(user = Depends(require_read("admin"))):
    data = load_settings()
    if is_auditor(user):
        data["api_key"] = "********"
    return data
```

### Database Access

Use SQLAlchemy models and the `get_db()` dependency:

```python
from core import Base, get_db
from sqlalchemy import Column, Integer, String

class MyModel(Base):
    __tablename__ = "my_table"
    id = Column(Integer, primary_key=True)
    name = Column(String)

@self.router.get("/items")
async def list_items(db = Depends(get_db)):
    items = db.query(MyModel).all()
    return items
```

## Example Plugins

### 1. OpenTofu Executor Plugin

Location: `plugins/terraform_executor/plugin.py`

**Features:**
- Database models for executors and executions
- API endpoints for executor management
- OpenTofu execution via Docker container
- Health checks

**Key Takeaways:**
- Shows how to interact with external services
- Demonstrates background task execution
- Uses environment variables for configuration

### 2. Ansible Receptor Plugin

Location: `plugins/ansible_receptor/plugin.py`

**Features:**
- Manages Ansible Receptor nodes
- Submits and monitors playbook executions
- Supports multi-datacenter setups
- Client wrapper for receptor CLI

**Key Takeaways:**
- Shows subprocess execution for CLI tools
- Demonstrates async job monitoring
- Uses JSONB for flexible metadata

### 3. ArgoCD Plugin

Location: `plugins/argocd/plugin.py`

**Features:**
- ArgoCD API client implementation
- Application lifecycle management
- Repository management
- Sync and rollback operations

**Key Takeaways:**
- Shows HTTP client implementation
- Demonstrates token-based authentication
- Error handling and retry logic

## Best Practices

### 1. Logging

Use the Python logger for all plugin output:

```python
import logging
logger = logging.getLogger(__name__)

logger.info("Plugin initialized")
logger.warning("Configuration missing")
logger.error("Failed to connect")
```

### 2. Error Handling

Always catch and handle exceptions gracefully:

```python
try:
    result = await external_service.call()
    return result
except ConnectionError as e:
    logger.error(f"Connection failed: {e}")
    raise HTTPException(status_code=503, detail="Service unavailable")
except Exception as e:
    logger.error(f"Unexpected error: {e}")
    raise HTTPException(status_code=500, detail=str(e))
```

### 3. Configuration

Use environment variables for all configuration:

```python
server_url = os.getenv("MY_PLUGIN_SERVER", "http://default:8000")
api_key = os.getenv("MY_PLUGIN_API_KEY")
timeout = int(os.getenv("MY_PLUGIN_TIMEOUT", "30"))
```

### 4. Database Migrations

- Create a migration file for each schema change
- Use `IF NOT EXISTS` for CREATE statements
- Always test migrations on a copy of production data

### 5. API Design

- Follow REST conventions
- Use proper HTTP status codes
- Return meaningful error messages
- Document all endpoints with docstrings

### 6. Testing

Test your plugin thoroughly:

```bash
# Test plugin discovery
docker compose logs app | grep "Loaded plugin: my_plugin"

# Test health check
curl http://localhost:8080/api/plugins/my_plugin/health

# Test endpoints
curl -H "Cookie: diffplane_auth=admin:admin:hash" \
  http://localhost:8080/api/plugins/my_plugin/resources
```

## Adding UI Components

A plugin ships its own page in a `web/` directory next to `plugin.py`. When the
plugin loads, the directory is served at `/plugins/<name>/`, and `/api/plugins`
lists the page so the UI adds it at login. A disabled plugin's page does not
appear. Nothing in `web/index.html` or `web/app.js` needs to change.

```
plugins/my_plugin/
├── plugin.py
└── web/
    ├── manifest.json
    ├── section.html     # the page's markup
    ├── my_plugin.js
    └── my_plugin.css
```

`manifest.json`:

```json
{
  "section": "my-plugin",
  "nav": {
    "label": "My Plugin",
    "icon": "i-layers",
    "group": "Infrastructure",
    "title": "Page title",
    "subtitle": "One line under the title"
  },
  "html": "section.html",
  "scripts": ["my_plugin.js"],
  "styles": ["my_plugin.css"]
}
```

- `section` is the page id. The markup goes into `<section id="my-plugin-section">`
  and the nav item gets the id `nav-my-plugin`.
- `nav.group` is the sidebar heading to add the item under (Overview,
  Infrastructure, ...). `nav.icon` is one of the `#i-*` symbols in `web/index.html`.
- Styles load before the markup is inserted. Scripts load in order after it,
  as classic scripts, so they can use the core helpers (`esc`, `escJs`,
  `mermaidLabel`) and Mermaid.

The script says what to do when the page is opened:

```javascript
registerPluginPage('my-plugin', { show: loadMyPluginResources });

async function loadMyPluginResources() {
    const response = await fetch('/api/plugins/my_plugin/resources');
    const resources = await response.json();
    document.getElementById('my-plugin-list').innerHTML = resources
        .map(r => `<div class="resource-card"><h3>${esc(r.name)}</h3></div>`).join('');
}

// Optional: redraw anything drawn with the theme's colours.
document.addEventListener('diffplane:theme', e => redraw(e.detail.theme));
```

`plugins/tfstate_parser/web/` is a complete example.

## Troubleshooting

### Plugin Not Loading

1. Check logs: `docker compose logs app | grep -i plugin`
2. Verify `plugin_class` is exported in `plugin.py`
3. Ensure `__init__.py` exists in plugin directory
4. Rebuild container: `docker compose up -d --build app`

### Import Errors

1. Check that all dependencies are in `requirements.txt`
2. Verify imports use correct paths: `from core import ...` (never `from main import ...` — see below)
3. Check for circular import issues

### Database Errors

1. Verify migration file is listed in `migrate.py`
2. Check table names don't conflict
3. Ensure models inherit from `main.Base`

### API Endpoint Not Working

1. Verify route is defined in `_setup_routes()`
2. Check authentication requirements
3. Test with curl and proper auth headers
4. Check logs for error messages

## Support and Resources

- **Documentation**: `docs/PLUGIN_ARCHITECTURE.md` - Technical overview
- **Examples**: Browse `plugins/` directory for real implementations
- **Logs**: `docker compose logs app` - Check for errors and warnings
- **API Docs**: http://localhost:8080/docs - Auto-generated OpenAPI docs

## Contributing

When contributing a new plugin:

1. Follow the structure outlined in this guide
2. Include comprehensive docstrings
3. Add database migrations if needed
4. Update this guide with any new patterns
5. Test thoroughly before submitting

---

**Happy Plugin Development!** 🔌

If you create a plugin for a popular infrastructure tool (Pulumi, Puppet, Chef, SaltStack, CloudFormation, etc.), consider contributing it back to the project!
