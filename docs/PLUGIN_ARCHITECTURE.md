# Diffplane Plugin Architecture

## Overview

Integrations are plugins: Python packages under `plugins/` that are discovered at
startup and add API routes, database models and, optionally, a page in the UI. There
are 17 (see the [feature matrix](project_architecture_and_feature_matrix.md#4-plugins)).

## Architecture

### Plugin Discovery

Plugins are automatically discovered from the `plugins/` directory at application startup. Each plugin must:

1. Be in its own subdirectory under `plugins/` (names starting with `_` or `.` are skipped)
2. Have a `plugin.py` file that defines the plugin class
3. Export a `plugin_class` variable pointing to the plugin implementation
4. Inherit from `plugins.base.BasePlugin` and implement `setup()`

A plugin that fails to import, or has no `plugin_class`, is logged at `ERROR` and listed
under `failed` in `GET /api/plugins`. `PLUGINS_STRICT=true` makes such a failure stop
startup.

### Enabling and Disabling Plugins

Every plugin loads unless configuration turns it off. Both settings take
comma-separated plugin names (the directory name):

| Variable | Effect |
|---|---|
| `PLUGINS_ENABLED` | Allowlist. When set, only the plugins it names load. |
| `PLUGINS_DISABLED` | Plugins to skip. Wins over `PLUGINS_ENABLED`. |

A disabled plugin is skipped before it is imported, so its dependencies need not be
installed. `GET /api/plugins` lists it under `disabled`. Its tables are left in place,
and Alembic still loads it so migrations never propose dropping them.

Features that other parts of Diffplane depend on belong in core, not in a plugin,
because disabling the plugin would break its dependents. Compliance is the example:
controls, evidence and attestations are core (`/api/compliance`), and each framework's
control list is a plugin (`plugins/soc2`).

### Plugin Lifecycle

1. **Discovery** - `plugins.discover_plugins()` imports `plugins/<dir>/plugin.py` for each enabled directory
2. **Registration** - each `plugin_class` is registered with the plugin registry under its `name`
3. **Initialization** - `initialize(app, SessionLocal)` stores both and calls `setup()`
4. **Route Registration** - if `self.router` is set, it is mounted under `/api/plugins/{name}/`
5. **UI** - if the plugin has `web/manifest.json`, its `web/` directory is served at `/plugins/{name}/` and the UI loads the page it describes (`BasePlugin.load_ui_manifest`)

## Creating a Plugin

### 1. Directory Structure

```
plugins/
├── __init__.py               # Plugin loader
├── base.py                   # Base plugin class
└── your_plugin/
    ├── __init__.py           # Plugin package
    ├── plugin.py             # Plugin implementation
    └── web/                  # Optional UI page: manifest.json, HTML, JS, CSS
```

### 2. Plugin Implementation

```python
from plugins.base import BasePlugin
from fastapi import APIRouter, Depends
from sqlalchemy import Column, String, Integer
from core import Base, get_db, require_role

# Define database models
class YourModel(Base):
    __tablename__ = "your_table"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)

class YourPlugin(BasePlugin):
    name = "your_plugin"
    version = "1.0.0"
    description = "Your plugin description"
    author = "Your Name"
    
    def __init__(self):
        super().__init__()
        self.router = APIRouter()
    
    def setup(self):
        """Initialize plugin resources"""
        self._setup_routes()
    
    def _setup_routes(self):
        """Define API endpoints"""
        @self.router.get("/items")
        async def list_items(db = Depends(get_db), user = Depends(require_role("viewer"))):
            items = db.query(YourModel).all()
            return items

# Export plugin class for discovery
plugin_class = YourPlugin
```

### 3. Database Migrations

Schema is managed by Alembic. Declare the plugin's tables as ORM models on the shared
`Base` (as above); `alembic/env.py` imports every plugin, so autogenerate picks them up:

```bash
alembic revision --autogenerate -m "your_plugin tables"   # review the generated file
alembic upgrade head                                       # or: python migrate.py
```

Plugins do not ship SQL files, and `BasePlugin.initialize()` does not create tables.

### 4. Add to Docker Compose (Optional)

If your plugin requires external services:

```yaml
  your-service:
    image: your/service:latest
    container_name: your-service
    environment:
      SERVICE_CONFIG: value
    ports:
      - "8890:8080"
    volumes:
      - service_data:/data
    restart: unless-stopped

volumes:
  service_data:
```

## Example: OpenTofu Executor Plugin

**Name**: `terraform_executor`
**Version**: 1.0.0
**Description** (as set in the code): "GitLab CI Terraform Executor integration for infrastructure-as-code deployments"

It registers OpenTofu executor nodes, runs OpenTofu commands on them (plan, apply,
destroy; state-changing commands need an approved change), and records each execution.

#### API Endpoints

Mounted under `/api/plugins/terraform_executor/`:

- `GET /executors` - List executors (viewer)
- `POST /executors` - Register an executor (admin)
- `GET /executors/{executor_id}` - Get executor details (viewer)
- `DELETE /executors/{executor_id}` - Delete an executor (admin)
- `POST /execute` - Execute an OpenTofu command (editor)
- `GET /executions` - List executions (viewer)
- `GET /executions/{execution_id}` - Get execution details (viewer)

#### UI Integration

The **OpenTofu Executor** page in the navigation (admin only) lists executors and lets
an admin add one. This page is part of `web/index.html`, not a plugin `web/` directory.

#### Configuration

```yaml
TERRAFORM_EXECUTOR_ADDRESS: terraform-executor:8080   # default
TERRAFORM_EXECUTOR_TOKEN: ...                         # bearer token sent to the executor, if set
```

#### Database Tables

- `terraform_executors` - Executor node registry
- `terraform_executions` - Execution records and logs

## Plugin API

### Base Plugin Class

```python
class BasePlugin(ABC):
    name: str              # Plugin identifier; also the route prefix
    version: str           # Plugin version
    description: str       # Plugin description
    author: str            # Plugin author

    @abstractmethod
    def setup(self):
        """Setup plugin resources (required)"""

    def get_info(self) -> Dict:
        """name, version, description, author, enabled, ui (from web/manifest.json)"""

    def health_check(self) -> Dict:
        """Default: {"status": "healthy", "name": ...}"""

    def get_config(self) -> Dict:
        """Default: {}"""

    def shutdown(self):
        """Cleanup resources (default: nothing)"""
```

`GET /api/plugins` and the health endpoint run `health_check()` in a thread, bounded to
6 seconds (`api/system.py`).

### Plugin Registry

Global plugin registry accessible via `plugins.registry`:

```python
from plugins import registry

# Get a plugin instance
plugin = registry.get_plugin("terraform_executor")

# List all plugins
plugins = registry.list_plugins()

# Get plugin info
info = plugin.get_info()
health = plugin.health_check()
```

## REST API

### List Plugins

```bash
GET /api/plugins
```

Response:
```json
{
  "plugins": [
    {
      "name": "terraform_executor",
      "version": "1.0.0",
      "description": "...",
      "author": "...",
      "enabled": true,
      "ui": null,
      "health": {
        "status": "healthy",
        "name": "terraform_executor"
      }
    }
  ],
  "failed": [],
  "disabled": []
}
```

Requires the viewer role.

### Plugin Health Check

```bash
GET /api/plugins/{plugin_name}/health
```

## Best Practices

1. **Naming Convention**: Use lowercase with underscores for plugin names
2. **Database Models**: Define all models in plugin.py or separate models.py
3. **API Routes**: Use descriptive endpoint names and proper HTTP methods
4. **Error Handling**: Implement proper try-except blocks and return meaningful errors
5. **Documentation**: Document your plugin's API endpoints and configuration
6. **Health Checks**: Implement meaningful health checks that verify external dependencies
7. **Cleanup**: Implement shutdown() if your plugin holds resources that need cleanup

## Troubleshooting

### Plugin Not Loading

Check logs for discovery errors:
```bash
docker compose logs app | grep -i plugin
```

Common issues:
- Missing `plugin_class` export
- Import or syntax errors in plugin.py (listed under `failed` in `GET /api/plugins`)
- Plugin turned off by `PLUGINS_ENABLED` / `PLUGINS_DISABLED` (listed under `disabled`)
- Plugin not inheriting from BasePlugin

### API Endpoints Not Working

- Verify plugin initialized: `GET /api/plugins`
- Check plugin health: `GET /api/plugins/{name}/health`
- Review plugin logs
- Verify authentication/authorization

### Database Errors

- Ensure migrations ran: `python migrate.py --status`
- Verify table exists: Connect to PostgreSQL
- Check model definitions match schema

## Examples

See existing plugins for reference:
- `plugins/terraform_executor/` - database models and API routes
- `plugins/tfdriftcheck/` - database models, API routes and a `web/` UI page

## Not implemented

- Enabling or disabling a plugin at runtime (only `PLUGINS_ENABLED` / `PLUGINS_DISABLED` at startup)
- A plugin configuration UI
- Dependencies between plugins
- Sandboxing: a plugin runs in the application process with its full access

## Contributing

To contribute a new plugin:

1. Fork the repository
2. Create plugin in `plugins/your_plugin/`
3. Add documentation to this file
4. Test plugin discovery and functionality
5. Submit pull request with:
   - Plugin code
   - Alembic revision for its tables
   - Documentation updates
   - Example configuration
   - Tests (if applicable)
