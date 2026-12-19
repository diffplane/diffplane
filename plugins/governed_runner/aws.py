"""Starting runner containers in AWS: ECS (Fargate or EC2) and EKS.

Diffplane holds no AWS keys. Its pod's own role (the Helm chart's service account,
through EKS Pod Identity or IRSA) assumes the launcher role of the runner's account
(`role_arn`), with the deployment id as the session name and the person who asked
for the deployment as the source identity, so CloudTrail in that account shows
which deployment, and whose, started every task. The launcher role may do only what
docs/iam/launcher-role-policy.json allows: start the runner task family in one
cluster, watch and stop those tasks, and pass the two runner roles to ECS.

All calls are synchronous boto3; the plugin runs them in a thread.
"""

import base64
import json
import logging
import re
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

ECR_IMAGE = re.compile(r"(\d{12})\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?/([^:@]+)(?::([\w][\w.-]{0,127}))?$")
MANIFEST_TYPES = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
SESSION_NAME = re.compile(r"[^\w+=,.@-]")
# Fields of a task definition that RegisterTaskDefinition takes back unchanged.
TASK_DEFINITION_FIELDS = (
    "family", "taskRoleArn", "executionRoleArn", "networkMode", "containerDefinitions", "volumes",
    "placementConstraints", "requiresCompatibilities", "cpu", "memory", "pidMode", "ipcMode",
    "proxyConfiguration", "inferenceAccelerators", "ephemeralStorage", "runtimePlatform",
)


class LaunchError(RuntimeError):
    """The runner could not be started or watched; the message says why."""


def _boto3():
    import boto3
    return boto3


def _error(e: Exception) -> str:
    response = getattr(e, "response", None) or {}
    err = response.get("Error") or {}
    return f"{err.get('Code')}: {err.get('Message')}" if err else str(e)


def session_name(deployment_id: str) -> str:
    return SESSION_NAME.sub("-", f"diffplane-{deployment_id}")[:64]


def assume(defn, *, deployment_id: str, requested_by: Optional[str] = None,
           source_identity: bool = True) -> Tuple[Any, Dict[str, Any]]:
    """A boto3 session in the runner's account, and what to record about it."""
    boto3 = _boto3()
    hub = boto3.Session(region_name=defn.region)
    name = session_name(deployment_id)
    info: Dict[str, Any] = {"environment": getattr(defn, "environment", None), "account_id": defn.account_id, "region": defn.region, "role_arn": defn.role_arn,
                            "session_name": name}
    try:
        if defn.role_arn:
            kwargs: Dict[str, Any] = {"RoleArn": defn.role_arn, "RoleSessionName": name, "DurationSeconds": 3600}
            if defn.external_id:
                kwargs["ExternalId"] = defn.external_id
            if source_identity and requested_by:
                kwargs["SourceIdentity"] = SESSION_NAME.sub("-", requested_by)[:64]
                info["source_identity"] = kwargs["SourceIdentity"]
            creds = hub.client("sts").assume_role(**kwargs)
            info["assumed_role_arn"] = creds["AssumedRoleUser"]["Arn"]
            c = creds["Credentials"]
            session = boto3.Session(aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"],
                                    aws_session_token=c["SessionToken"], region_name=defn.region)
        else:
            session = hub
            identity = session.client("sts").get_caller_identity()
            info["assumed_role_arn"] = identity.get("Arn")
            if identity.get("Account") != defn.account_id:
                raise LaunchError(f"No launcher role is set and Diffplane's own role is in account "
                                  f"{identity.get('Account')}, not {defn.account_id}")
    except LaunchError:
        raise
    except Exception as e:
        raise LaunchError(f"Could not assume {defn.role_arn or 'Diffplane own role'}: {_error(e)}")
    return session, info


# --- images --------------------------------------------------------------------

