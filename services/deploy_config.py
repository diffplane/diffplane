"""Per-repository deploy settings.

A repository chooses one executor and its settings, with optional overrides per
environment. A deployment of a change to that repository runs the repository's own
code at the approved commit -- fetched from the VCS and shipped with the job -- not
whatever happens to be installed on the executor.

Resolution for (repository, environment):
  * no rows                            -> not configured (manual Ansible flow)
  * only the default row ("*")         -> its executor and settings
  * an environment row, same executor  -> default settings, overridden key by key
  * an environment row, other executor -> that row alone
"""

import json
import re
from typing import Any, ClassVar, Dict, FrozenSet, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError, field_validator

DEFAULT_ENVIRONMENT = "*"
EXECUTORS = ("ansible", "task", "terraform", "argocd")

# Datacenter names, as GitLab CI sends them and OPA's window policy matches them.
DATACENTER_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _check_datacenters(datacenters: Dict[str, Dict[str, Any]], allowed: FrozenSet[str]) -> Dict[str, Dict[str, Any]]:
    """Per-datacenter overrides: valid names, and only the keys that say *where* a run
    happens (its executor node and targets), never *what* runs."""
    for name, override in datacenters.items():
        if not DATACENTER_NAME.match(name):
            raise ValueError(f"{name!r} is not a valid datacenter name (lowercase letters, digits, - and _)")
        if not isinstance(override, dict):
            raise ValueError(f"datacenters.{name} must be an object")
        unknown = set(override) - allowed
        if unknown:
            raise ValueError(f"datacenters.{name}: {', '.join(sorted(unknown))} cannot be set per datacenter "
                             f"(allowed: {', '.join(sorted(allowed))})")
        for key in ("vars", "variables"):
            if isinstance(override.get(key), dict):
                _variable_names(override[key])
    return datacenters

# Captured with the facts unless a repository sets its own fact_commands.
DEFAULT_FACT_COMMANDS = {
    "ip_addr": "ip -j addr",
    "lldp_neighbors": "lldpcli -f json0 show neighbors",
}


def _relative_path(value: Optional[str]) -> Optional[str]:
    """Paths inside the repository: relative, and never climbing out of it."""
    if value is None:
        return value
    value = value.strip()
    if value.startswith("/") or ".." in value.replace("\\", "/").split("/"):
        raise ValueError("must be a path inside the repository (relative, no '..')")
    return value


class AnsibleSettings(BaseModel):
    playbook: str = Field(..., description="Playbook path in the repository, e.g. site.yml")
    inventory: Optional[str] = Field(None, description="Inventory path in the repository")
    limit: Optional[str] = None
    target_node_id: Optional[str] = Field(None, description="Receptor node; default node if empty")
    # A governed runner (plugins/governed_runner): an approved definition of where
    # this runs. Takes the place of target_node_id when set.
    runner_id: Optional[str] = Field(None, description="Governed runner; see docs/GOVERNED_RUNNERS.md")
    extra_vars: Dict[str, Any] = {}
    galaxy_requirements: Optional[str] = Field(
        None, description="requirements.yml to install with ansible-galaxy before the run")
    # Facts of every host in the inventory (and limit), gathered just before and
    # just after the playbook, for the ansible_facts plugin. Read-only.
    capture_facts: bool = True
    # "repository": besides Ansible's facts and fact_commands, gather what the
    # playbook's code manages -- the files it writes, its packages, services,
    # sysctls, users (plugins/ansible_facts/factplan.py). "manual": fact_commands only.
    fact_plan: Literal["repository", "manual"] = "repository"
    # Extra facts: command output on each host, stored under commands.<name>. Run
    # with the command module (no shell), never failing the capture. JSON output is
    # parsed, so prefer a command's JSON mode: it diffs per field, not per blob.
    fact_commands: Dict[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_FACT_COMMANDS),
        description="name -> command, e.g. {\"ip_addr\": \"ip -j addr\"}; {} for none")
    # Where to run per datacenter, e.g. {"dc1": {"target_node_id": "receptor-dc1",
    # "inventory": "inventories/dc1.ini"}}. The deployment names its datacenter.
    datacenters: Dict[str, Dict[str, Any]] = {}
    DATACENTER_KEYS: ClassVar[FrozenSet[str]] = frozenset({"target_node_id", "runner_id", "inventory", "limit", "extra_vars"})

    @field_validator("datacenters")
    @classmethod
    def datacenter_overrides(cls, v):
        return _check_datacenters(v, cls.DATACENTER_KEYS)

    @field_validator("playbook", "inventory", "galaxy_requirements")
    @classmethod
    def inside_repository(cls, v: Optional[str]) -> Optional[str]:
        return _relative_path(v)

    @field_validator("fact_commands")
    @classmethod
    def fact_command_names(cls, v: Dict[str, str]) -> Dict[str, str]:
        for name, command in v.items():
            if not name.replace("_", "").isalnum() or name[0].isdigit():
                raise ValueError(f"{name!r} is not a valid fact name")
            # Task arguments are templated by Ansible; a command is taken literally.
            if not command.strip() or "{{" in command or "{%" in command:
                raise ValueError(f"{name}: must be a command without Jinja templating")
        return v


VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _variable_names(v: Dict[str, Any]) -> Dict[str, Any]:
    # Names end up in environment variable names (TF_VAR_<name>) and NAME=value
    # arguments, so they are plain identifiers, nothing else.
    for name in v:
        if not isinstance(name, str) or not VARIABLE_NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not a valid variable name")
    return v


class TaskSettings(BaseModel):
    """A Taskfile (https://taskfile.dev) task, run on a Receptor node."""
    task: str = Field(..., description="Task to run, e.g. deploy-keycloak-production")
    taskfile: str = Field("Taskfile.yml", description="Taskfile path in the repository")
    dir: str = Field(".", description="Directory to run in, inside the repository")
    vars: Dict[str, Any] = Field({}, description="Task variables, passed as NAME=value")
    # Taskfile prompts (`prompt:`) cannot be answered by a deployment. Diffplane's
    # four-eyes approval is the confirmation, so they are answered yes by default.
    assume_yes: bool = True
    target_node_id: Optional[str] = Field(None, description="Receptor node; default node if empty")
    # A governed runner (plugins/governed_runner): an approved definition of where
    # this runs. Takes the place of target_node_id when set.
    runner_id: Optional[str] = Field(None, description="Governed runner; see docs/GOVERNED_RUNNERS.md")
    galaxy_requirements: Optional[str] = Field(
        None, description="requirements.yml to install with ansible-galaxy before the run")
    datacenters: Dict[str, Dict[str, Any]] = {}
    DATACENTER_KEYS: ClassVar[FrozenSet[str]] = frozenset({"target_node_id", "runner_id", "vars"})

    @field_validator("datacenters")
    @classmethod
    def datacenter_overrides(cls, v):
        return _check_datacenters(v, cls.DATACENTER_KEYS)

    @field_validator("taskfile", "dir", "galaxy_requirements")
    @classmethod
    def inside_repository(cls, v: Optional[str]) -> Optional[str]:
        return _relative_path(v)

    @field_validator("task")
    @classmethod
    def task_name(cls, v: str) -> str:
        v = v.strip()
        # A task name, not a command line: it is passed as one argument.
        if not v or v.startswith("-") or any(c.isspace() for c in v):
            raise ValueError("must be a single task name")
        return v

    @field_validator("vars")
    @classmethod
    def var_names(cls, v: Dict[str, Any]) -> Dict[str, str]:
        return {k: str(val) for k, val in _variable_names(v).items()}


