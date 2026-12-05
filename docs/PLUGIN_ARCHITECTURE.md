# Diffplane Plugin Architecture

## Overview

Diffplane now features a modular plugin architecture that allows extending functionality without modifying the core application. This enables clean separation of concerns and makes it easy to add new integrations.

## Architecture

### Plugin Discovery

Plugins are automatically discovered from the `plugins/` directory at application startup. Each plugin must:

1. Be in its own subdirectory under `plugins/`
2. Have a `plugin.py` file that defines the plugin class
3. Export a `plugin_class` variable pointing to the plugin implementation
4. Inherit from `plugins.base.BasePlugin`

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

1. **Discovery** - Application scans `plugins/` directory
2. **Registration** - Plugin classes are registered with the plugin registry
3. **Initialization** - Plugins are initialized with FastAPI app and database session
4. **Route Registration** - Plugin API routes are automatically mounted under `/api/plugins/{plugin_name}/`

## Creating a Plugin

### 1. Directory Structure

```
plugins/
├── __init__.py               # Plugin loader
├── base.py                   # Base plugin class
└── your_plugin/
    ├── __init__.py           # Plugin package
    └── plugin.py             # Plugin implementation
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

Create a migration file in `migrations/` directory:

```sql
-- Migration XXX: Your Plugin Tables
CREATE TABLE IF NOT EXISTS your_table (
    id SERIAL PRIMARY KEY,
    name VARCHAR NOT NULL
);
```

Add it to `migrate.py`:

```python
migration_files = [
    # ... existing migrations ...
    "migrations/XXX_your_plugin.sql"
]
```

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

## Available Plugins

### Terraform Executor Plugin

**Name**: `terraform_executor`  
**Version**: 1.0.0  
**Description**: GitLab CI Terraform Executor integration for infrastructure-as-code deployments

#### Features

- Register and manage Terraform executor nodes
- Execute Terraform commands (plan, apply, destroy)
- Track execution history and status
- Integration with Diffplane change management

#### API Endpoints

All endpoints are automatically mounted under `/api/plugins/terraform_executor/`:

- `GET /executors` - List all Terraform executors
- `POST /executors` - Register a new executor
- `GET /executors/{executor_id}` - Get executor details
- `DELETE /executors/{executor_id}` - Delete an executor
- `POST /execute` - Execute a Terraform command
- `GET /executions` - List Terraform executions
- `GET /executions/{execution_id}` - Get execution details

#### UI Integration

The plugin adds:
- **Terraform Executor** button in the toolbar (admin only)
- Executor management interface
- Execution history and status tracking
- Quick execute actions

#### Configuration

Set environment variable in `docker-compose.yml`:

```yaml
TERRAFORM_EXECUTOR_ADDRESS: terraform-executor:8080
```

#### Database Tables

- `terraform_executors` - Executor node registry
- `terraform_executions` - Execution records and logs

## Plugin API

### Base Plugin Class

```python
class BasePlugin(ABC):
    name: str              # Plugin identifier
    version: str           # Plugin version
    description: str       # Plugin description
    author: str            # Plugin author
    
    def setup(self):
        """Setup plugin resources (required)"""
        pass
    
    def get_info(self) -> Dict:
        """Get plugin metadata"""
        pass
    
    def health_check(self) -> Dict:
        """Check plugin health"""
        pass
    
    def shutdown(self):
        """Cleanup resources"""
        pass
```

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
      "health": {
        "status": "healthy",
        "name": "terraform_executor"
      }
    }
  ]
}
```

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

## Migration Guide

### Moving Existing Features to Plugins

To move existing functionality to a plugin:

1. Create new plugin directory structure
2. Move database models to plugin
3. Move API endpoints to plugin router
4. Create migration for tables (if new)
5. Export plugin_class
6. Test plugin discovery and initialization
7. Remove old code from main.py (optional)

Example: Moving Receptor integration to a plugin would involve:
- Create `plugins/ansible_receptor/plugin.py`
- Move ReceptorNode model
- Move receptor API endpoints to plugin router
- Keep receptor.conf and docker-compose service
- Export ReceptorPlugin class

## Troubleshooting

### Plugin Not Loading

Check logs for discovery errors:
```bash
docker compose logs app | grep -i plugin
```

Common issues:
- Missing `plugin_class` export
- Syntax errors in plugin.py
- Missing `__init__.py` in plugin directory
- Plugin not inheriting from BasePlugin

### API Endpoints Not Working

- Verify plugin initialized: `GET /api/plugins`
- Check plugin health: `GET /api/plugins/{name}/health`
- Review plugin logs
- Verify authentication/authorization

### Database Errors

- Ensure migration ran: Check `migrate.py` logs
- Verify table exists: Connect to PostgreSQL
- Check model definitions match schema

## Examples

See existing plugins for reference:
- `plugins/terraform_executor/` - Full-featured plugin with database models, API routes, and UI integration

## Future Enhancements

Planned plugin capabilities:
- Plugin configuration UI
- Plugin enable/disable at runtime
- Plugin dependency management
- Plugin marketplace/registry
- Hot reload during development
- Plugin sandboxing and security controls

## Contributing

To contribute a new plugin:

1. Fork the repository
2. Create plugin in `plugins/your_plugin/`
3. Add documentation to this file
4. Test plugin discovery and functionality
5. Submit pull request with:
   - Plugin code
   - Migration files
   - Documentation updates
   - Example configuration
   - Tests (if applicable)