def _registry_digest(image: str, timeout: float = 10.0) -> str:
    """The digest of image:tag on a Docker Registry v2 (anonymous pull access)."""
    ref, _, tag = image.rpartition(":") if ":" in image.rsplit("/", 1)[-1] else (image, "", "latest")
    first = ref.split("/", 1)[0]
    if "." in first or ":" in first or first == "localhost":
        registry, repo = ref.split("/", 1)
    else:  # Docker Hub
        registry, repo = "registry-1.docker.io", ref if "/" in ref else f"library/{ref}"
    url = f"https://{registry}/v2/{repo}/manifests/{tag}"
    headers = {"Accept": MANIFEST_TYPES}
    r = requests.head(url, headers=headers, timeout=timeout)
    if r.status_code == 401 and "bearer" in r.headers.get("WWW-Authenticate", "").lower():
        params = dict(re.findall(r'(\w+)="([^"]*)"', r.headers["WWW-Authenticate"]))
        realm = params.pop("realm", None)
        if not realm:
            raise LaunchError("The registry asked for a token without saying where to get it")
        t = requests.get(realm, params=params, timeout=timeout)
        t.raise_for_status()
        token = t.json().get("token") or t.json().get("access_token")
        headers["Authorization"] = f"Bearer {token}"
        r = requests.head(url, headers=headers, timeout=timeout)
    if r.status_code != 200 or not r.headers.get("Docker-Content-Digest"):
        raise LaunchError(f"{registry} answered HTTP {r.status_code} for {repo}:{tag}; a private registry needs "
                          "the digest entered by hand (image@sha256:...)")
    return r.headers["Docker-Content-Digest"]


def resolve_image(image: str, session=None) -> Dict[str, Any]:
    """Pin an image reference to its digest. ECR images are looked up with the
    runner account's session (ecr:DescribeImages); others on their registry."""
    image = image.strip()
    if "@sha256:" in image:
        ref, digest = image.split("@", 1)
        return {"image": ref, "image_digest": digest, "source": "given"}
    m = ECR_IMAGE.match(image)
    if m:
        registry_id, region, repo, tag = m.group(1), m.group(2), m.group(3), m.group(4) or "latest"
        if session is None:
            raise LaunchError("An ECR image is resolved with the runner account's role: fill in the account first")
        try:
            out = session.client("ecr", region_name=region).describe_images(
                registryId=registry_id, repositoryName=repo, imageIds=[{"imageTag": tag}])
        except Exception as e:
            raise LaunchError(f"ECR could not describe {repo}:{tag}: {_error(e)}")
        detail = out["imageDetails"][0]
        return {"image": image, "image_digest": detail["imageDigest"], "source": "ecr",
                "pushed_at": str(detail.get("imagePushedAt") or ""), "tags": detail.get("imageTags") or []}
    return {"image": image, "image_digest": _registry_digest(image), "source": "registry"}


# --- ECS -----------------------------------------------------------------------

def ecs_task_definition(ecs, defn) -> str:
    """The task definition revision to run: the family's newest revision if it runs
    the approved image, else (register_task_definition) a new revision of it with
    only the image changed. Its roles, logging and `secrets` are kept as they are."""
    try:
        td = ecs.describe_task_definition(taskDefinition=defn.task_definition_family)["taskDefinition"]
    except Exception as e:
        raise LaunchError(f"Could not read task definition family {defn.task_definition_family}: {_error(e)}")
    containers = td.get("containerDefinitions") or []
    target = next((c for c in containers if c.get("name") == defn.container_name), None)
    if target is None:
        raise LaunchError(f"Task definition {td.get('taskDefinitionArn')} has no container named "
                          f"{defn.container_name!r} (it has {', '.join(c.get('name', '?') for c in containers)})")
    if target.get("image") == defn.pinned_image():
        return td["taskDefinitionArn"]
    if not defn.register_task_definition:
        raise LaunchError(f"{td['taskDefinitionArn']} runs {target.get('image')}, not the approved "
                          f"{defn.pinned_image()}; update the task definition or let Diffplane register it")
    new = {k: td[k] for k in TASK_DEFINITION_FIELDS if td.get(k) not in (None, [], {})}
    new["containerDefinitions"] = [{**c, "image": defn.pinned_image()} if c.get("name") == defn.container_name else c
                                   for c in containers]
    try:
        return ecs.register_task_definition(**new)["taskDefinition"]["taskDefinitionArn"]
    except Exception as e:
        raise LaunchError(f"Could not register a revision of {defn.task_definition_family} with the approved image: "
                          f"{_error(e)}")


def secret_count(ecs, defn) -> Optional[int]:
    """How many secrets the task definition injects. Their names and sources are
    not read out or shown."""
    try:
        td = ecs.describe_task_definition(taskDefinition=defn.task_definition_family)["taskDefinition"]
    except Exception:
        return None
    return sum(len(c.get("secrets") or []) for c in td.get("containerDefinitions") or [])


