"""Runner definitions and the four-eyes rule over them. Everything here is pure.

A runner is where a deployment executes. Its definition says exactly that: the AWS
environment from the Helm chart's list (environments.py) with the account and role
Diffplane assumes to start it, the cluster, the container image pinned to a
digest, the plain environment variables, the network. For Ansible it is the
Receptor node.

A runner is governance: whoever changes the image or the role changes what every
deployment through it can do. So it changes four-eyes, like a change does:

* an admin proposes a version (a `runner_proposals` row, append-only);
* a different admin approves or rejects (a `runner_decisions` row, append-only,
  signed with the governance key over the proposal's definition);
* the newest approved version of a runner is in force; an approved "retire"
  proposal takes the runner out of use.

Fail closed: a decision that is unsigned where signatures are required, forged, or
made by the proposer makes the runner unusable, never its previous version.

Secrets are never part of a definition. Environment variables whose names look
like secrets are refused: secrets stay in the ECS task definition (`secrets`,
from Secrets Manager or SSM) or in a Kubernetes Secret, and Diffplane neither reads
nor shows them.
"""

import json
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

SIGNATURE_KIND = "runner_decision"
KINDS = ("ecs", "eks", "receptor")

RUNNER_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
ACCOUNT_ID = re.compile(r"\d{12}")
REGION = re.compile(r"[a-z]{2}(-gov)?-[a-z]+-\d")
ROLE_ARN = re.compile(r"arn:aws[a-z-]*:iam::(\d{12}):role/[\w+=,.@/-]{1,512}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
K8S_NAME = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")
AWS_ID = re.compile(r"(subnet|sg)-[0-9a-f]{8,17}")
# Names that hold secrets. They belong in the task definition or a Kubernetes Secret.
SECRET_ENV = re.compile(r"(PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE|CREDENTIAL|API_?KEY|ACCESS_?KEY|SESSION_?KEY|AUTH)",
                        re.IGNORECASE)
# Set by Diffplane for every job; a definition may not override them.
RESERVED_ENV = re.compile(r"(DIFFPLANE_.*|AWS_.*|TF_HTTP_.*)")


class DefinitionError(ValueError):
    """A definition that may not be proposed."""


def _env(v: Dict[str, str]) -> Dict[str, str]:
    out = {}
    for name, value in (v or {}).items():
        name = str(name).strip()
        if not ENV_NAME.fullmatch(name):
            raise ValueError(f"{name!r} is not an environment variable name")
        if RESERVED_ENV.fullmatch(name):
            raise ValueError(f"{name} is set by Diffplane for every job")
        if SECRET_ENV.search(name):
            raise ValueError(f"{name} looks like a secret: secrets go in the task definition's `secrets` "
                             "(ECS) or a Kubernetes Secret (EKS), never in Diffplane")
        value = str(value)
        if len(value) > 4096:
            raise ValueError(f"{name} is longer than 4096 characters")
        out[name] = value
    if len(out) > 100:
        raise ValueError("at most 100 environment variables")
    return dict(sorted(out.items()))


class _Aws(BaseModel):
    # The Helm chart's environment (environments.py). account_id, region, role_arn
    # and external_id are copied from it when the version is proposed.
    environment: str = Field(description="AWS environment from the Helm chart, e.g. prod")
    account_id: str = Field(description="AWS account the runner starts in")
    region: str
    # Empty: Diffplane's own role (from the Helm chart's service account) is used
    # directly, which works only in Diffplane's own account.
    role_arn: Optional[str] = Field(None, description="Launcher role Diffplane assumes in that account")
    external_id: Optional[str] = Field(None, description="sts:ExternalId the launcher role's trust policy requires")
    cluster: str
    image: str = Field(description="Image reference, e.g. 123456789012.dkr.ecr.eu-central-1.amazonaws.com/tofu:1.11")
    image_digest: str = Field(description="sha256:... the image is pinned to; resolved from the registry")
    env: Dict[str, str] = {}
    command: Optional[List[str]] = Field(None, description="Empty: Diffplane's bootstrap (needs sh, curl, tar)")
    tofu_binary: str = "tofu"
    timeout_minutes: int = Field(60, ge=1, le=24 * 60)

    @field_validator("environment")
    @classmethod
    def _environment(cls, v):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", v or ""):
            raise ValueError("an environment from the Helm chart's list, e.g. prod")
        return v

    @field_validator("account_id")
    @classmethod
    def _account(cls, v):
        if not ACCOUNT_ID.fullmatch(v or ""):
            raise ValueError("12 digits")
        return v

    @field_validator("region")
    @classmethod
    def _region(cls, v):
        if not REGION.fullmatch(v or ""):
            raise ValueError("an AWS region, e.g. eu-central-1")
        return v

    @field_validator("role_arn", "external_id")
    @classmethod
    def _blank(cls, v):
        return (v or "").strip() or None

    @field_validator("image_digest")
    @classmethod
    def _digest(cls, v):
        if not DIGEST.fullmatch(v or ""):
            raise ValueError("sha256: followed by 64 hex digits (use 'Check image' to resolve it)")
        return v

    @field_validator("image")
    @classmethod
    def _image(cls, v):
        v = (v or "").strip()
        if not v or len(v) > 512 or any(c.isspace() for c in v):
            raise ValueError("an image reference")
        return v.split("@", 1)[0]

    @field_validator("env")
    @classmethod
    def _env(cls, v):
        return _env(v)

    @field_validator("tofu_binary")
    @classmethod
    def _binary(cls, v):
        if v not in ("tofu", "terraform"):
            raise ValueError("tofu or terraform")
        return v

    @model_validator(mode="after")
    def _role_in_account(self):
        if self.role_arn:
            m = ROLE_ARN.fullmatch(self.role_arn)
            if not m:
                raise ValueError("role_arn: an IAM role ARN, arn:aws:iam::<account>:role/<name>")
            if m.group(1) != self.account_id:
                raise ValueError(f"role_arn is in account {m.group(1)}, not {self.account_id}")
        return self

    def pinned_image(self) -> str:
        return f"{self.image}@{self.image_digest}"


class EcsDefinition(_Aws):
    kind: Literal["ecs"] = "ecs"
    # The task definition family the launcher role may run (the IAM policy's
    # task-definition/<family>:*). Its roles, CPU, memory, logging and `secrets`
    # are kept; only the image changes.
    task_definition_family: str = "gitlab-runner"
    container_name: str = "runner"
    # Diffplane registers a revision of the family with the approved image
    # (ecs:RegisterTaskDefinition). Off: the family's newest revision must already
    # run exactly the approved image@digest, or the launch is refused.
    register_task_definition: bool = True
    launch_type: Literal["FARGATE", "EC2"] = "FARGATE"
    subnets: List[str] = []
    security_groups: List[str] = []
    assign_public_ip: bool = False

    @field_validator("subnets", "security_groups")
    @classmethod
    def _ids(cls, v):
        for i in v:
            if not AWS_ID.fullmatch(i):
                raise ValueError(f"{i!r} is not a subnet-/sg- id")
        return sorted(set(v))

    @field_validator("task_definition_family", "container_name", "cluster")
    @classmethod
    def _name(cls, v):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", v or ""):
            raise ValueError("letters, digits, '-' and '_'")
        return v

    @model_validator(mode="after")
    def _network(self):
        if self.launch_type == "FARGATE" and not self.subnets:
            raise ValueError("subnets: Fargate tasks need at least one subnet")
        return self


class EksDefinition(_Aws):
    kind: Literal["eks"] = "eks"
    namespace: str = "diffplane-runners"
    # Its IAM role (EKS Pod Identity or IRSA) is the role the job deploys with.
    service_account: str = "gitlab-runner"
    # Kubernetes Secrets mounted as environment variables (envFrom), by name only.
    secret_refs: List[str] = []
    cpu: str = "1"
    memory: str = "2Gi"

    @field_validator("namespace", "service_account")
    @classmethod
    def _k8s(cls, v):
        if not K8S_NAME.fullmatch(v or ""):
            raise ValueError("a Kubernetes name")
        return v

    @field_validator("secret_refs")
    @classmethod
    def _refs(cls, v):
        for name in v:
            if not K8S_NAME.fullmatch(name):
                raise ValueError(f"{name!r} is not a Kubernetes Secret name")
        return sorted(set(v))

    @field_validator("cluster")
    @classmethod
    def _cluster(cls, v):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", v or ""):
            raise ValueError("an EKS cluster name")
        return v


class ReceptorDefinition(BaseModel):
    kind: Literal["receptor"] = "receptor"
    # The datacenter's ansible-runner node, as Receptor knows it.
    node_id: str
    datacenter: Optional[str] = None

    @field_validator("node_id")
    @classmethod
    def _node(cls, v):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", v or ""):
            raise ValueError("a Receptor node id")
        return v


MODELS = {"ecs": EcsDefinition, "eks": EksDefinition, "receptor": ReceptorDefinition}


def validate(kind: str, definition: Dict[str, Any]):
    """The definition as a model, defaults filled in, or DefinitionError."""
    model = MODELS.get(kind)
    if model is None:
        raise DefinitionError(f"kind must be one of {', '.join(KINDS)}")
    try:
        return model(**{**(definition or {}), "kind": kind})
    except ValidationError as e:
        raise DefinitionError("; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or kind}: {err['msg'].removeprefix('Value error, ')}"
            for err in e.errors()))


