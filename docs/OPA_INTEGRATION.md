# OPA Policy Engine Integration

How Diffplane uses Open Policy Agent (OPA), which policy packages it queries, and how
to run OPA next to it.

## Overview

OPA is optional. Diffplane creates its OPA client only when `OPA_SERVER` is set
(`core/policy.py`; empty in the Helm chart's defaults). What it is used for:

| Package (file) | Diffplane reads | Used for |
|---|---|---|
| `diffplane.approval` (`policies/change_approval.rego`) | `required_approvers` | How many approvers a change needs (`services/approvals.py`). Diffplane never uses less than 2. |
| `diffplane.risk` (`policies/risk_assessment.rego`) | `risk_score`, `risk_level`, `risk_factors`, `recommendations`, and each `*_risk` term | The risk score and its explanation (`services/risk.py`, `services/policy_check.py`) |
| `diffplane.deployment_window` (`policies/deployment_window.rego`) | `allow`, `deny`, `warnings` | Whether a deployment or rollback may run now: checked when it is requested and again by the worker just before it runs |
| `diffplane.cost` (`policies/cost.rego`) | read by the two policies above, and by the `c3x` plugin | A third approver and cost risk above a workspace's threshold |

Without `OPA_SERVER`: every change needs exactly two approvers other than its author,
deployment windows and code freezes are not checked, and risk is not scored by policy.

With `OPA_SERVER` set, decisions fail closed: if OPA cannot be reached or returns an
error, the approval threshold cannot be read and deployments are refused, unless
`OPA_FAIL_OPEN=true` (then the minimum of two approvers applies and the deployment
goes ahead; at request time this is recorded as `policy.override` in the audit log).
Decisions time out after 5 seconds.

## Quick Start

### 1. Start OPA Server

OPA's REST API has no authentication by default: anyone who can reach it can
replace the policies (`PUT /v1/policies`) or their data (`PUT /v1/data`), and so
decide who may deploy. Run it with token authentication and the bundled
authorization policy (`policies/system/authz.rego`), which admits only callers
presenting `OPA_TOKEN` (the health endpoint stays open):

```bash
export OPA_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
docker run -d --name opa \
  -p 127.0.0.1:8181:8181 \
  -e OPA_TOKEN \
  -v "$PWD/policies:/policies:ro" \
  openpolicyagent/opa:0.68.0 \
  run --server --addr :8181 \
      --authentication=token --authorization=basic \
      --watch /policies
```

### 2. Load Policies

Policies are loaded from the read-only `/policies` mount; change them through a
reviewed commit. (Diffplane's own import API is off by default -- see
[COMPLIANCE_AND_POLICIES.md](COMPLIANCE_AND_POLICIES.md).) To inspect what is loaded:

```bash
curl -s -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/policies | python3 -m json.tool
```

### 3. Load Policy Data

Data changes policy outcomes just as much as Rego does, so treat it the same way:
keep it in version control (a `data.json` under `/policies`) rather than pushing it
ad hoc. For a local experiment:

```bash
curl -X PUT -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/diffplane_freezes \
  -d '{"year-end-release": {"reason": "Year-end release freeze", "until": "2027-01-04T08:00:00Z",
       "environments": ["production"]}}'
```

For a real freeze, commit the same JSON as a `data.json` in a directory OPA loads
(see [Code freezes](#code-freezes)).

### 4. Configure Diffplane

```bash
export OPA_SERVER=http://localhost:8181
export OPA_TOKEN=...   # the same value OPA was started with
```

## Policy Examples

### Change Approval Policy

Location: `policies/change_approval.rego`

- No auto-approval: `requires_approval` defaults to true and no rule sets it false.
- `required_approvers` defaults to 2. It is 3 when `input.change.security.level` is
  `elevated`, when it is `unknown` for a production change (both from the
  `security_scan` plugin), or when `data.diffplane.cost.requires_extra_approver`
  holds (`c3x` plugin). Diffplane takes the larger of this value and 2, so a policy
  can raise the number but not lower it.
- Approvals are given in Diffplane (UI or `POST /api/changes/{id}/approve` with the
  reviewed `commit_sha`) or, when an admin enables it for a GitLab project, read from
  GitLab merge request approvals and recorded by Diffplane. Either way only approvals
  recorded for the commit being deployed count (`services/approvals.py`). The policy
  does not see individual approvals.
- `allow`, `deny`, `approval_reason` and the role rules in `is_authorized_approver`
  (low risk: editor or admin; medium: `team_lead` or admin; high: admin; production:
  `data.approvers.production`) are reported by `POST /api/changes/{id}/evaluate-policy`
  and in the release notes. They do not decide whether a change's approval counts.
  The `gitlab_cicd` and `github_actions` plugins query `diffplane/approval/allow` when
  someone approves a pipeline or workflow run there, with `risk_level` fixed to
  `medium`.

**Test the policy:**

```bash
# Check if change requires approval
curl -X POST -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/diffplane/approval/requires_approval \
  -d '{
    "input": {
      "change": {
        "environment": "production",
        "risk_level": "high",
        "plan_summary": {
          "add": [],
          "change": ["resource1"],
          "destroy": ["resource2"],
          "replace": []
        }
      }
    }
  }'

# Result: { "result": true }
```

**Check if approver is authorized:**

```bash
curl -X POST -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/diffplane/approval/allow \
  -d '{
    "input": {
      "change": {
        "environment": "production",
        "risk_level": "high"
      },
      "approved_by": {
        "username": "alice",
        "role": "admin"
      }
    }
  }'

# Result: { "result": true }
```

### Risk Assessment Policy

Location: `policies/risk_assessment.rego`

**Scoring terms** (summed into `risk_score`):
- Environment: production 30, staging 15, development 5, any other 0
- Destroyed resources: 20 per resource
- Replaced resources: 15 per resource
- Drift detected: 25 (`input.change.drift_detected`; set by the `tfdriftcheck` plugin)
- Resources added, changed or destroyed: more than 10: 10, more than 20: 15
- Database resources (a name in `resources_affected` containing `database`, `rds` or `sql`): 20
- Network/security resources (`security_group`, `firewall`, `vpc` or `subnet`): 15
- Security (`security_scan` plugin): known exploited 30, public exploit 20, new
  high/critical findings 10, past fix deadline 15, denied license 10
- Cost (`c3x` plugin, see `policies/cost.rego`): above the threshold 10, far above 20

**Risk levels:**
- Low: score < 30
- Medium: 30 ≤ score < 60
- High: 60 ≤ score < 90
- Critical: score ≥ 90

**Test risk assessment:**

```bash
curl -X POST -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/diffplane/risk \
  -d '{
    "input": {
      "change": {
        "environment": "production",
        "plan_summary": {
          "add": [],
          "change": [],
          "destroy": ["aws_rds_cluster.main"],
          "replace": []
        },
        "resources_affected": ["aws_rds_cluster.main"],
        "drift_detected": false
      }
    }
  }'

# Result (abridged; the package also returns each *_risk term):
# {
#   "result": {
#     "risk_level": "high",
#     "risk_score": 70,
#     "risk_factors": [
#       "Affects database resources (+20)",
#       "Destroys 1 resources (+20)",
#       "Environment: production (+30)"
#     ],
#     "recommendations": [
#       "Create runbook with rollback procedures",
#       "Estimate the monthly cost of this change (c3x plugin)",
#       "Requires senior engineer review",
#       "Run and pass all tests before production deployment",
#       "Schedule maintenance window and notify stakeholders",
#       "Take backups before applying destructive changes"
#     ]
#   }
# }
```

### Inputs from plugins

`input.change` is built by `core/policy.py` (`risk_input_for_change`): `change_id`,
`environment`, `author`, `risk_level`, `plan_summary`, `resources_affected`,
`tests_passed`, `drift_detected`, `has_runbook` and `cost`. Plugins add facts to it
before every decision:

| Input | Plugin | Used by |
|---|---|---|
| `input.change.security` (`level`, `reasons`, `known_exploited`, `public_exploits`, `new_high_critical`, `overdue`, `denied_licenses`, ...) | `security_scan` | `policies/change_approval.rego`: a third approver; `policies/risk_assessment.rego`: security risk. See [Security Scan](SECURITY_SCAN.md) |
| `input.change.cost` (`available`, `diff_monthly`, `currency`, `policy` with the cost rule in force) | `c3x` | `policies/cost.rego`: a third approver above the rule's threshold, and cost risk. See [Tofu Cost Estimation](TOFU_COST_ESTIMATION.md) |
| `input.change.drift_detected`, `input.change.drift` (`unresolved`, `targets`, `is_drift_change`) | `tfdriftcheck` | `policies/risk_assessment.rego`: +25 risk and a recommendation naming the drift change. See [Drift check](DRIFT_CHECK.md) |

A plugin that is not loaded adds nothing: `security` is then absent, `cost` is
`{"available": false}` and `drift_detected` comes from the change's payload (false
unless set there).

### Deployment Window Policy

Location: `policies/deployment_window.rego`

Diffplane sends `input.deployment` with `environment`, `datacenter`, `executor`,
`repository`, `change_id`, `timestamp` (now, UTC) and `is_emergency`. Diffplane always
sends `is_emergency: false`; there is no way to request an emergency deployment.

**Rules:**
- Development and staging: allowed at any time, outside a code freeze that covers them.
- Production without a datacenter: Monday to Friday, 09:00 to 17:00 UTC.
- Production with a datacenter: only inside that datacenter's window for the executor
  (or its `*` window). The defaults are for `dc1` and `dc2`; set your own as
  `data.diffplane_windows`, which replaces them. A datacenter or executor with no
  window is never deployed to.
- Any other environment name: never allowed (the policy has no `allow` rule for it).
- Holiday freeze (production): 24 December to 7 January, and whole days listed as
  `data.freeze_periods` (`["2026-12-31", ...]`).
- Code freezes: named, time-bound, as `data.diffplane_freezes` (below).
- `is_emergency: true` would bypass all of the above for production; Diffplane never
  sends it.

#### Code freezes

A code freeze stops every deployment it covers, however it is asked for: a GitLab
pipeline after a merge to `main`, an admin in the UI, an approved change. Nothing is
queued for later; the deployment is asked for again after the freeze. Declare it as
OPA data, kept in version control next to the policies, so the freeze itself is
reviewed and recorded:

```json
{
  "diffplane_freezes": {
    "year-end-release": {
      "reason": "Year-end release freeze",
      "from": "2026-12-18T00:00:00Z",
      "until": "2027-01-04T08:00:00Z",
      "environments": ["production"],
      "datacenters": ["dc1", "dc2"],
      "tools": ["terraform", "ansible"]
    }
  }
}
```

| Field | Required | Meaning |
|---|---|---|
| `until` | yes | RFC 3339 time, UTC; the freeze ends then |
| `from` | no | when it starts; default: already |
| `reason` | no | shown in every refusal |
| `environments`, `datacenters`, `tools` | no | what it covers; missing or empty: everything. Tools by executor name (`terraform` is OpenTofu, `ansible`, `task`, `argocd`) |

A refused request says which freeze and until when, for example in the GitLab job:
`Deployment window block: Code freeze year-end-release (Year-end release freeze) until
2027-01-04T08:00:00Z: no OpenTofu deployments to production`. The freeze is checked
when the deployment is requested and again just before it runs, so a deployment
queued before the freeze started does not start during it. Code freezes apply only
when `OPA_SERVER` is set.

**Test deployment window:**

```bash
# Check if deployment is allowed now
curl -X POST -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/diffplane/deployment_window/allow \
  -d '{
    "input": {
      "deployment": {
        "environment": "production",
        "timestamp": "2026-05-06T14:30:00Z",
        "is_emergency": false
      }
    }
  }'

# Result: { "result": true } (Wednesday at 2:30 PM UTC)
```

## Integration with Diffplane

### Using OPA Client

`opa_client.py` wraps the three main packages:

```python
from opa_client import get_opa_client

opa = get_opa_client()  # OPA_SERVER, OPA_TIMEOUT, OPA_TOKEN

# Approval policy (diffplane.approval)
result = await opa.check_approval(change_data)
print(f"Policy asks for {result['required_approvers']} approver(s)")

# Risk (diffplane.risk)
risk = await opa.assess_risk(change_data)
print(f"Risk: {risk['risk_level']} (score: {risk['risk_score']})")
print("Factors:", risk['risk_factors'])

# Deployment window (diffplane.deployment_window)
window = await opa.check_deployment_window({
    "environment": "production",
    "timestamp": datetime.utcnow().isoformat() + "Z",
    "is_emergency": False
})
if not window["allow"]:
    print("Deployment blocked:", window["deny"])
```

### API Endpoint

`POST /api/changes/{change_id}/evaluate-policy` (viewer and above; `api/changes.py`,
`services/policy_check.py`) evaluates the approval and risk packages for a change with
the same input the approval and deploy paths use. It returns `approval`, `risk`,
flattened copies of their fields, `required_approvers` (at least 2) and
`policy_engine_available`. When OPA answers, the change's stored `risk_score` is
updated to the policy's score.

## Writing Custom Policies

Only the rules listed in the [Overview](#overview) affect what Diffplane does. A new
package, or a new rule that nothing reads, has no effect.

### Example: Team-Specific Approval

```rego
package diffplane.approval

import future.keywords.in

# Team-specific approval requirements
is_authorized_approver(approver, change) {
    # Extract team from change metadata
    team := change.metadata.team

    # Check if approver is in team's approver list
    approver.username in data.teams[team].approvers
}
```

This changes `allow` and `deny`, which Diffplane reports but does not use to count
approvals (see [Change Approval Policy](#change-approval-policy)). Diffplane does not
send `change.metadata`; the rule only matches inputs that include it.

Load team data:

```bash
curl -X PUT -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data/teams \
  -d '{
    "platform": {
      "approvers": ["alice", "bob"]
    },
    "database": {
      "approvers": ["charlie", "dave"]
    }
  }'
```

### Example: Resource-Specific Rules

```rego
package diffplane.risk

import future.keywords.in

# Extra risk for specific resource types
resource_specific_risk = risk {
    some resource in input.change.resources_affected
    contains(resource, "aws_s3_bucket")
    has_public_access(resource)
    risk := 30
}

has_public_access(resource) {
    # Check if resource has public access in plan
    input.change.resource_details[resource].public_access == true
}
```

A new term only changes the score once it is added to the `risk_score` sum in
`policies/risk_assessment.rego`, and it must then be defined (for example with
`default resource_specific_risk = 0`) or the whole sum is undefined. Diffplane does
not send `resource_details`.

## Testing Policies

### Unit Tests with OPA

Tests live next to the policies (`policies/*_test.rego`, for example
`policies/change_approval_test.rego`). OPA's convention is a `_test.rego` suffix and
rules named `test_*`:

```rego
package diffplane.approval

test_low_risk_dev_still_requires_approval {
    requires_approval with input as {
        "change": {
            "environment": "development",
            "risk_level": "low",
            "plan_summary": {"destroy": [], "replace": []}
        }
    }
}

test_production_requires_approval {
    requires_approval with input as {
        "change": {"environment": "production"}
    }
}
```

Run tests:

```bash
opa test policies/
```

## Monitoring OPA

### Health Check

```bash
curl http://localhost:8181/health
```

### List Loaded Policies

```bash
curl -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/policies
```

### Query Policy Data

```bash
curl -H "Authorization: Bearer $OPA_TOKEN" http://localhost:8181/v1/data
```

## Production Deployment

### Docker Compose

```yaml
services:
  opa:
    # The -debug image includes wget, which the healthcheck needs.
    image: openpolicyagent/opa:0.68.0-debug
    command: ["run", "--server", "--addr=0.0.0.0:8181",
              "--authentication=token", "--authorization=basic",
              "--watch", "/policies"]
    environment:
      OPA_TOKEN: ${OPA_TOKEN}          # same value in the app's environment
    # No published port: only the app talks to OPA.
    volumes:
      - ./policies:/policies:ro
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8181/health"]
      interval: 10s
      timeout: 5s
      retries: 3
```

### Kubernetes

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: opa
spec:
  replicas: 2
  selector:
    matchLabels: { app: opa }
  template:
    metadata:
      labels: { app: opa }
    spec:
      containers:
      - name: opa
        image: openpolicyagent/opa:0.68.0
        args:
          - "run"
          - "--server"
          - "--addr=:8181"
          - "--authentication=token"
          - "--authorization=basic"
          - "/policies"
        env:
        - name: OPA_TOKEN
          valueFrom: { secretKeyRef: { name: opa-token, key: OPA_TOKEN } }
        ports:
        - containerPort: 8181
        volumeMounts:
        - name: policies
          mountPath: /policies
          readOnly: true
      volumes:
      - name: policies
        configMap:
          name: opa-policies      # built from policies/ by your pipeline, reviewed in git
```

Restrict who can reach port 8181 with a NetworkPolicy as well; the token is the
second line of defence, not the only one.