def ecs_run(ecs, defn, task_definition_arn: str, env: Dict[str, str], command: List[str], job_id: str) -> str:
    kwargs: Dict[str, Any] = {
        "cluster": defn.cluster,
        "taskDefinition": task_definition_arn,
        "count": 1,
        "startedBy": f"diffplane-{job_id}"[:36],
        "overrides": {"containerOverrides": [{
            "name": defn.container_name,
            "environment": [{"name": k, "value": v} for k, v in sorted(env.items())],
            "command": command,
        }]},
    }
    if defn.launch_type == "FARGATE":
        kwargs["launchType"] = "FARGATE"
    if defn.subnets:
        kwargs["networkConfiguration"] = {"awsvpcConfiguration": {
            "subnets": defn.subnets, "securityGroups": defn.security_groups,
            "assignPublicIp": "ENABLED" if defn.assign_public_ip else "DISABLED"}}
    try:
        out = ecs.run_task(**kwargs)
    except Exception as e:
        raise LaunchError(f"ecs:RunTask failed: {_error(e)}")
    if out.get("failures") or not out.get("tasks"):
        raise LaunchError(f"ecs:RunTask started nothing: {out.get('failures')}")
    return out["tasks"][0]["taskArn"]


@dataclass
class Status:
    done: bool
    exit_code: Optional[int] = None
    reason: Optional[str] = None
    state: Optional[str] = None


def ecs_status(ecs, defn, task_arn: str) -> Status:
    try:
        tasks = ecs.describe_tasks(cluster=defn.cluster, tasks=[task_arn]).get("tasks") or []
    except Exception as e:
        raise LaunchError(f"ecs:DescribeTasks failed: {_error(e)}")
    if not tasks:
        return Status(True, None, "the task no longer exists", "MISSING")
    task = tasks[0]
    container = next((c for c in task.get("containers") or [] if c.get("name") == defn.container_name), {})
    if task.get("lastStatus") != "STOPPED":
        return Status(False, state=task.get("lastStatus"))
    return Status(True, container.get("exitCode"), task.get("stoppedReason") or container.get("reason"), "STOPPED")


def ecs_stop(ecs, defn, task_arn: str, reason: str) -> None:
    try:
        ecs.stop_task(cluster=defn.cluster, task=task_arn, reason=reason[:255])
    except Exception as e:
        logger.error("Could not stop %s: %s", task_arn, _error(e))


def ecs_access(session, defn) -> Dict[str, Any]:
    """What the launcher role can see, for the admin's 'Test access'."""
    ecs = session.client("ecs")
    result: Dict[str, Any] = {}
    try:
        ecs.list_tasks(cluster=defn.cluster, maxResults=1)
        result["cluster"] = f"ecs:ListTasks on {defn.cluster}: allowed"
    except Exception as e:
        result["cluster_error"] = f"ecs:ListTasks on {defn.cluster}: {_error(e)}"
    try:
        td = ecs.describe_task_definition(taskDefinition=defn.task_definition_family)["taskDefinition"]
        result["task_definition"] = td["taskDefinitionArn"]
        result["containers"] = [c.get("name") for c in td.get("containerDefinitions") or []]
        result["task_role"] = td.get("taskRoleArn")
        result["secrets_in_task_definition"] = sum(len(c.get("secrets") or [])
                                                   for c in td.get("containerDefinitions") or [])
    except Exception as e:
        result["task_definition_error"] = f"ecs:DescribeTaskDefinition {defn.task_definition_family}: {_error(e)}"
    return result


# --- EKS -----------------------------------------------------------------------

