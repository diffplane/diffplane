"""
OPA (Open Policy Agent) Client Integration for Diffplane

This module provides integration with OPA for policy-based decision making.
Policies control change approval, risk assessment, and deployment windows.

Author: Diffplane
"""

import asyncio
import os
import json
import logging
from contextlib import asynccontextmanager
from typing import Dict, List, Optional, Any
from datetime import datetime
import httpx

logger = logging.getLogger(__name__)


class OPAClient:
    """Client for interacting with Open Policy Agent"""
    
    def __init__(
        self,
        server_url: str = "http://localhost:8181",
        timeout: float = 5.0
    ):
        """
        Initialize OPA client
        
        Args:
            server_url: OPA server URL (default: http://localhost:8181)
            timeout: Request timeout in seconds
        """
        self.server_url = server_url.rstrip('/')
        self.timeout = timeout
        # OPA's REST API has no authentication by default: anyone who reaches it can
        # replace policies or data. Run OPA with --authentication=token
        # --authorization=basic and policies/system/authz.rego, and give both sides
        # the same OPA_TOKEN.
        token = os.getenv("OPA_TOKEN", "").strip()
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http: Optional[httpx.AsyncClient] = None
        self._http_loop = None
        logger.info(f"Initialized OPA client for {self.server_url}")

    @asynccontextmanager
    async def _session(self):
        """One connection pool for every policy decision, instead of a TCP (and TLS)
        handshake per call. Kept per event loop: an httpx client cannot be shared
        between loops (tests and tools run their own)."""
        loop = asyncio.get_running_loop()
        if self._http is None or self._http.is_closed or self._http_loop is not loop:
            self._http = httpx.AsyncClient(timeout=self.timeout, headers=self._headers)
            self._http_loop = loop
        yield self._http

    async def aclose(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
    
    async def evaluate_policy(
        self,
        policy_path: str,
        input_data: Dict[str, Any],
        rule: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Evaluate a policy with given input data
        
        Args:
            policy_path: Policy path (e.g., "diffplane/approval")
            input_data: Input data for policy evaluation
            rule: Specific rule to evaluate (optional, defaults to entire policy)
            
        Returns:
            Policy evaluation result
        """
        url = f"{self.server_url}/v1/data/{policy_path.replace('.', '/')}"
        if rule:
            url = f"{url}/{rule}"
        
        try:
            async with self._session() as client:
                response = await client.post(
                    url,
                    json={"input": input_data}
                )
                
                if response.status_code == 200:
                    result = response.json()
                    logger.debug(f"Policy evaluation success: {policy_path} -> {result}")
                    return result.get("result", {})
                else:
                    logger.error(f"OPA policy evaluation failed: {response.status_code} - {response.text}")
                    raise Exception(f"OPA evaluation failed: {response.status_code}")
        except httpx.TimeoutException:
            logger.error(f"OPA request timeout for policy {policy_path}")
            raise Exception("OPA request timeout")
        except Exception as e:
            logger.error(f"Error evaluating OPA policy: {e}")
            raise
    
    async def check_approval(
        self,
        change: Dict[str, Any],
        approved_by: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Check if a change is approved or requires approval
        
        Args:
            change: Change data
            approved_by: Approver information (username, role)
            
        Returns:
            {
                "allow": bool,
                "requires_approval": bool,
                "approval_reason": str,
                "deny": [str],  # denial reasons
                "required_approvers": int
            }
        """
        input_data = {
            "change": change,
            "approved_by": approved_by
        }
        
        result = await self.evaluate_policy("diffplane.approval", input_data)
        
        return {
            "allow": result.get("allow", False),
            "requires_approval": result.get("requires_approval", True),
            "approval_reason": result.get("approval_reason", ""),
            "deny": result.get("deny", []),
            "required_approvers": result.get("required_approvers", 1)
        }
    
    async def assess_risk(
        self,
        change: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Assess risk level for a change
        
        Args:
            change: Change data
            
        Returns:
            {
                "risk_level": str,  # low, medium, high, critical
                "risk_score": int,
                "risk_factors": [str],
                "recommendations": [str]
            }
        """
        input_data = {"change": change}
        
        result = await self.evaluate_policy("diffplane.risk", input_data)
        
        return {
            "risk_level": result.get("risk_level", "unknown"),
            "risk_score": result.get("risk_score", 0),
            "risk_factors": result.get("risk_factors", []),
            "recommendations": result.get("recommendations", [])
        }
    
    async def check_deployment_window(
        self,
        deployment: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Check if deployment is allowed in current time window
        
        Args:
            deployment: Deployment data with environment, timestamp, is_emergency
            
        Returns:
            {
                "allow": bool,
                "deny": [str],  # denial reasons
                "warnings": [str]
            }
        """
        input_data = {"deployment": deployment}
        
        result = await self.evaluate_policy("diffplane.deployment_window", input_data)
        
        return {
            "allow": result.get("allow", False),
            "deny": result.get("deny", []),
            "warnings": result.get("warnings", [])
        }
    
    async def health_check(self) -> Dict[str, Any]:
        """Check OPA server health"""
        try:
            async with self._session() as client:
                response = await client.get(f"{self.server_url}/health")
                return {
                    "healthy": response.status_code == 200,
                    "status_code": response.status_code
                }
        except Exception as e:
            logger.error(f"OPA health check failed: {e}")
            return {"healthy": False, "error": str(e)}
    
    async def list_policies(self) -> List[str]:
        """List all loaded policies"""
        try:
            async with self._session() as client:
                response = await client.get(f"{self.server_url}/v1/policies")
                if response.status_code == 200:
                    result = response.json()
                    return list(result.get("result", {}).keys())
                return []
        except Exception as e:
            logger.error(f"Error listing policies: {e}")
            return []
    
    async def load_policy(
        self,
        policy_id: str,
        policy_content: str
    ) -> bool:
        """
        Load or update a policy
        
        Args:
            policy_id: Policy identifier
            policy_content: Rego policy content
            
        Returns:
            True if successful
        """
        try:
            async with self._session() as client:
                response = await client.put(
                    f"{self.server_url}/v1/policies/{policy_id}",
                    content=policy_content,
                    headers={"Content-Type": "text/plain"}
                )
                
                success = response.status_code == 200
                if success:
                    logger.info(f"Policy loaded successfully: {policy_id}")
                else:
                    logger.error(f"Failed to load policy {policy_id}: {response.text}")
                
                return success
        except Exception as e:
            logger.error(f"Error loading policy: {e}")
            return False
    
    async def validate_policy(self, policy_content: str) -> tuple:
        """Compile-check a Rego policy without adding it to the live bundle.

        Uploads under a scratch id (OPA compiles on PUT and rejects invalid
        Rego), then removes it. Returns (ok, error_message).
        """
        scratch_id = f"__diffplane_validate__{os.getpid()}"
        try:
            async with self._session() as client:
                response = await client.put(
                    f"{self.server_url}/v1/policies/{scratch_id}",
                    content=policy_content,
                    headers={"Content-Type": "text/plain"},
                )
                if response.status_code == 200:
                    ok, message = True, ""
                else:
                    # OPA returns structured compile errors; surface the text so
                    # the author sees the offending line rather than "failed".
                    try:
                        body = response.json()
                        errors = body.get("errors") or [body.get("message", response.text)]
                        message = "; ".join(
                            e.get("message", str(e)) if isinstance(e, dict) else str(e)
                            for e in errors
                        )
                    except Exception:
                        message = response.text
                    ok = False

                # Best effort cleanup; a leftover scratch policy is harmless but
                # would otherwise accumulate.
                try:
                    await client.delete(f"{self.server_url}/v1/policies/{scratch_id}")
                except Exception:
                    logger.debug("Could not remove scratch policy %s", scratch_id)

                return ok, message
        except Exception as e:
            logger.error(f"Policy validation could not reach OPA: {e}")
            return False, f"policy engine unreachable: {e}"

    async def load_policy_data(
        self,
        data_path: str,
        data: Dict[str, Any]
    ) -> bool:
        """
        Load policy data (e.g., approver lists, freeze periods)
        
        Args:
            data_path: Data path (e.g., "approvers/production")
            data: Data to load
            
        Returns:
            True if successful
        """
        try:
            async with self._session() as client:
                response = await client.put(
                    f"{self.server_url}/v1/data/{data_path.replace('.', '/')}",
                    json=data
                )
                
                success = response.status_code == 204
                if success:
                    logger.info(f"Policy data loaded successfully: {data_path}")
                else:
                    logger.error(f"Failed to load data {data_path}: {response.text}")
                
                return success
        except Exception as e:
            logger.error(f"Error loading policy data: {e}")
            return False


def get_opa_client() -> OPAClient:
    """Factory function to create OPA client from environment variables"""
    server_url = os.getenv("OPA_SERVER", "http://localhost:8181")
    timeout = float(os.getenv("OPA_TIMEOUT", "5.0"))
    
    return OPAClient(server_url=server_url, timeout=timeout)


# Convenience functions for common operations

async def requires_approval(change: Dict[str, Any], opa_client: Optional[OPAClient] = None) -> bool:
    """Check if a change requires approval"""
    if not opa_client:
        opa_client = get_opa_client()
    
    try:
        result = await opa_client.check_approval(change)
        return result["requires_approval"]
    except Exception as e:
        logger.error(f"Error checking approval requirement: {e}")
        # Fail safe: require approval on error
        return True


async def is_approved(
    change: Dict[str, Any],
    approved_by: Dict[str, str],
    opa_client: Optional[OPAClient] = None
) -> bool:
    """Check if a change is approved by given approver"""
    if not opa_client:
        opa_client = get_opa_client()
    
    try:
        result = await opa_client.check_approval(change, approved_by)
        return result["allow"]
    except Exception as e:
        logger.error(f"Error checking approval: {e}")
        # Fail safe: deny on error
        return False


async def calculate_risk(change: Dict[str, Any], opa_client: Optional[OPAClient] = None) -> Dict[str, Any]:
    """Calculate risk assessment for a change"""
    if not opa_client:
        opa_client = get_opa_client()
    
    try:
        return await opa_client.assess_risk(change)
    except Exception as e:
        logger.error(f"Error calculating risk: {e}")
        # Fail safe: return high risk on error
        return {
            "risk_level": "high",
            "risk_score": 75,
            "risk_factors": ["Error in policy evaluation - defaulting to high risk"],
            "recommendations": ["Manual review required"]
        }
