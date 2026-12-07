"""
Secret Manager Clients

Client implementations for various secret backends.
Provides WRITE-ONLY access (no reading of secrets).
AWS Secrets Manager is the primary backend; Vault, Azure and GCP are also
available but are not exercised by the test suites.
"""
import os
import json
import asyncio
import logging
from typing import Dict, Any, Optional, List
from datetime import datetime
from abc import ABC, abstractmethod
import httpx

logger = logging.getLogger(__name__)


def secrets_tls_verify():
    """httpx `verify` for secret backends reached over HTTP (Vault): on by default.

    SECRETS_VERIFY_TLS=false disables verification; SECRETS_CA_BUNDLE names a CA
    file to verify against (for a private CA).
    """
    if os.getenv("SECRETS_VERIFY_TLS", "true").strip().lower() in ("false", "0", "no", "off"):
        return False
    ca_bundle = os.getenv("SECRETS_CA_BUNDLE", "").strip()
    return ca_bundle or True


def vault_secret_path(secret_path: str, allow_empty: bool = False) -> str:
    """A secret path safe to put into a Vault API URL.

    Refuses `..`/`.` segments, a leading `/`, empty segments (`a//b`) and URL
    metacharacters, so a caller cannot step out of the mount (e.g. to
    sys/ or another mount) or reshape the request. A single trailing `/` is
    accepted when listing a folder.
    """
    if secret_path is None:
        secret_path = ""
    if not isinstance(secret_path, str):
        raise ValueError("Secret path must be a string")
    if secret_path == "":
        if allow_empty:
            return ""
        raise ValueError("Secret path must not be empty")
    if secret_path.startswith("/"):
        raise ValueError("Secret path must not start with '/'")
    if any(c in secret_path for c in "?#%\\") or any(ord(c) < 32 for c in secret_path):
        raise ValueError("Secret path contains characters that are not allowed")
    path = secret_path[:-1] if allow_empty and secret_path.endswith("/") else secret_path
    segments = path.split("/")
    if any(seg == "" for seg in segments):
        raise ValueError("Secret path must not contain empty segments")
    if any(seg in ("..", ".") for seg in segments):
        raise ValueError("Secret path must not contain '.' or '..' segments")
    return secret_path