class Kube:
    """The few Kubernetes API calls a runner Job needs, authenticated as the
    launcher role through an EKS access entry."""

    def __init__(self, session, defn):
        self.defn = defn
        try:
            cluster = session.client("eks").describe_cluster(name=defn.cluster)["cluster"]
        except Exception as e:
            raise LaunchError(f"eks:DescribeCluster {defn.cluster}: {_error(e)}")
        self.endpoint = cluster["endpoint"].rstrip("/")
        self._ca = tempfile.NamedTemporaryFile(prefix="eks-ca-", suffix=".pem")
        self._ca.write(base64.b64decode(cluster["certificateAuthority"]["data"]))
        self._ca.flush()
        self.token = self._token(session, defn.cluster, defn.region)

    @staticmethod
    def _token(session, cluster: str, region: str) -> str:
        from botocore.signers import RequestSigner
        sts = session.client("sts", region_name=region)
        signer = RequestSigner(sts.meta.service_model.service_id, region, "sts", "v4",
                               session.get_credentials(), session.events)
        url = signer.generate_presigned_url({
            "method": "GET", "url": f"https://sts.{region}.amazonaws.com/?Action=GetCallerIdentity&Version=2011-06-15",
            "body": {}, "headers": {"x-k8s-aws-id": cluster}, "context": {}},
            region_name=region, expires_in=60, operation_name="")
        return "k8s-aws-v1." + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")

    def request(self, method: str, path: str, body: Optional[Dict] = None, params: Optional[Dict] = None):
        r = requests.request(method, f"{self.endpoint}{path}", json=body, params=params, timeout=20,
                             headers={"Authorization": f"Bearer {self.token}"}, verify=self._ca.name)
        if r.status_code >= 400:
            raise LaunchError(f"Kubernetes {method} {path}: HTTP {r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    def close(self):
        self._ca.close()


def job_name(job_id: str) -> str:
    return f"diffplane-{job_id[:20].lower()}"


def eks_job_manifest(defn, env: Dict[str, str], command: List[str], job_id: str) -> Dict[str, Any]:
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job_name(job_id), "namespace": defn.namespace,
                     "labels": {"app.kubernetes.io/managed-by": "diffplane", "diffplane.dev/job": job_id[:63]}},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": defn.timeout_minutes * 60,
            "ttlSecondsAfterFinished": 3600,
            "template": {
                "metadata": {"labels": {"app.kubernetes.io/managed-by": "diffplane"}},
                "spec": {
                    "restartPolicy": "Never",
                    "serviceAccountName": defn.service_account,
                    "containers": [{
                        "name": "runner",
                        "image": defn.pinned_image(),
                        "command": command,
                        "env": [{"name": k, "value": v} for k, v in sorted(env.items())],
                        "envFrom": [{"secretRef": {"name": s}} for s in defn.secret_refs],
                        "resources": {"requests": {"cpu": defn.cpu, "memory": defn.memory},
                                      "limits": {"memory": defn.memory}},
                        "securityContext": {"allowPrivilegeEscalation": False,
                                            "capabilities": {"drop": ["ALL"]}},
                    }],
                },
            },
        },
    }


def eks_run(kube: Kube, defn, env, command, job_id) -> str:
    kube.request("POST", f"/apis/batch/v1/namespaces/{defn.namespace}/jobs",
                 eks_job_manifest(defn, env, command, job_id))
    return job_name(job_id)


def eks_status(kube: Kube, defn, name: str) -> Status:
    job = kube.request("GET", f"/apis/batch/v1/namespaces/{defn.namespace}/jobs/{name}")
    st = job.get("status") or {}
    if not st.get("succeeded") and not st.get("failed"):
        return Status(False, state="Running" if st.get("active") else "Pending")
    pods = kube.request("GET", f"/api/v1/namespaces/{defn.namespace}/pods",
                        params={"labelSelector": f"job-name={name}"}).get("items") or []
    exit_code, reason = None, None
    for pod in pods:
        for cs in (pod.get("status") or {}).get("containerStatuses") or []:
            term = (cs.get("state") or {}).get("terminated")
            if term:
                exit_code, reason = term.get("exitCode"), term.get("reason")
    if exit_code is None:
        exit_code = 0 if st.get("succeeded") else 1
        conditions = [c.get("message") or c.get("reason") for c in st.get("conditions") or []]
        reason = "; ".join(filter(None, conditions)) or None
    return Status(True, exit_code, reason, "Complete" if st.get("succeeded") else "Failed")


def eks_stop(kube: Kube, defn, name: str) -> None:
    try:
        kube.request("DELETE", f"/apis/batch/v1/namespaces/{defn.namespace}/jobs/{name}",
                     {"propagationPolicy": "Background"})
    except LaunchError as e:
        logger.error("Could not delete Job %s: %s", name, e)


def eks_access(session, defn) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    try:
        kube = Kube(session, defn)
    except LaunchError as e:
        return {"cluster_error": str(e)}
    try:
        kube.request("GET", f"/apis/batch/v1/namespaces/{defn.namespace}/jobs", params={"limit": 1})
        result["cluster"] = f"list Jobs in {defn.cluster}/{defn.namespace}: allowed"
    except LaunchError as e:
        result["cluster_error"] = str(e)
    finally:
        kube.close()
    return result


def describe(value: Any) -> str:
    return json.dumps(value, default=str, sort_keys=True)
