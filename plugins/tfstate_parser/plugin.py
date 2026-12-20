"""
Terraform State Parser & Bookkeeper Plugin for Diffplane

Parses Terraform tfstate JSON files, stores state versions and resources in the database,
and provides APIs for auditing, visualization, and environment comparison.
"""
import logging
import json
from datetime import datetime
from typing import Dict, List, Optional, Any
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Column, String, Integer, DateTime, Text, ForeignKey
from sqlalchemy.orm import relationship

from plugins.base import BasePlugin
from plugins.tfstate_parser.validation import validate_state
from core import Base, get_db, require_role
from core.security import ROLE_LEVELS

logger = logging.getLogger(__name__)


HIDDEN = "(hidden)"


# Snapshots are stored whole, and providers do not mark every secret as sensitive,
# so attribute values are for editors and admins, as in the state backend. Others
# (viewers, auditors) see which resources and attributes there are, not their
# values; auditors read states masked through the state backend's API.
def _sees_values(user: Dict[str, Any]) -> bool:
    return ROLE_LEVELS.get((user or {}).get("role"), 0) >= ROLE_LEVELS["editor"]


def _attributes_for(user: Dict[str, Any], attributes: Any) -> Any:
    return attributes if _sees_values(user) else None


def _changes_for(user: Dict[str, Any], changes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """An attribute diff (diff_dicts): which attributes changed for everyone, their
    values only for those who may see values."""
    if _sees_values(user):
        return changes
    return {key: {"old": HIDDEN, "new": HIDDEN} for key in changes}


# Database Models
class TerraformState(Base):
    """Terraform state snapshot model"""
    __tablename__ = "terraform_states"
    
    id = Column(Integer, primary_key=True, index=True)
    workspace = Column(String, nullable=False, index=True)
    serial = Column(Integer, nullable=False)
    lineage = Column(String, nullable=False, index=True)
    terraform_version = Column(String, nullable=True)
    change_id = Column(String, nullable=True, index=True)
    raw_state = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    resources = relationship("TerraformStateResource", back_populates="state", cascade="all, delete-orphan")

class TerraformStateResource(Base):
    """Parsed resource details within a state snapshot"""
    __tablename__ = "terraform_state_resources"
    
    id = Column(Integer, primary_key=True, index=True)
    state_id = Column(Integer, ForeignKey("terraform_states.id", ondelete="CASCADE"), nullable=False, index=True)
    module = Column(String, nullable=True)
    mode = Column(String, nullable=False)
    type = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    provider = Column(String, nullable=True)
    address = Column(String, nullable=False, index=True)
    index_key = Column(String, nullable=True)
    attributes = Column(Text, nullable=True)  # JSON string of attributes
    dependencies = Column(Text, nullable=True)  # JSON string list of dependencies
    created_at = Column(DateTime, default=datetime.utcnow)
    
    state = relationship("TerraformState", back_populates="resources")

# Pydantic Models for requests/responses
class StateIngestRequest(BaseModel):
    workspace: str
    change_id: Optional[str] = None
    state_data: Dict[str, Any]
    # Refuse the state when validation finds errors. The state editor sets it;
    # pipelines pushing what Terraform wrote keep the old behaviour.
    require_valid: bool = False
    # Set by the state editor: the snapshot the edit started from, for the audit log.
    edited_from_state_id: Optional[int] = None

class StateValidateRequest(BaseModel):
    state_data: Any
    workspace: Optional[str] = None
    # Snapshot to report the resource-level difference against.
    base_state_id: Optional[int] = None

class TerraformStateResourceModel(BaseModel):
    id: int
    state_id: int
    module: Optional[str]
    mode: str
    type: str
    name: str
    provider: Optional[str]
    address: str
    index_key: Optional[str]
    attributes: Optional[Dict[str, Any]] = None
    dependencies: Optional[List[str]] = None
    created_at: datetime
    
    class Config:
        from_attributes = True

class TerraformStateModel(BaseModel):
    id: int
    workspace: str
    serial: int
    lineage: str
    terraform_version: Optional[str]
    change_id: Optional[str]
    created_at: datetime
    
    class Config:
        from_attributes = True

# Helper functions
def diff_dicts(dict_a: Dict[str, Any], dict_b: Dict[str, Any], prefix: str = "") -> Dict[str, Dict[str, Any]]:
    """Recursively diff two dictionaries and return change logs"""
    diff = {}
    all_keys = set(dict_a.keys()).union(set(dict_b.keys()))
    for k in all_keys:
        full_key = f"{prefix}.{k}" if prefix else k
        if k not in dict_a:
            diff[full_key] = {"old": None, "new": dict_b[k]}
        elif k not in dict_b:
            diff[full_key] = {"old": dict_a[k], "new": None}
        elif isinstance(dict_a[k], dict) and isinstance(dict_b[k], dict):
            nested_diff = diff_dicts(dict_a[k], dict_b[k], full_key)
            diff.update(nested_diff)
        elif dict_a[k] != dict_b[k]:
            diff[full_key] = {"old": dict_a[k], "new": dict_b[k]}
    return diff

def parse_resources(state_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One entry per resource instance, as stored in terraform_state_resources."""
    parsed = []
    for res in state_data.get("resources", []) or []:
        module = res.get("module")
        res_type = res.get("type", "")
        res_name = res.get("name", "")
        for inst in res.get("instances", []) or []:
            index_key = inst.get("index_key")
            if index_key is not None:
                index_key = str(index_key)
            prefix = f"{module}." if module else ""
            suffix = f"[{index_key}]" if index_key is not None else ""
            parsed.append({
                "module": module,
                "mode": res.get("mode", "managed"),
                "type": res_type,
                "name": res_name,
                "provider": res.get("provider", ""),
                "address": f"{prefix}{res_type}.{res_name}{suffix}",
                "index_key": index_key,
                "attributes": inst.get("attributes", {}) or {},
                "dependencies": inst.get("dependencies", []) or [],
                "tainted": inst.get("status") == "tainted",
            })
    return parsed


def summarize_resource_diff(before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Addresses added, removed and changed between two parsed states."""
    a = {r["address"]: r for r in before}
    b = {r["address"]: r for r in after}
    modified = []
    for addr in sorted(set(a) & set(b)):
        changes = diff_dicts(a[addr]["attributes"], b[addr]["attributes"])
        if a[addr]["dependencies"] != b[addr]["dependencies"]:
            changes["(dependencies)"] = {"old": a[addr]["dependencies"], "new": b[addr]["dependencies"]}
        if a[addr]["tainted"] != b[addr]["tainted"]:
            changes["(status)"] = {"old": "tainted" if a[addr]["tainted"] else None, "new": "tainted" if b[addr]["tainted"] else None}
        if changes:
            modified.append({"address": addr, "changes": changes})
    return {
        "added": sorted(set(b) - set(a)),
        "removed": sorted(set(a) - set(b)),
        "modified": modified,
    }


def latest_snapshot(db, workspace: Optional[str]) -> Optional[Dict[str, Any]]:
    if not workspace:
        return None
    latest = db.query(TerraformState).filter(TerraformState.workspace == workspace).order_by(TerraformState.created_at.desc()).first()
    if not latest:
        return None
    return {"id": latest.id, "serial": latest.serial, "lineage": latest.lineage, "terraform_version": latest.terraform_version}


class TerraformStateParserPlugin(BasePlugin):
    """Terraform State Parser & Bookkeeper Plugin"""
    
    name = "tfstate_parser"
    version = "1.0.0"
    description = "Parses and stores Terraform state files for visualization, diffing, and environment auditing"
    author = "Diffplane"
    
    def __init__(self):
        super().__init__()
        self.router = APIRouter()
        
    def setup(self):
        """Setup plugin endpoints and resources"""
        logger.info("Initializing Terraform State Parser & Bookkeeper plugin...")
        self._setup_routes()
        
    def _setup_routes(self):
        """Register endpoints"""
        
        @self.router.post("/ingest", response_model=TerraformStateModel)
        async def ingest_state(
            request: StateIngestRequest,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Ingest and parse a raw Terraform tfstate JSON"""
            from audit_log import AuditLogger, AuditAction
            audit = AuditLogger(db)
            
            state_data = request.state_data
            if request.require_valid:
                result = validate_state(state_data, latest_snapshot(db, request.workspace))
                if not result["valid"]:
                    raise HTTPException(status_code=422, detail={"message": "The edited state has validation errors", **result})
            serial = state_data.get("serial", 0)
            lineage = state_data.get("lineage", "")
            tf_version = state_data.get("terraform_version", "")
            
            if not lineage:
                raise HTTPException(status_code=400, detail="Missing 'lineage' in terraform state JSON")
                
            try:
                # Store the state metadata and raw state
                state_record = TerraformState(
                    workspace=request.workspace,
                    serial=serial,
                    lineage=lineage,
                    terraform_version=tf_version,
                    change_id=request.change_id,
                    raw_state=json.dumps(state_data)
                )
                db.add(state_record)
                db.flush()  # retrieve generated ID
                
                # Parse and store resources
                resource_count = 0
                for res in parse_resources(state_data):
                    db.add(TerraformStateResource(
                        state_id=state_record.id,
                        module=res["module"],
                        mode=res["mode"],
                        type=res["type"],
                        name=res["name"],
                        provider=res["provider"],
                        address=res["address"],
                        index_key=res["index_key"],
                        attributes=json.dumps(res["attributes"]),
                        dependencies=json.dumps(res["dependencies"]),
                    ))
                    resource_count += 1

                db.commit()
                db.refresh(state_record)
                
                logger.info(f"Ingested state version {serial} for workspace '{request.workspace}' with {resource_count} resources.")
                
                audit.log_success(
                    actor=user.get("username"),
                    action="TFSTATE_INGEST",
                    actor_role=user.get("role"),
                    resource_type="terraform_state",
                    resource_id=str(state_record.id),
                    details={"workspace": request.workspace, "serial": serial, "resources_count": resource_count,
                             **({"edited_from_state_id": request.edited_from_state_id} if request.edited_from_state_id is not None else {})}
                )
                
                return state_record
                
            except Exception as e:
                db.rollback()
                logger.error(f"Error parsing/ingesting tfstate: {e}")
                audit.log_failure(
                    actor=user.get("username"),
                    action="TFSTATE_INGEST",
                    error=str(e),
                    resource_type="terraform_state",
                    resource_id="new",
                    details={"workspace": request.workspace}
                )
                raise HTTPException(status_code=500, detail=f"Failed to ingest state: {str(e)}")

        @self.router.post("/validate")
        async def validate(
            request: StateValidateRequest,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Validate a state file: its structure, its internal consistency, and,
            given a workspace, how it follows that workspace's latest snapshot.
            With base_state_id, also report which resources it adds, removes or
            changes compared with that snapshot."""
            result = validate_state(request.state_data, latest_snapshot(db, request.workspace))
            if request.base_state_id is not None and isinstance(request.state_data, dict):
                base = db.query(TerraformState).filter(TerraformState.id == request.base_state_id).first()
                if not base:
                    raise HTTPException(status_code=404, detail="Base state not found")
                try:
                    before = parse_resources(json.loads(base.raw_state or "{}"))
                    after = parse_resources(request.state_data)
                    result["diff"] = summarize_resource_diff(before, after)
                except Exception as e:
                    # Validation already reports why this state cannot be parsed.
                    logger.debug("Could not diff edited state against %s: %s", request.base_state_id, e)
            return result

        @self.router.get("/states", response_model=List[TerraformStateModel])
        async def list_states(
            workspace: Optional[str] = None,
            change_id: Optional[str] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all ingested states, optionally filtered by workspace or change_id"""
            query = db.query(TerraformState)
            if workspace:
                query = query.filter(TerraformState.workspace == workspace)
            if change_id:
                query = query.filter(TerraformState.change_id == change_id)
                
            states = query.order_by(TerraformState.created_at.desc()).all()
            return states

        @self.router.get("/states/{state_id}", response_model=TerraformStateModel)
        async def get_state(
            state_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get metadata of a specific state snapshot"""
            state = db.query(TerraformState).filter(TerraformState.id == state_id).first()
            if not state:
                raise HTTPException(status_code=404, detail="State not found")
            return state

        @self.router.get("/states/{state_id}/raw")
        async def get_raw_state(
            state_id: int,
            db = Depends(get_db),
            user = Depends(require_role("editor"))
        ):
            """Get raw tfstate JSON for a specific state snapshot (editors and admins:
            it holds every attribute value, secrets included)."""
            state = db.query(TerraformState).filter(TerraformState.id == state_id).first()
            if not state:
                raise HTTPException(status_code=404, detail="State not found")
            try:
                raw = json.loads(state.raw_state)
            except Exception:
                raise HTTPException(status_code=500, detail="Invalid raw state data in database")
            return raw

        @self.router.get("/states/{state_id}/resources", response_model=List[TerraformStateResourceModel])
        async def get_state_resources(
            state_id: int,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Get all parsed resources in a state snapshot"""
            resources = db.query(TerraformStateResource).filter(TerraformStateResource.state_id == state_id).all()
            
            # Format attributes from JSON strings to dicts for output
            result = []
            for r in resources:
                try:
                    attrs = json.loads(r.attributes) if r.attributes else {}
                except Exception:
                    attrs = {}
                try:
                    deps = json.loads(r.dependencies) if r.dependencies else []
                except Exception:
                    deps = []
                
                item = TerraformStateResourceModel(
                    id=r.id,
                    state_id=r.state_id,
                    module=r.module,
                    mode=r.mode,
                    type=r.type,
                    name=r.name,
                    provider=r.provider,
                    address=r.address,
                    index_key=r.index_key,
                    attributes=_attributes_for(user, attrs),
                    dependencies=deps,
                    created_at=r.created_at
                )
                result.append(item)
                
            return result

        @self.router.get("/workspaces", response_model=List[str])
        async def list_workspaces(
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """List all workspaces that have ingested states"""
            workspaces = db.query(TerraformState.workspace).distinct().all()
            return [w[0] for w in workspaces if w[0]]

        @self.router.get("/compare")
        async def compare_states(
            state_id_a: Optional[int] = None,
            state_id_b: Optional[int] = None,
            workspace_a: Optional[str] = None,
            workspace_b: Optional[str] = None,
            db = Depends(get_db),
            user = Depends(require_role("viewer"))
        ):
            """Compare two states to visualize added/removed/modified resources.
            You must provide either (state_id_a AND state_id_b) OR (workspace_a AND workspace_b).
            If workspaces are provided, it will compare the latest state of workspace_a against latest of workspace_b.
            """
            # Resolve State A
            if state_id_a:
                state_a = db.query(TerraformState).filter(TerraformState.id == state_id_a).first()
            elif workspace_a:
                state_a = db.query(TerraformState).filter(TerraformState.workspace == workspace_a).order_by(TerraformState.created_at.desc()).first()
            else:
                raise HTTPException(status_code=400, detail="Must provide state_id_a or workspace_a")
                
            # Resolve State B
            if state_id_b:
                state_b = db.query(TerraformState).filter(TerraformState.id == state_id_b).first()
            elif workspace_b:
                state_b = db.query(TerraformState).filter(TerraformState.workspace == workspace_b).order_by(TerraformState.created_at.desc()).first()
            else:
                raise HTTPException(status_code=400, detail="Must provide state_id_b or workspace_b")

            if not state_a:
                raise HTTPException(status_code=404, detail="State A not found")
            if not state_b:
                raise HTTPException(status_code=404, detail="State B not found")

            # Fetch resources for both states
            res_a = db.query(TerraformStateResource).filter(TerraformStateResource.state_id == state_a.id).all()
            res_b = db.query(TerraformStateResource).filter(TerraformStateResource.state_id == state_b.id).all()

            # Map by address
            map_a = {r.address: r for r in res_a}
            map_b = {r.address: r for r in res_b}

            added = []
            removed = []
            modified = []

            # Find added and modified
            for addr, r_b in map_b.items():
                if addr not in map_a:
                    try:
                        attrs = json.loads(r_b.attributes) if r_b.attributes else {}
                    except Exception:
                        attrs = {}
                    added.append({
                        "address": addr,
                        "type": r_b.type,
                        "name": r_b.name,
                        "module": r_b.module,
                        "mode": r_b.mode,
                        "attributes": _attributes_for(user, attrs)
                    })
                else:
                    r_a = map_a[addr]
                    try:
                        attrs_a = json.loads(r_a.attributes) if r_a.attributes else {}
                        attrs_b = json.loads(r_b.attributes) if r_b.attributes else {}
                    except Exception:
                        attrs_a, attrs_b = {}, {}
                        
                    diff = diff_dicts(attrs_a, attrs_b)
                    if diff:
                        modified.append({
                            "address": addr,
                            "type": r_b.type,
                            "name": r_b.name,
                            "module": r_b.module,
                            "mode": r_b.mode,
                            "changes": _changes_for(user, diff)
                        })

            # Find removed
            for addr, r_a in map_a.items():
                if addr not in map_b:
                    try:
                        attrs = json.loads(r_a.attributes) if r_a.attributes else {}
                    except Exception:
                        attrs = {}
                    removed.append({
                        "address": addr,
                        "type": r_a.type,
                        "name": r_a.name,
                        "module": r_a.module,
                        "mode": r_a.mode,
                        "attributes": _attributes_for(user, attrs)
                    })

            return {
                "source_state": {
                    "id": state_a.id,
                    "workspace": state_a.workspace,
                    "serial": state_a.serial,
                    "created_at": state_a.created_at
                },
                "target_state": {
                    "id": state_b.id,
                    "workspace": state_b.workspace,
                    "serial": state_b.serial,
                    "created_at": state_b.created_at
                },
                "comparison": {
                    "added_count": len(added),
                    "modified_count": len(modified),
                    "removed_count": len(removed),
                    "added": added,
                    "modified": modified,
                    "removed": removed
                }
            }

plugin_class = TerraformStateParserPlugin
