"""Out-of-state resources: what the cloud has that no known state manages.

A refresh-only plan only sees resources already in the state. To find the others, the
executor also reads the provider's list data sources (e.g. `aws_instances`) with the
workspace's own provider configuration and credentials; Diffplane compares the IDs
with the managed resources of every checked workspace. Read-only: data sources are
read by a plan that is never applied.

Each kind maps one list data source to the resource type it lists and the state
attribute that holds the same identifier.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional

PROVIDER = "hashicorp/aws"


@dataclass(frozen=True)
class Kind:
    name: str              # key in DriftTarget.inventory
    resource_type: str     # what the IDs are, in state
    data_source: str
    attribute: str         # list attribute of the data source
    state_key: str         # identity key of the managed resource (terraform_server IDENTITY_KEYS)
    body: str = ""
    note: str = ""


CATALOG: List[Kind] = [
    Kind("aws_instance", "aws_instance", "aws_instances", "ids", "id",
         'instance_state_names = ["pending", "running", "stopping", "stopped"]',
         "EC2 instances not terminated"),
    Kind("aws_vpc", "aws_vpc", "aws_vpcs", "ids", "id",
         'filter {\n    name   = "is-default"\n    values = ["false"]\n  }', "VPCs except the default VPC"),
    Kind("aws_subnet", "aws_subnet", "aws_subnets", "ids", "id",
         'filter {\n    name   = "default-for-az"\n    values = ["false"]\n  }', "subnets except default subnets"),
    Kind("aws_nat_gateway", "aws_nat_gateway", "aws_nat_gateways", "ids", "id",
         'filter {\n    name   = "state"\n    values = ["pending", "available"]\n  }', "NAT gateways"),
    Kind("aws_db_instance", "aws_db_instance", "aws_db_instances", "instance_identifiers", "identifier",
         note="RDS instances"),
    Kind("aws_lambda_function", "aws_lambda_function", "aws_lambda_functions", "function_names", "function_name",
         note="Lambda functions"),
    Kind("aws_iam_role", "aws_iam_role", "aws_iam_roles", "names", "name",
         note="IAM roles; lists AWS service-linked roles too, so off by default (or ignore aws_iam_role:AWSServiceRole*)"),
]
BY_NAME: Dict[str, Kind] = {k.name: k for k in CATALOG}
DEFAULT_KINDS = [k.name for k in CATALOG if k.name != "aws_iam_role"]


class InventoryError(ValueError):
    pass


def kinds(names: Optional[List[str]]) -> List[Kind]:
    unknown = [n for n in names or [] if n not in BY_NAME]
    if unknown:
        raise InventoryError(f"unknown inventory kind(s): {', '.join(unknown)} (known: {', '.join(BY_NAME)})")
    return [BY_NAME[n] for n in names or []]


def hcl(names: Optional[List[str]]) -> str:
    """The data sources the executor adds to the workspace for its inventory plan.
    Their names start with terraform_server.INVENTORY_PREFIX."""
    blocks = []
    for k in kinds(names):
        body = f"\n  {k.body}\n" if k.body else ""
        blocks.append(f'data "{k.data_source}" "diffplane_inventory_{k.name}" {{{body}}}')
    return "# Added by Diffplane's drift check; read by a plan that is never applied.\n" + "\n\n".join(blocks) + "\n"


def listed(inventory: Dict[str, Dict], names: Optional[List[str]]) -> Dict[str, List[str]]:
    """resource type -> the identifiers the cloud listed."""
    out: Dict[str, List[str]] = {}
    for k in kinds(names):
        values = (inventory or {}).get(k.name) or {}
        ids = values.get(k.attribute) or []
        out[k.resource_type] = sorted({str(i) for i in ids if i})
    return out