class SecretManagerClient(ABC):
    """Base class for secret manager clients"""
    
    @abstractmethod
    async def rotate_secret(
        self,
        secret_path: str,
        new_value: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Rotate a secret (write new value).
        Does NOT return the secret value.
        
        Args:
            secret_path: Path to the secret
            new_value: New secret value (if None, auto-generate)
            metadata: Additional metadata to store
        
        Returns:
            Dict with rotation status (without secret value)
        """
        pass
    
    @abstractmethod
    async def secret_exists(self, secret_path: str) -> bool:
        """Check if a secret exists (without reading its value)"""
        pass
    
    @abstractmethod
    async def list_secrets(self, path_prefix: str = "") -> List[str]:
        """List secret paths (without reading values)"""
        pass
    
    @abstractmethod
    async def delete_secret(self, secret_path: str) -> bool:
        """Delete a secret"""
        pass


class VaultClient(SecretManagerClient):
    """HashiCorp Vault client"""
    
    def __init__(
        self,
        vault_addr: str,
        vault_token: str,
        mount_point: str = "secret",
        namespace: Optional[str] = None
    ):
        self.vault_addr = vault_addr.rstrip('/')
        self.vault_token = vault_token
        self.mount_point = mount_point
        self.namespace = namespace
        self.headers = {
            "X-Vault-Token": vault_token,
            "Content-Type": "application/json"
        }
        if namespace:
            self.headers["X-Vault-Namespace"] = namespace
    
    async def rotate_secret(
        self,
        secret_path: str,
        new_value: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Write/update a secret in Vault"""
        
        # Auto-generate if not provided
        if new_value is None:
            import secrets
            new_value = secrets.token_urlsafe(32)
        
        # Prepare data
        data = {
            "data": {
                "value": new_value,
                "rotated_at": datetime.utcnow().isoformat(),
                "rotated_by": "diffplane"
            }
        }
        
        if metadata:
            data["data"]["metadata"] = metadata
        
        # Write to Vault (KV v2)
        path = vault_secret_path(secret_path)
        url = f"{self.vault_addr}/v1/{self.mount_point}/data/{path}"
        
        async with httpx.AsyncClient(verify=secrets_tls_verify()) as client:
            response = await client.post(
                url,
                headers=self.headers,
                json=data,
                timeout=30.0
            )
            response.raise_for_status()
            result = response.json()
        
        logger.info(f"Rotated Vault secret: {secret_path}")
        
        # Return status WITHOUT the secret value
        return {
            "success": True,
            "secret_path": secret_path,
            "version": result.get("data", {}).get("version"),
            "rotated_at": datetime.utcnow().isoformat(),
            "backend": "vault"
        }
    
    async def secret_exists(self, secret_path: str) -> bool:
        """Check if secret exists"""
        path = vault_secret_path(secret_path)
        url = f"{self.vault_addr}/v1/{self.mount_point}/metadata/{path}"
        
        try:
            async with httpx.AsyncClient(verify=secrets_tls_verify()) as client:
                response = await client.get(
                    url,
                    headers=self.headers,
                    timeout=10.0
                )
                return response.status_code == 200
        except Exception as e:
            logger.error(f"Failed to check secret existence: {e}")
            return False
    
    async def list_secrets(self, path_prefix: str = "") -> List[str]:
        """List secrets at a path"""
        path = vault_secret_path(path_prefix, allow_empty=True)
        url = f"{self.vault_addr}/v1/{self.mount_point}/metadata/{path}"
        
        try:
            async with httpx.AsyncClient(verify=secrets_tls_verify()) as client:
                response = await client.request(
                    "LIST",
                    url,
                    headers=self.headers,
                    timeout=30.0
                )
                response.raise_for_status()
                result = response.json()
                return result.get("data", {}).get("keys", [])
        except Exception as e:
            logger.error(f"Failed to list secrets: {e}")
            return []
    
    async def delete_secret(self, secret_path: str) -> bool:
        """Delete a secret"""
        path = vault_secret_path(secret_path)
        url = f"{self.vault_addr}/v1/{self.mount_point}/metadata/{path}"
        
        try:
            async with httpx.AsyncClient(verify=secrets_tls_verify()) as client:
                response = await client.delete(
                    url,
                    headers=self.headers,
                    timeout=30.0
                )
                response.raise_for_status()
                logger.info(f"Deleted Vault secret: {secret_path}")
                return True
        except Exception as e:
            logger.error(f"Failed to delete secret: {e}")
            return False


class AWSSecretsManagerClient(SecretManagerClient):
    """AWS Secrets Manager client.

    Credentials come from the backend config when given, otherwise from boto3's
    default chain (environment, shared profile, IAM role) -- prefer the latter in
    production so no keys are stored in the database. `endpoint_url` points the
    client at a local emulator such as LocalStack; AWS_ENDPOINT_URL is honoured too.

    boto3 is synchronous, so every call runs in a worker thread rather than
    blocking the event loop for the length of an AWS round trip.
    """

    def __init__(
        self,
        region: str,
        access_key_id: Optional[str] = None,
        secret_access_key: Optional[str] = None,
        session_token: Optional[str] = None,
        endpoint_url: Optional[str] = None,
        recovery_window_days: int = 30,
    ):
        import boto3

        if not 7 <= recovery_window_days <= 30:
            raise ValueError("recovery_window_days must be between 7 and 30")

        self.region = region
        self.recovery_window_days = recovery_window_days
        self.client = boto3.client(
            "secretsmanager",
            region_name=region,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            aws_session_token=session_token,
            endpoint_url=endpoint_url or os.getenv("AWS_ENDPOINT_URL") or None,
        )

    async def _call(self, operation: str, **kwargs) -> Dict[str, Any]:
        return await asyncio.to_thread(getattr(self.client, operation), **kwargs)

    async def rotate_secret(
        self,
        secret_path: str,
        new_value: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Write a new version of an existing secret.

        A missing secret is an error, not something to create: discovered paths can
        be Terraform addresses or typos, and silently creating a secret under such a
        name would report a rotation that changed nothing the workload reads.
        """
        if new_value is None:
            import secrets
            new_value = secrets.token_urlsafe(32)

        try:
            response = await self._call(
                "put_secret_value", SecretId=secret_path, SecretString=new_value
            )
        except self.client.exceptions.ResourceNotFoundException:
            raise LookupError(f"AWS secret not found: {secret_path}")

        logger.info(f"Rotated AWS secret: {secret_path}")
        return {
            "success": True,
            "secret_path": secret_path,
            "version_id": response.get("VersionId"),
            "arn": response.get("ARN"),
            "rotated_at": datetime.utcnow().isoformat(),
            "backend": "aws"
        }

    async def secret_exists(self, secret_path: str) -> bool:
        """Check if AWS secret exists. Errors other than not-found propagate."""
        try:
            await self._call("describe_secret", SecretId=secret_path)
            return True
        except self.client.exceptions.ResourceNotFoundException:
            return False

    async def list_secrets(self, path_prefix: str = "") -> List[str]:
        """List AWS secret names.

        Errors propagate: backend registration uses this as its connection test, and
        swallowing them let a backend with bad credentials register successfully.
        """
        kwargs = {}
        if path_prefix:
            # The `name` filter is a server-side prefix match.
            kwargs["Filters"] = [{"Key": "name", "Values": [path_prefix]}]

        def collect() -> List[str]:
            names = []
            for page in self.client.get_paginator("list_secrets").paginate(**kwargs):
                names.extend(s["Name"] for s in page["SecretList"])
            return names

        names = await asyncio.to_thread(collect)
        return [n for n in names if n.startswith(path_prefix)]

    async def delete_secret(self, secret_path: str) -> bool:
        """Schedule the secret for deletion.

        Deletion keeps AWS's recovery window (restore-secret can undo it) instead of
        forcing immediate, unrecoverable removal.
        """
        try:
            await self._call(
                "delete_secret",
                SecretId=secret_path,
                RecoveryWindowInDays=self.recovery_window_days,
            )
        except self.client.exceptions.ResourceNotFoundException:
            return False
        logger.info(
            f"Scheduled AWS secret for deletion in {self.recovery_window_days} days: {secret_path}"
        )
        return True


class AzureKeyVaultClient(SecretManagerClient):
    """Azure Key Vault client"""
    
    def __init__(
        self,
        vault_url: str,
        credential: Optional[Any] = None
    ):
        self.vault_url = vault_url.rstrip('/')
        
        # Use azure-keyvault-secrets if available
        try:
            from azure.keyvault.secrets import SecretClient
            from azure.identity import DefaultAzureCredential
            
            if credential is None:
                credential = DefaultAzureCredential()
            
            self.client = SecretClient(vault_url=vault_url, credential=credential)
        except ImportError:
            logger.warning("azure-keyvault-secrets not installed")
            self.client = None
    
    async def rotate_secret(
        self,
        secret_path: str,
        new_value: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Rotate Azure Key Vault secret"""
        
        if new_value is None:
            import secrets
            new_value = secrets.token_urlsafe(32)
        
        if self.client:
            try:
                # Set secret (creates or updates)
                secret = self.client.set_secret(
                    name=secret_path,
                    value=new_value,
                    tags=metadata or {}
                )
                
                logger.info(f"Rotated Azure secret: {secret_path}")
                
                return {
                    "success": True,
                    "secret_path": secret_path,
                    "version": secret.properties.version,
                    "rotated_at": datetime.utcnow().isoformat(),
                    "backend": "azure"
                }
            except Exception as e:
                logger.error(f"Failed to rotate Azure secret: {e}")
                raise
        else:
            raise NotImplementedError("azure-keyvault-secrets required for Azure Key Vault")
    
    async def secret_exists(self, secret_path: str) -> bool:
        """Check if Azure secret exists"""
        if self.client:
            try:
                self.client.get_secret(secret_path)
                return True
            except Exception:
                return False
        return False
    
    async def list_secrets(self, path_prefix: str = "") -> List[str]:
        """List Azure secrets"""
        if self.client:
            try:
                secrets = []
                for secret_properties in self.client.list_properties_of_secrets():
                    name = secret_properties.name
                    if not path_prefix or name.startswith(path_prefix):
                        secrets.append(name)
                return secrets
            except Exception as e:
                logger.error(f"Failed to list Azure secrets: {e}")
                return []
        return []
    
    async def delete_secret(self, secret_path: str) -> bool:
        """Delete Azure secret"""
        if self.client:
            try:
                poller = self.client.begin_delete_secret(secret_path)
                poller.wait()
                logger.info(f"Deleted Azure secret: {secret_path}")
                return True
            except Exception as e:
                logger.error(f"Failed to delete Azure secret: {e}")
                return False
        return False


class GCPSecretManagerClient(SecretManagerClient):
    """GCP Secret Manager client"""
    
    def __init__(
        self,
        project_id: str,
        credentials: Optional[Any] = None
    ):
        self.project_id = project_id
        
        # Use google-cloud-secret-manager if available
        try:
            from google.cloud import secretmanager
            
            self.client = secretmanager.SecretManagerServiceClient(
                credentials=credentials
            )
        except ImportError:
            logger.warning("google-cloud-secret-manager not installed")
            self.client = None
    
    async def rotate_secret(
        self,
        secret_path: str,
        new_value: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Rotate GCP secret"""
        
        if new_value is None:
            import secrets
            new_value = secrets.token_urlsafe(32)
        
        if self.client:
            try:
                # Parent resource
                parent = f"projects/{self.project_id}/secrets/{secret_path}"
                
                # Add secret version
                response = self.client.add_secret_version(
                    request={
                        "parent": parent,
                        "payload": {"data": new_value.encode("UTF-8")}
                    }
                )
                
                logger.info(f"Rotated GCP secret: {secret_path}")
                
                return {
                    "success": True,
                    "secret_path": secret_path,
                    "version": response.name,
                    "rotated_at": datetime.utcnow().isoformat(),
                    "backend": "gcp"
                }
            except Exception as e:
                logger.error(f"Failed to rotate GCP secret: {e}")
                raise
        else:
            raise NotImplementedError("google-cloud-secret-manager required for GCP")
    
    async def secret_exists(self, secret_path: str) -> bool:
        """Check if GCP secret exists"""
        if self.client:
            try:
                name = f"projects/{self.project_id}/secrets/{secret_path}"
                self.client.get_secret(request={"name": name})
                return True
            except Exception:
                return False
        return False
    
    async def list_secrets(self, path_prefix: str = "") -> List[str]:
        """List GCP secrets"""
        if self.client:
            try:
                parent = f"projects/{self.project_id}"
                secrets = []
                
                for secret in self.client.list_secrets(request={"parent": parent}):
                    name = secret.name.split('/')[-1]
                    if not path_prefix or name.startswith(path_prefix):
                        secrets.append(name)
                
                return secrets
            except Exception as e:
                logger.error(f"Failed to list GCP secrets: {e}")
                return []
        return []
    
    async def delete_secret(self, secret_path: str) -> bool:
        """Delete GCP secret"""
        if self.client:
            try:
                name = f"projects/{self.project_id}/secrets/{secret_path}"
                self.client.delete_secret(request={"name": name})
                logger.info(f"Deleted GCP secret: {secret_path}")
                return True
            except Exception as e:
                logger.error(f"Failed to delete GCP secret: {e}")
                return False
        return False


class SecretManagerFactory:
    """Factory for creating secret manager clients"""
    
    @staticmethod
    def create_client(backend_type: str, config: Dict[str, Any]) -> SecretManagerClient:
        """Create a secret manager client based on type"""
        
        if backend_type == "vault":
            return VaultClient(
                vault_addr=config["vault_addr"],
                vault_token=config["vault_token"],
                mount_point=config.get("mount_point", "secret"),
                namespace=config.get("namespace")
            )
        
        elif backend_type == "aws":
            return AWSSecretsManagerClient(
                region=config["region"],
                access_key_id=config.get("access_key_id"),
                secret_access_key=config.get("secret_access_key"),
                session_token=config.get("session_token"),
                endpoint_url=config.get("endpoint_url"),
                recovery_window_days=int(config.get("recovery_window_days", 30)),
            )
        
        elif backend_type == "azure":
            return AzureKeyVaultClient(
                vault_url=config["vault_url"],
                credential=config.get("credential")
            )
        
        elif backend_type == "gcp":
            return GCPSecretManagerClient(
                project_id=config["project_id"],
                credentials=config.get("credentials")
            )
        
        else:
            raise ValueError(f"Unsupported backend type: {backend_type}")
