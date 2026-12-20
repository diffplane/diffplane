"""
ArgoCD Plugin for Diffplane

Integrates ArgoCD for GitOps-based continuous delivery.
Provides application management, sync operations, and repository management.
"""
import os
import logging
from typing import Dict, List, Optional, Any
from datetime import datetime, timedelta
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, SecretStr

from plugins.base import BasePlugin
from core import get_db, require_role

logger = logging.getLogger(__name__)


def _env_bool(name: str) -> Optional[bool]:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


def argocd_tls_verify():
    """httpx `verify` for ArgoCD: on by default.

    ARGOCD_VERIFY_TLS=false turns verification off; ARGOCD_INSECURE=true is kept as
    its inverse alias (ARGOCD_VERIFY_TLS wins when both are set). ARGOCD_CA_BUNDLE
    names a CA file to verify against (for a private CA).
    """
    verify = _env_bool("ARGOCD_VERIFY_TLS")
    if verify is None:
        insecure = _env_bool("ARGOCD_INSECURE")
        verify = not insecure if insecure is not None else True
    if not verify:
        return False
    ca_bundle = os.getenv("ARGOCD_CA_BUNDLE", "").strip()
    return ca_bundle or True


def direct_sync_allowed() -> bool:
    """Break-glass: real syncs outside the change deployment flow (admins only)."""
    return _env_bool("ARGOCD_ALLOW_DIRECT_SYNC") is True


def _audit(db, user, action, resource_id, details, status="success", reason=None):
    """Write an audit record; refusals use log_denial, failures log_failure."""
    from audit_log import AuditLogger
    audit = AuditLogger(db)
    common = dict(actor=user.get("username"), action=action, actor_role=user.get("role"),
                  resource_type="argocd_application", resource_id=resource_id, details=dict(details))
    if status == "denied":
        audit.log_denial(reason=reason, **common)
    elif status == "failure":
        audit.log_failure(error=reason, **common)
    else:
        audit.log_success(**common)

# ArgoCD Client

class RepositoryIn(BaseModel):
    repo_url: str
    username: Optional[str] = None
    password: Optional[SecretStr] = None
    ssh_private_key: Optional[SecretStr] = None
    insecure: bool = False

