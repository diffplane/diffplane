"""The AWS environments runners may start in, as the Helm chart lists them.

Diffplane's own AWS role (the Helm chart's service account) may assume one launcher
role per runner account. Which roles those are is not something an admin types in
the GUI: the Helm chart lists them (`governedRunner.environments`, rendered into
GOVERNED_RUNNER_ENVIRONMENTS), so adding an account goes through the same review
as any other change to the deployment, and the list is in version control.

    [{"name": "prod", "account_id": "111111111111", "region": "eu-central-1",
      "role_arn": "arn:aws:iam::111111111111:role/diffplane-launcher",
      "external_id": "diffplane-prod", "deploy_environments": ["production"],
      "description": "Production"}]

A runner definition names its environment. When it is proposed, the account,
region, role and external id are copied from this list into the definition, so the
admin who approves sees, and the governance key signs, exactly the role that will
be assumed. Before every launch, access test and ECR lookup the definition is
checked against the list again: an environment removed from the chart, or one
whose role, account, region or external id changed, stops the runner until a new
version is approved. Fail closed.

`deploy_environments` keeps environments apart: a deployment to Diffplane
environment "staging" cannot run on a runner in an AWS environment that lists only
"production". Empty: any.
"""

import json
import os
import re
from typing import Dict, List, Optional

from pydantic import BaseModel, ValidationError, field_validator, model_validator

from .definitions import ACCOUNT_ID, REGION, ROLE_ARN

SETTING = "GOVERNED_RUNNER_ENVIRONMENTS"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
# What a runner definition copies from its environment; a difference is a change.
FIELDS = ("account_id", "region", "role_arn", "external_id")


class AwsEnvironmentError(ValueError):
    """GOVERNED_RUNNER_ENVIRONMENTS is unusable, or a definition does not match it."""


class Environment(BaseModel):
    name: str
    account_id: str
    region: str
    # Empty: Diffplane's own role, used directly; only in Diffplane's own account.
    role_arn: Optional[str] = None
    external_id: Optional[str] = None
    deploy_environments: List[str] = []
    description: Optional[str] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        if not NAME.fullmatch(v or ""):
            raise ValueError("1-32 lowercase letters, digits and '-'")
        return v

    @field_validator("account_id", mode="before")
    @classmethod
    def _account(cls, v):
        v = str(v or "")
        if not ACCOUNT_ID.fullmatch(v):
            raise ValueError("12 digits, quoted in YAML")
        return v

    @field_validator("region")
    @classmethod
    def _region(cls, v):
        if not REGION.fullmatch(v or ""):
            raise ValueError("an AWS region, e.g. eu-central-1")
        return v

    @field_validator("role_arn", "external_id", "description")
    @classmethod
    def _blank(cls, v):
        return (v or "").strip() or None

    @field_validator("deploy_environments")
    @classmethod
    def _deploy(cls, v):
        return sorted({str(e).strip().lower() for e in v or [] if str(e).strip()})

    @model_validator(mode="after")
    def _role(self):
        if self.role_arn:
            m = ROLE_ARN.fullmatch(self.role_arn)
            if not m:
                raise ValueError("role_arn: an IAM role ARN, arn:aws:iam::<account>:role/<name>")
            if m.group(1) != self.account_id:
                raise ValueError(f"role_arn is in account {m.group(1)}, not {self.account_id}")
        return self

    def fields(self) -> Dict[str, Optional[str]]:
        return {f: getattr(self, f) for f in FIELDS}

    def allows(self, deploy_environment: Optional[str]) -> bool:
        return not self.deploy_environments or (deploy_environment or "").strip().lower() in self.deploy_environments


def load(raw: Optional[str] = None) -> Dict[str, Environment]:
    """The environments by name; {} when none are configured."""
    raw = os.getenv(SETTING, "") if raw is None else raw
    if not raw.strip():
        return {}
    try:
        items = json.loads(raw)
    except ValueError as e:
        raise AwsEnvironmentError(f"{SETTING} is not JSON: {e}")
    if not isinstance(items, list):
        raise AwsEnvironmentError(f"{SETTING} must be a JSON list of environments")
    out: Dict[str, Environment] = {}
    for i, item in enumerate(items):
        try:
            env = Environment(**item) if isinstance(item, dict) else None
        except ValidationError as e:
            where = (item.get("name") if isinstance(item, dict) else None) or f"#{i + 1}"
            raise AwsEnvironmentError(f"{SETTING} environment {where}: " + "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'value'}: {err['msg'].removeprefix('Value error, ')}"
                for err in e.errors()))
        if env is None:
            raise AwsEnvironmentError(f"{SETTING} entry #{i + 1} is not an object")
        if env.name in out:
            raise AwsEnvironmentError(f"{SETTING} names environment {env.name} twice")
        out[env.name] = env
    return out


def get(name: Optional[str], envs: Optional[Dict[str, Environment]] = None) -> Environment:
    envs = load() if envs is None else envs
    if not envs:
        raise AwsEnvironmentError("No AWS environments are configured: list them in the Helm chart "
                                "(governedRunner.environments, GOVERNED_RUNNER_ENVIRONMENTS)")
    env = envs.get((name or "").strip())
    if env is None:
        raise AwsEnvironmentError(f"environment {name!r} is not in the Helm chart's list "
                                f"({', '.join(sorted(envs))})")
    return env


def check(defn, deploy_environment: Optional[str] = None,
          envs: Optional[Dict[str, Environment]] = None) -> Environment:
    """The environment of an approved definition, still as approved, or AwsEnvironmentError."""
    env = get(defn.environment, envs)
    changed = [f for f in FIELDS if getattr(defn, f) != getattr(env, f)]
    if changed:
        raise AwsEnvironmentError(
            f"the Helm chart's environment {env.name} changed since this version was approved ("
            + ", ".join(f"{f}: {getattr(defn, f) or '-'} -> {getattr(env, f) or '-'}" for f in changed)
            + "); propose and approve a new version")
    if deploy_environment is not None and not env.allows(deploy_environment):
        raise AwsEnvironmentError(
            f"a deployment to {deploy_environment!r} may not run in AWS environment {env.name} "
            f"(it allows {', '.join(env.deploy_environments)})")
    return env


def public(envs: Dict[str, Environment]) -> List[Dict]:
    return [e.model_dump() for e in envs.values()]