class TerraformStateSettings(BaseModel):
    """Keep the state in Diffplane (the optional tfstate_backend plugin). Each
    deployment opens a transaction on `workspace`, tied to its approved change,
    that may change only `scope`; the executor points Terraform's http backend at it."""
    workspace: str = Field(..., description="State workspace in Diffplane's state store")
    scope: List[str] = Field(default_factory=lambda: ["*"],
                             description="Resource address patterns this repository's deployments may change")

    @field_validator("workspace")
    @classmethod
    def workspace_name(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", v or ""):
            raise ValueError("letters, digits, '.', '_' and '-'")
        return v


class TerraformSettings(BaseModel):
    working_dir: str = "."
    command: Literal["plan", "apply"] = "apply"
    workspace: Optional[str] = None
    variables: Dict[str, Any] = {}
    executor_id: Optional[str] = Field(None, description="Registered Terraform executor; default if empty")
    # A governed runner (plugins/governed_runner): an approved definition of where
    # this runs. Takes the place of executor_id when set.
    runner_id: Optional[str] = Field(None, description="Governed runner; see docs/GOVERNED_RUNNERS.md")
    # State kept by Diffplane (tfstate_backend plugin) instead of the configuration's own backend.
    state: Optional[TerraformStateSettings] = None
    # e.g. {"dc1": {"executor_id": "tf-dc1", "workspace": "dc1"}}: each datacenter's
    # executor holds that datacenter's credentials.
    datacenters: Dict[str, Dict[str, Any]] = {}
    DATACENTER_KEYS: ClassVar[FrozenSet[str]] = frozenset({"executor_id", "runner_id", "workspace", "variables", "working_dir", "state"})

    @field_validator("datacenters")
    @classmethod
    def datacenter_overrides(cls, v):
        return _check_datacenters(v, cls.DATACENTER_KEYS)

    @field_validator("working_dir")
    @classmethod
    def inside_repository(cls, v: str) -> str:
        return _relative_path(v)

    @field_validator("variables")
    @classmethod
    def variable_names(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        return _variable_names(v)


class ArgoCDSettings(BaseModel):
    application: str
    prune: bool = False
    datacenters: Dict[str, Dict[str, Any]] = {}
    DATACENTER_KEYS: ClassVar[FrozenSet[str]] = frozenset({"application"})

    @field_validator("datacenters")
    @classmethod
    def datacenter_overrides(cls, v):
        return _check_datacenters(v, cls.DATACENTER_KEYS)


SETTINGS_MODELS = {
    "ansible": AnsibleSettings,
    "task": TaskSettings,
    "terraform": TerraformSettings,
    "argocd": ArgoCDSettings,
}


class DeployConfigInput(BaseModel):
    repository: str
    environment: str = DEFAULT_ENVIRONMENT
    executor: Literal["ansible", "task", "terraform", "argocd"]
    settings: Dict[str, Any] = {}

    @field_validator("repository", "environment")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("environment")
    @classmethod
    def environment_lowercase(cls, v: str) -> str:
        return env_key(v)


def merge(default: Optional[Tuple[str, Dict]], override: Optional[Tuple[str, Dict]]
          ) -> Optional[Tuple[str, Dict]]:
    """Combine a default (executor, settings) with an environment override."""
    if override is None:
        return default
    if default is None or default[0] != override[0]:
        return override
    return override[0], {**default[1], **override[1]}


def validate(executor: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    """Settings as the executor will receive them, defaults filled in.

    Raises ValueError with a readable message when they are incomplete or wrong.
    """
    model = SETTINGS_MODELS.get(executor)
    if model is None:
        raise ValueError(f"Unknown executor {executor!r}; expected one of {', '.join(EXECUTORS)}")
    try:
        return model(**settings).model_dump()
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or executor}: {err['msg']}" for err in e.errors()
        )
        raise ValueError(f"Invalid {executor} settings: {problems}")


def _row(config) -> Tuple[str, Dict]:
    return config.executor, json.loads(config.settings or "{}")


def env_key(environment: str) -> str:
    """Environment names are case-insensitive: "STAGING" and "staging" are one environment."""
    return environment if environment == DEFAULT_ENVIRONMENT else environment.strip().lower()


def resolve(db, repository: str, environment: str) -> Optional[Dict[str, Any]]:
    """The deploy settings for a change, or None when the repository has none."""
    from core.models import DeployConfig

    environment = env_key(environment)

    rows = db.query(DeployConfig).filter(
        DeployConfig.repository == repository,
        DeployConfig.environment.in_([DEFAULT_ENVIRONMENT, environment]),
    ).all()
    by_env = {r.environment: r for r in rows}
    default = by_env.get(DEFAULT_ENVIRONMENT)
    override = by_env.get(environment) if environment != DEFAULT_ENVIRONMENT else None
    merged = merge(default and _row(default), override and _row(override))
    if merged is None:
        return None
    executor, settings = merged
    return {
        "executor": executor,
        "settings": validate(executor, settings),
        "from": [r.environment for r in (default, override) if r is not None],
    }


# Dictionaries an override adds to rather than replaces.
_MERGED_KEYS = ("extra_vars", "vars", "variables")


def for_datacenter(resolved: Dict[str, Any], datacenter: Optional[str]) -> Dict[str, Any]:
    """Resolved settings for one datacenter; raises ValueError.

    A repository that lists datacenters deploys only to one of them, named by the
    deployment. One that lists none takes no datacenter.
    """
    settings = dict(resolved["settings"])
    datacenters = settings.pop("datacenters", None) or {}
    if not datacenters:
        if datacenter:
            raise ValueError(f"no datacenters are configured, so datacenter {datacenter!r} cannot be chosen")
        return {**resolved, "settings": settings, "datacenter": None}
    if not datacenter:
        raise ValueError(f"name the datacenter to deploy to: one of {', '.join(sorted(datacenters))}")
    datacenter = datacenter.strip().lower()
    if datacenter not in datacenters:
        raise ValueError(f"datacenter {datacenter!r} is not configured (configured: {', '.join(sorted(datacenters))})")
    for key, value in datacenters[datacenter].items():
        if key in _MERGED_KEYS and isinstance(value, dict):
            settings[key] = {**(settings.get(key) or {}), **value}
        else:
            settings[key] = value
    settings = validate(resolved["executor"], settings)
    settings.pop("datacenters", None)
    return {**resolved, "settings": settings, "datacenter": datacenter}


def check_row(db, data: DeployConfigInput) -> Dict[str, Any]:
    """Validate a row to be saved, as it would combine with the rows it pairs with.

    A default row must be complete. An override must be complete once merged with
    the default -- and each existing override must still be complete if the
    default changes underneath it.
    """
    from core.models import DeployConfig

    others = {r.environment: r for r in db.query(DeployConfig).filter(
        DeployConfig.repository == data.repository).all()}
    row = (data.executor, data.settings)

    if data.environment == DEFAULT_ENVIRONMENT:
        validate(*row)
        for env, override in others.items():
            if env == DEFAULT_ENVIRONMENT:
                continue
            try:
                validate(*merge(row, _row(override)))
            except ValueError as e:
                raise ValueError(f"The {env!r} override would become invalid: {e}")
        return validate(*row)

    default = others.get(DEFAULT_ENVIRONMENT)
    return validate(*merge(default and _row(default), row))


def summarise(rows: List) -> List[Dict[str, Any]]:
    return [
        {
            "id": r.id,
            "repository": r.repository,
            "environment": r.environment,
            "executor": r.executor,
            "settings": json.loads(r.settings or "{}"),
            "updated_by": r.updated_by,
            "updated_at": r.updated_at,
        }
        for r in rows
    ]


# --- Who may deploy ---------------------------------------------------------

ROLE_RANK = {"viewer": 0, "editor": 1, "admin": 2}
DEFAULT_PERMISSION = {"min_role": "editor", "users": []}


class DeployPermissionInput(BaseModel):
    repository: str
    environment: str = DEFAULT_ENVIRONMENT
    min_role: Literal["editor", "admin"] = "editor"
    # Usernames; empty means anyone with min_role. When set, only these users
    # (who must also hold min_role) may deploy.
    users: List[str] = []

    @field_validator("repository", "environment")
    @classmethod
    def not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("environment")
    @classmethod
    def environment_lowercase(cls, v: str) -> str:
        return env_key(v)

    @field_validator("users")
    @classmethod
    def clean_users(cls, v: List[str]) -> List[str]:
        return sorted({u.strip() for u in v if u.strip()})


def resolve_permission(db, repository: str, environment: str) -> Dict[str, Any]:
    """The deploy rule for a change: its environment's row, else the default row."""
    from core.models import DeployPermission

    environment = env_key(environment)

    rows = {r.environment: r for r in db.query(DeployPermission).filter(
        DeployPermission.repository == repository,
        DeployPermission.environment.in_([DEFAULT_ENVIRONMENT, environment]),
    )}
    row = rows.get(environment) or rows.get(DEFAULT_ENVIRONMENT)
    if row is None:
        return {**DEFAULT_PERMISSION, "from": None}
    return {"min_role": row.min_role, "users": json.loads(row.users or "[]"), "from": row.environment}


def can_deploy(db, user: Dict[str, Any], repository: str, environment: str) -> Tuple[bool, Optional[str]]:
    rule = resolve_permission(db, repository, environment)
    role = user.get("role") or "viewer"
    if ROLE_RANK.get(role, 0) < ROLE_RANK[rule["min_role"]]:
        return False, f"Deploying {repository} to {environment} requires the {rule['min_role']} role"
    if rule["users"] and user.get("username") not in rule["users"]:
        return False, f"Only {', '.join(rule['users'])} may deploy {repository} to {environment}"
    return True, None


def summarise_permissions(rows: List) -> List[Dict[str, Any]]:
    return [
        {
            "id": r.id,
            "repository": r.repository,
            "environment": r.environment,
            "min_role": r.min_role,
            "users": json.loads(r.users or "[]"),
            "updated_by": r.updated_by,
            "updated_at": r.updated_at,
        }
        for r in rows
    ]
