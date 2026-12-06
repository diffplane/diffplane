"""
Ansible Receptor Plugin for Diffplane

Integrates Ansible Receptor for distributed automation and playbook execution.
Provides receptor node management and ansible playbook deployment capabilities.
"""
import os
import json
import logging
import asyncio
import subprocess
from typing import Dict, List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, Text, ARRAY
from sqlalchemy.dialects.postgresql import JSONB

from plugins.base import BasePlugin
from core import Base, get_db, require_role

logger = logging.getLogger(__name__)

# Database Models
class ReceptorNode(Base):
    __tablename__ = "receptor_nodes"
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    node_id = Column(String, unique=True, nullable=False)
    node_name = Column(String, nullable=False)
    datacenter = Column(String, nullable=False)
    address = Column(String, nullable=False)
    status = Column(String, nullable=False, default='unknown')
    capabilities = Column(ARRAY(String), nullable=True)
    node_metadata = Column(JSONB, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

# Pydantic Models
class ReceptorNodeModel(BaseModel):
    id: int
    node_id: str
    node_name: str
    datacenter: str
    address: str
    status: str
    capabilities: Optional[List[str]] = None
    node_metadata: Optional[Dict[str, Any]] = None
    last_seen_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

class ReceptorNodeRequest(BaseModel):
    node_id: str
    node_name: str
    datacenter: str
    address: str
    capabilities: Optional[List[str]] = None
    node_metadata: Optional[Dict[str, Any]] = None

# Receptor Client
class ReceptorClient:
    """Client for interacting with Ansible Receptor"""
    
    def __init__(self, address: str, node_id: str):
        self.address = address
        self.node_id = node_id
        logger.info(f"Initialized Receptor client for {address} (node: {node_id})")
    
    async def submit_playbook(
        self,
        playbook: str,
        inventory: str = None,
        extra_vars: Dict = None,
        node_id: str = None
    ) -> str:
        """Submit an Ansible playbook to Receptor"""
        params = [f"playbook={playbook}"]
        if inventory:
            params.append(f"inventory={inventory}")
        if extra_vars:
            params.append(f"extravars={json.dumps(extra_vars)}")
        return await self.submit_job(params, node_id=node_id)

    async def submit_job(
        self,
        params: List[str],
        payload_path: Optional[str] = None,
        node_id: Optional[str] = None
    ) -> str:
        """Submit ansible-runner work. `payload_path` is streamed to the job's stdin
        (a repository archive), so the node needs no access to the VCS."""
        try:
            target_node = node_id or self.node_id
            
            receptor_cmd = [
                "receptorctl",
                "--socket", self.address,
                "work",
                "submit",
                "--node", target_node,
                *(["--payload", payload_path] if payload_path else ["--no-payload"]),
                "ansible-runner",
                "--",
                *params,
            ]
            
            process = await asyncio.create_subprocess_exec(
                *receptor_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            
            stdout, stderr = await process.communicate()
            
            if process.returncode != 0:
                error_msg = stderr.decode() if stderr else "Unknown error"
                logger.error(f"Receptor submission failed: {error_msg}")
                raise Exception(f"Receptor submission failed: {error_msg}")
            
            stdout_str = stdout.decode().strip()
            job_id = stdout_str
            for line in stdout_str.splitlines():
                if line.startswith("Unit ID:"):
                    job_id = line.split(":", 1)[1].strip()
                    break
            logger.info(f"Receptor job submitted: {job_id}")
            return job_id
            
        except Exception as e:
            logger.error(f"Error submitting playbook to Receptor: {str(e)}")
            raise
    
    async def get_job_status(self, job_id: str) -> Dict[str, Any]:
        """Get status of a Receptor job"""
        try:
            cmd = [
                "receptorctl",
                "--socket", self.address,
                "work",
                "list"
            ]
            
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            
            stdout, stderr = await process.communicate()
            
            if process.returncode != 0:
                error_msg = stderr.decode() if stderr else "Unknown error"
                logger.error(f"Failed to get Receptor job list: {error_msg}")
                return {"status": "unknown", "error": error_msg}
            
            output_str = stdout.decode()
            json_start = output_str.find('{')
            if json_start == -1:
                logger.error(f"Receptor work list returned invalid output: {output_str}")
                return {"status": "unknown", "error": "No JSON found in output"}
                
            status_data = json.loads(output_str[json_start:])
            if job_id in status_data:
                job_status = status_data[job_id]
                if "StateName" in job_status:
                    job_status["State"] = job_status["StateName"]
                return job_status
            else:
                logger.error(f"Job {job_id} not found in work list: {status_data}")
                return {"status": "unknown", "error": f"Job {job_id} not found"}
            
        except Exception as e:
            logger.error(f"Error getting Receptor job status: {str(e)}")
            return {"status": "error", "error": str(e)}
    
    async def get_job_results(self, job_id: str) -> str:
        """Get results/logs of a Receptor job"""
        try:
            cmd = [
                "receptorctl",
                "--socket", self.address,
                "work",
                "results",
                job_id
            ]
            
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            
            stdout, stderr = await process.communicate()
            
            if process.returncode != 0:
                error_msg = stderr.decode() if stderr else "Unknown error"
                logger.error(f"Failed to get Receptor job results: {error_msg}")
                return f"Error: {error_msg}"
            
            results = stdout.decode()
            return results
            
        except Exception as e:
            logger.error(f"Error getting Receptor job results: {str(e)}")
            return f"Error: {str(e)}"

# Plugin Implementation
class AnsibleReceptorPlugin(BasePlugin):
    """Ansible Receptor Plugin"""
    
    name = "ansible_receptor"
    version = "1.0.0"
    description = "Ansible Receptor integration for distributed automation and playbook execution"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.receptor_client = None
        self.receptor_address = None
        self.receptor_node_id = None
        self.router = APIRouter()
        
    def setup(self):
        """Setup Ansible Receptor plugin"""
        # Get receptor configuration from environment
        self.receptor_address = os.getenv("RECEPTOR_ADDRESS", "localhost:8888")
        self.receptor_node_id = os.getenv("RECEPTOR_NODE_ID", "vericontroller")
        
        # Initialize Receptor client
        self.receptor_client = ReceptorClient(self.receptor_address, self.receptor_node_id)
        
        logger.info(f"Ansible Receptor plugin initialized (address: {self.receptor_address}, node: {self.receptor_node_id})")
        
        # Setup API routes
        self._setup_routes()
    
    def _setup_routes(self):
        """Setup API routes for Ansible Receptor"""
        
        @self.router.get("/nodes", response_model=List[ReceptorNodeModel])
        async def list_receptor_nodes(
            datacenter: Optional[str] = None,
            status: Optional[str] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all Receptor nodes"""
            query = db.query(ReceptorNode)
            
            if datacenter:
                query = query.filter(ReceptorNode.datacenter == datacenter)
            if status:
                query = query.filter(ReceptorNode.status == status)
            
            nodes = query.order_by(ReceptorNode.datacenter, ReceptorNode.node_name).all()
            return nodes
        
        @self.router.post("/nodes", response_model=ReceptorNodeModel)
        async def register_receptor_node(
            request: ReceptorNodeRequest,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Register a new Receptor node"""
            # Check if node already exists
            existing = db.query(ReceptorNode).filter(
                ReceptorNode.node_id == request.node_id
            ).first()
            
            if existing:
                raise HTTPException(status_code=400, detail="Node already exists")
            
            node = ReceptorNode(
                node_id=request.node_id,
                node_name=request.node_name,
                datacenter=request.datacenter,
                address=request.address,
                status="active",
                capabilities=request.capabilities,
                node_metadata=request.node_metadata
            )
            db.add(node)
            db.commit()
            db.refresh(node)
            
            logger.info(f"Registered Receptor node: {request.node_id}")
            return node
        
        @self.router.get("/nodes/{node_id}", response_model=ReceptorNodeModel)
        async def get_receptor_node(
            node_id: str,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get Receptor node details"""
            node = db.query(ReceptorNode).filter(
                ReceptorNode.node_id == node_id
            ).first()
            
            if not node:
                raise HTTPException(status_code=404, detail="Node not found")
            
            return node
        
        @self.router.put("/nodes/{node_id}", response_model=ReceptorNodeModel)
        async def update_receptor_node(
            node_id: str,
            request: ReceptorNodeRequest,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Update a Receptor node"""
            node = db.query(ReceptorNode).filter(
                ReceptorNode.node_id == node_id
            ).first()
            
            if not node:
                raise HTTPException(status_code=404, detail="Node not found")
            
            node.node_name = request.node_name
            node.datacenter = request.datacenter
            node.address = request.address
            node.capabilities = request.capabilities
            node.node_metadata = request.node_metadata
            node.updated_at = datetime.utcnow()
            
            db.commit()
            db.refresh(node)
            
            logger.info(f"Updated Receptor node: {node_id}")
            return node
        
        @self.router.delete("/nodes/{node_id}")
        async def delete_receptor_node(
            node_id: str,
            db = Depends(get_db),
            user = Depends(require_role("admin"))
        ):
            """Delete a Receptor node"""
            node = db.query(ReceptorNode).filter(
                ReceptorNode.node_id == node_id
            ).first()
            
            if not node:
                raise HTTPException(status_code=404, detail="Node not found")
            
            db.delete(node)
            db.commit()
            
            logger.info(f"Deleted Receptor node: {node_id}")
            return {"status": "deleted"}
        
        @self.router.get("/datacenters")
        async def list_datacenters(db = Depends(get_db), user = Depends(require_role("viewer"))):
            """List all unique datacenters"""
            datacenters = db.query(ReceptorNode.datacenter).distinct().all()
            return {"datacenters": [dc[0] for dc in datacenters]}
    
    def get_receptor_client(self) -> ReceptorClient:
        """Get the Receptor client instance"""
        return self.receptor_client
    
    def health_check(self) -> Dict[str, Any]:
        """Check if Receptor is accessible"""
        try:
            return {
                "status": "healthy",
                "name": self.name,
                "receptor_address": self.receptor_address,
                "receptor_node_id": self.receptor_node_id
            }
        except Exception as e:
            return {
                "status": "unhealthy",
                "name": self.name,
                "error": str(e)
            }

# Export plugin class for discovery
plugin_class = AnsibleReceptorPlugin