def check_runner_id(runner_id: str) -> str:
    runner_id = (runner_id or "").strip()
    if not RUNNER_ID.fullmatch(runner_id):
        raise DefinitionError("runner id: 2-63 lowercase letters, digits and '-'")
    return runner_id


def canonical(model) -> str:
    return json.dumps(model.model_dump(), sort_keys=True, separators=(",", ":"))


def load(kind: str, text: str):
    return MODELS[kind](**json.loads(text))


def _iso(value) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else value


def decision_record(proposal, decision) -> Dict[str, Any]:
    """What a decision's signature covers: the decision and the definition decided
    on, so editing either row afterwards breaks it."""
    return {
        "proposal_id": proposal.id,
        "runner_id": proposal.runner_id,
        "kind": proposal.kind,
        "definition": proposal.definition,
        "retire": bool(proposal.retire),
        "proposed_by": proposal.proposed_by,
        "decision": decision.decision,
        "decided_by": decision.decided_by,
        "decided_at": _iso(decision.decided_at),
    }


def check_decision(proposal, decision, verify, signatures_required: bool) -> Optional[str]:
    """Why a decision cannot be trusted, or None. `verify(record, signature)`."""
    if decision.decided_by == proposal.proposed_by:
        return f"version #{proposal.id} of runner {proposal.runner_id} was approved by its own proposer"
    if decision.signature:
        if not verify(decision_record(proposal, decision), decision.signature):
            return f"the decision on version #{proposal.id} of runner {proposal.runner_id} has an invalid signature"
    elif signatures_required:
        return f"the decision on version #{proposal.id} of runner {proposal.runner_id} is not signed"
    return None


def effective(proposals: Iterable, decisions: Iterable, runner_id: str, verify,
              signatures_required: bool) -> Tuple[Optional[Any], Optional[Any], Optional[str]]:
    """The approved (proposal, decision) of one runner in force, or why there is none.

    Returns (proposal, decision, error). (None, None, None): never approved.
    (proposal, decision, None) with proposal.retire: retired.
    """
    by_id = {p.id: p for p in proposals if p.runner_id == runner_id}
    best = None
    for d in decisions:
        p = by_id.get(d.proposal_id)
        if p is None:
            continue
        problem = check_decision(p, d, verify, signatures_required)
        if problem:
            return None, None, problem
        if d.decision == "approved" and (best is None or (d.decided_at, d.id) > (best[1].decided_at, best[1].id)):
            best = (p, d)
    return (best[0], best[1], None) if best else (None, None, None)


def redact(text: str, secrets: Iterable[str]) -> str:
    """The text with every secret value replaced by ***."""
    for s in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(s, "***")
    return text