class ArgoCDClient:
    """Client for interacting with ArgoCD API"""
    
    def __init__(
        self,
        server_url: str,
        admin_password: str,
        username: str = "admin",
        insecure: bool = False,
        verify=None
    ):
        """Initialize ArgoCD client.

        `verify` is the httpx verify setting (True, False or a CA bundle path); when
        omitted it is `not insecure`. TLS verification is on by default.
        """
        # Accept a bare host:port as well as a full URL. A bare host is assumed to
        # be HTTPS; give an explicit http:// URL for a plain-HTTP server.
        server_url = server_url.rstrip('/')
        if not server_url.startswith(("http://", "https://")):
            server_url = f"https://{server_url}"
        self.server_url = server_url
        self.username = username
        self.admin_password = admin_password
        self.verify = (not insecure) if verify is None else verify
        self.insecure = self.verify is False
        self.token: Optional[str] = None
        self.token_expires_at: Optional[datetime] = None
        
        logger.info(f"Initialized ArgoCD client for {self.server_url}")
    
    async def _ensure_authenticated(self):
        """Ensure we have a valid authentication token"""
        if self.token and self.token_expires_at:
            if datetime.now() < self.token_expires_at:
                return
        await self._login()
    
    async def _login(self):
        """Authenticate with ArgoCD and get a token"""
        try:
            async with httpx.AsyncClient(verify=self.verify) as client:
                response = await client.post(
                    f"{self.server_url}/api/v1/session",
                    json={
                        "username": self.username,
                        "password": self.admin_password
                    },
                    timeout=30.0
                )
                
                if response.status_code == 200:
                    data = response.json()
                    self.token = data.get("token")
                    self.token_expires_at = datetime.now() + timedelta(hours=23)
                    logger.info("Successfully authenticated with ArgoCD")
                else:
                    logger.error(f"ArgoCD authentication failed: {response.status_code}")
                    raise Exception(f"ArgoCD authentication failed: {response.status_code}")
        except Exception as e:
            logger.error(f"Error authenticating with ArgoCD: {e}")
            raise
    
    async def _request(
        self,
        method: str,
        path: str,
        json_data: Optional[Dict] = None,
        params: Optional[Dict] = None
    ) -> Dict:
        """Make an authenticated request to ArgoCD API"""
        await self._ensure_authenticated()
        
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        
        url = f"{self.server_url}{path}"
        
        try:
            async with httpx.AsyncClient(verify=self.verify, timeout=30.0) as client:
                response = await client.request(
                    method=method,
                    url=url,
                    json=json_data,
                    params=params,
                    headers=headers
                )
                
                if response.status_code in (200, 201):
                    return response.json() if response.text else {}
                else:
                    logger.error(f"ArgoCD API error: {response.status_code} - {response.text}")
                    raise Exception(f"ArgoCD API error: {response.status_code}")
        except Exception as e:
            logger.error(f"Error making request to ArgoCD: {e}")
            raise
    
    async def get_application(self, app_name: str) -> Optional[Dict]:
        """Get an ArgoCD application by name"""
        try:
            return await self._request("GET", f"/api/v1/applications/{app_name}")
        except Exception as e:
            if "404" in str(e):
                return None
            raise
    
    async def list_applications(self, project: Optional[str] = None) -> List[Dict]:
        """List all ArgoCD applications"""
        try:
            params = {}
            if project:
                params["project"] = project
            result = await self._request("GET", "/api/v1/applications", params=params)
            return result.get("items", [])
        except Exception as e:
            logger.error(f"Error listing applications: {e}")
            return []
    
    async def create_application(
        self,
        name: str,
        repo_url: str,
        path: str,
        destination_server: str = "https://kubernetes.default.svc",
        destination_namespace: str = "default",
        project: str = "default",
        auto_sync: bool = False,
        prune: bool = False,
        self_heal: bool = False,
        revision: str = "HEAD"
    ) -> Dict:
        """Create a new ArgoCD application"""
        app_spec = {
            "apiVersion": "argoproj.io/v1alpha1",
            "kind": "Application",
            "metadata": {
                "name": name,
                "namespace": "argocd"
            },
            "spec": {
                "project": project,
                "source": {
                    "repoURL": repo_url,
                    "path": path,
                    "targetRevision": revision
                },
                "destination": {
                    "server": destination_server,
                    "namespace": destination_namespace
                }
            }
        }
        
        if auto_sync:
            app_spec["spec"]["syncPolicy"] = {
                "automated": {
                    "prune": prune,
                    "selfHeal": self_heal
                }
            }
        
        logger.info(f"Creating ArgoCD application: {name}")
        return await self._request("POST", "/api/v1/applications", json_data=app_spec)
    
    async def delete_application(self, name: str, cascade: bool = True) -> Dict:
        """Delete an ArgoCD application"""
        params = {"cascade": str(cascade).lower()}
        logger.info(f"Deleting ArgoCD application: {name}")
        return await self._request("DELETE", f"/api/v1/applications/{name}", params=params)
    
    async def sync_application(
        self,
        name: str,
        revision: Optional[str] = None,
        prune: bool = False,
        dry_run: bool = False,
        resources: Optional[List[Dict]] = None
    ) -> Dict:
        """Trigger a sync for an ArgoCD application"""
        sync_request = {
            "revision": revision or "HEAD",
            "prune": prune,
            "dryRun": dry_run
        }
        
        if resources:
            sync_request["resources"] = resources
        
        logger.info(f"Syncing ArgoCD application: {name}")
        return await self._request(
            "POST",
            f"/api/v1/applications/{name}/sync",
            json_data=sync_request
        )
    
    async def get_application_status(self, name: str) -> Dict:
        """Get the sync and health status of an application"""
        app = await self.get_application(name)
        if not app:
            return {"error": "Application not found"}
        
        status = app.get("status", {})
        return {
            "sync_status": status.get("sync", {}).get("status"),
            "health_status": status.get("health", {}).get("status"),
            "sync_revision": status.get("sync", {}).get("revision"),
            "resources": status.get("resources", []),
            "conditions": status.get("conditions", []),
            "operation_state": status.get("operationState", {})
        }
    
    async def get_application_history(self, name: str) -> List[Dict]:
        """Get deployment history for an application"""
        app = await self.get_application(name)
        if not app:
            return []
        return app.get("status", {}).get("history", [])
    
    async def create_repository(
        self,
        repo_url: str,
        repo_type: str = "git",
        username: Optional[str] = None,
        password: Optional[str] = None,
        ssh_private_key: Optional[str] = None,
        insecure: bool = False
    ) -> Dict:
        """Register a git repository with ArgoCD"""
        repo_spec = {
            "repo": repo_url,
            "type": repo_type,
            "insecure": insecure
        }
        
        if username and password:
            repo_spec["username"] = username
            repo_spec["password"] = password
        
        if ssh_private_key:
            repo_spec["sshPrivateKey"] = ssh_private_key
        
        logger.info(f"Registering repository with ArgoCD: {repo_url}")
        return await self._request("POST", "/api/v1/repositories", json_data=repo_spec)
    
    async def list_repositories(self) -> List[Dict]:
        """List all registered repositories"""
        try:
            result = await self._request("GET", "/api/v1/repositories")
            return result.get("items", [])
        except Exception as e:
            logger.error(f"Error listing repositories: {e}")
            return []
    
    async def health_check(self) -> Dict:
        """Check ArgoCD server health"""
        try:
            async with httpx.AsyncClient(verify=self.verify, timeout=10.0) as client:
                response = await client.get(f"{self.server_url}/healthz")
                return {
                    "healthy": response.status_code == 200,
                    "status_code": response.status_code
                }
        except Exception as e:
            logger.error(f"ArgoCD health check failed: {e}")
            return {"healthy": False, "error": str(e)}

# Plugin Implementation
class ArgoCDPlugin(BasePlugin):
    """ArgoCD Plugin"""
    
    name = "argocd"
    version = "1.0.0"
    description = "ArgoCD integration for GitOps-based continuous delivery"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.argocd_client = None
        self.server_url = None
        self.router = APIRouter()
        
    def setup(self):
        """Setup ArgoCD plugin"""
        # Get ArgoCD configuration from environment
        self.server_url = os.getenv("ARGOCD_SERVER", "http://argocd-server:8080")
        # No default password: without one the plugin stays unconfigured (routes
        # answer 503, health reports unconfigured) rather than trying admin123.
        admin_password = os.getenv("ARGOCD_ADMIN_PASSWORD", "")
        username = os.getenv("ARGOCD_USERNAME", "admin")
        self.verify = argocd_tls_verify()

        if not admin_password:
            self.argocd_client = None
            logger.warning("ArgoCD plugin unconfigured: ARGOCD_ADMIN_PASSWORD is not set")
        else:
            self.argocd_client = ArgoCDClient(
                server_url=self.server_url,
                admin_password=admin_password,
                username=username,
                verify=self.verify
            )
            # Use the client's normalised URL so health checks and reporting agree
            # with what requests actually target.
            self.server_url = self.argocd_client.server_url
            if self.verify is False:
                logger.warning("ArgoCD TLS verification is disabled (ARGOCD_VERIFY_TLS=false / ARGOCD_INSECURE=true)")
            logger.info(f"ArgoCD plugin initialized (server: {self.server_url})")
        
        # Setup API routes
        self._setup_routes()
    
    def _client(self) -> "ArgoCDClient":
        if self.argocd_client is None:
            raise HTTPException(status_code=503, detail="ArgoCD is not configured (ARGOCD_ADMIN_PASSWORD is not set)")
        return self.argocd_client

    def _setup_routes(self):
        """Setup API routes for ArgoCD"""
        
        @self.router.get("/health")
        async def argocd_health(user = Depends(require_role("viewer"))):
            """Check ArgoCD server health"""
            client = self._client()
            try:
                health = await client.health_check()
                return health
            except Exception as e:
                logger.error(f"ArgoCD health check failed: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.get("/applications")
        async def list_applications(
            project: Optional[str] = None,
            user = Depends(require_role("viewer"))
        ):
            """List all ArgoCD applications"""
            client = self._client()
            try:
                apps = await client.list_applications(project=project)
                return {"applications": apps}
            except Exception as e:
                logger.error(f"Error listing applications: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.get("/applications/{app_name}")
        async def get_application(
            app_name: str,
            user = Depends(require_role("viewer"))
        ):
            """Get details of a specific ArgoCD application"""
            client = self._client()
            try:
                app = await client.get_application(app_name)
                if not app:
                    raise HTTPException(status_code=404, detail="Application not found")
                return app
            except HTTPException:
                raise
            except Exception as e:
                logger.error(f"Error getting application: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.get("/applications/{app_name}/status")
        async def get_application_status(
            app_name: str,
            user = Depends(require_role("viewer"))
        ):
            """Get sync and health status of an ArgoCD application"""
            client = self._client()
            try:
                status = await client.get_application_status(app_name)
                return status
            except Exception as e:
                logger.error(f"Error getting application status: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.get("/applications/{app_name}/history")
        async def get_application_history(
            app_name: str,
            user = Depends(require_role("viewer"))
        ):
            """Get deployment history for an ArgoCD application"""
            client = self._client()
            try:
                history = await client.get_application_history(app_name)
                return {"history": history}
            except Exception as e:
                logger.error(f"Error getting application history: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.post("/applications/{app_name}/sync")
        async def sync_application(
            app_name: str,
            revision: Optional[str] = None,
            prune: bool = False,
            dry_run: bool = False,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Trigger a sync for an ArgoCD application.

            A dry run is open to editors. A real sync deploys, so it goes through the
            change deployment flow (POST /api/changes/{id}/deploy), which enforces
            approval. ARGOCD_ALLOW_DIRECT_SYNC=true permits a direct sync by an admin
            as an audited break-glass action.
            """
            from audit_log import AuditAction
            details = {"revision": revision, "prune": prune, "dry_run": dry_run}
            if not dry_run:
                if not direct_sync_allowed():
                    reason = ("A real ArgoCD sync deploys without an approved change. Deploy through "
                              "the change deployment flow: POST /api/changes/{id}/deploy. "
                              "(Only dry_run=true syncs are allowed here.)")
                    _audit(db, user, AuditAction.ARGOCD_SYNC, app_name, details, "denied", reason)
                    raise HTTPException(status_code=403, detail=reason)
                if user.get("role") != "admin":
                    reason = "Direct ArgoCD sync (ARGOCD_ALLOW_DIRECT_SYNC) is break-glass and requires an admin."
                    _audit(db, user, AuditAction.ARGOCD_SYNC, app_name, details, "denied", reason)
                    raise HTTPException(status_code=403, detail=reason)
                details["break_glass"] = True
                logger.warning(f"Break-glass direct ArgoCD sync of {app_name} by {user.get('username')}")
            client = self._client()
            try:
                result = await client.sync_application(
                    name=app_name,
                    revision=revision,
                    prune=prune,
                    dry_run=dry_run
                )
            except Exception as e:
                logger.error(f"Error syncing application: {e}")
                _audit(db, user, AuditAction.ARGOCD_SYNC, app_name, details, "failure", str(e))
                raise HTTPException(status_code=500, detail=str(e))
            _audit(db, user, AuditAction.ARGOCD_SYNC, app_name, details)
            return result
        
        @self.router.post("/applications")
        async def create_application(
            name: str,
            repo_url: str,
            path: str,
            destination_namespace: str = "default",
            destination_server: str = "https://kubernetes.default.svc",
            project: str = "default",
            auto_sync: bool = False,
            revision: str = "HEAD",
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Create a new ArgoCD application"""
            from audit_log import AuditAction
            details = {"repo_url": repo_url, "path": path, "project": project, "revision": revision,
                       "destination_server": destination_server,
                       "destination_namespace": destination_namespace, "auto_sync": auto_sync}
            client = self._client()
            try:
                result = await client.create_application(
                    name=name,
                    repo_url=repo_url,
                    path=path,
                    destination_server=destination_server,
                    destination_namespace=destination_namespace,
                    project=project,
                    auto_sync=auto_sync,
                    revision=revision
                )
            except Exception as e:
                logger.error(f"Error creating application: {e}")
                _audit(db, user, AuditAction.ARGOCD_APP_CREATE, name, details, "failure", str(e))
                raise HTTPException(status_code=500, detail=str(e))
            _audit(db, user, AuditAction.ARGOCD_APP_CREATE, name, details)
            return result
        
        @self.router.delete("/applications/{app_name}")
        async def delete_application(
            app_name: str,
            cascade: bool = True,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete an ArgoCD application"""
            from audit_log import AuditAction
            details = {"cascade": cascade}
            client = self._client()
            try:
                result = await client.delete_application(app_name, cascade=cascade)
            except Exception as e:
                logger.error(f"Error deleting application: {e}")
                _audit(db, user, AuditAction.ARGOCD_APP_DELETE, app_name, details, "failure", str(e))
                raise HTTPException(status_code=500, detail=str(e))
            _audit(db, user, AuditAction.ARGOCD_APP_DELETE, app_name, details)
            return result
        
        @self.router.get("/repositories")
        async def list_repositories(user = Depends(require_role("viewer"))):
            """List all registered ArgoCD repositories"""
            client = self._client()
            try:
                repos = await client.list_repositories()
                return {"repositories": repos}
            except Exception as e:
                logger.error(f"Error listing repositories: {e}")
                raise HTTPException(status_code=500, detail=str(e))
        
        @self.router.post("/repositories")
        async def create_repository(
            body: RepositoryIn,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a new repository with ArgoCD. A JSON body: as query parameters,
            the password and SSH key ended up in access and proxy logs."""
            from audit_log import AuditLogger
            repo_url, username, insecure = body.repo_url, body.username, body.insecure
            password = body.password.get_secret_value() if body.password else None
            ssh_private_key = body.ssh_private_key.get_secret_value() if body.ssh_private_key else None
            # Credentials are never written to the audit log, only whether they were given.
            details = {"repo_url": repo_url, "insecure": insecure, "username": username,
                       "password_supplied": bool(password), "ssh_key_supplied": bool(ssh_private_key)}
            audit = AuditLogger(db)
            client = self._client()
            try:
                result = await client.create_repository(
                    repo_url=repo_url,
                    username=username,
                    password=password,
                    ssh_private_key=ssh_private_key,
                    insecure=insecure
                )
            except Exception as e:
                logger.error(f"Error creating repository: {e}")
                audit.log_failure(actor=user.get("username"), action="argocd.repository.create", error=str(e),
                                  actor_role=user.get("role"), resource_type="argocd_repository",
                                  resource_id=repo_url, details=dict(details))
                raise HTTPException(status_code=500, detail=str(e))
            audit.log_success(actor=user.get("username"), action="argocd.repository.create",
                              actor_role=user.get("role"), resource_type="argocd_repository",
                              resource_id=repo_url, details=details)
            return result
    
    def get_argocd_client(self) -> ArgoCDClient:
        """Get the ArgoCD client instance"""
        return self.argocd_client
    
    def health_check(self) -> Dict[str, Any]:
        """Check whether the ArgoCD server is actually reachable.

        This used to return "healthy" unconditionally without making a request, so an
        unreachable or misconfigured server still reported healthy.
        """
        import httpx

        base = {"name": self.name, "server_url": self.server_url}
        if self.argocd_client is None:
            return {**base, "status": "unconfigured", "error": "ARGOCD_ADMIN_PASSWORD is not set"}
        try:
            with httpx.Client(verify=self.argocd_client.verify, timeout=5.0) as client:
                response = client.get(f"{self.server_url}/healthz")
            if response.status_code == 200:
                return {**base, "status": "healthy"}
            return {**base, "status": "unhealthy", "status_code": response.status_code}
        except Exception as e:
            return {**base, "status": "unhealthy", "error": str(e)}

# Export plugin class for discovery
plugin_class = ArgoCDPlugin
