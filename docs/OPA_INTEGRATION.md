# OPA Policy Engine Integration

This guide shows how to integrate Open Policy Agent (OPA) with Diffplane for policy-based change governance.

## Overview

OPA replaces hardcoded heuristics with auditable, testable policy-as-code. Policies control:
- Change approval requirements
- Risk assessment calculations
- Deployment time windows
- Resource-specific rules

## Quick Start

### 1. Start OPA Server

OPA's REST API has no authentication by default: anyone who can reach it can
replace the policies (`PUT /v1/policies`) or their data (`PUT /v1/data`), and so
decide who may deploy. Always run it with token authentication and the bundled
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

**Features:**
- No auto-approval: every change needs two approvers other than its author, which Diffplane enforces whatever the policy says; rules may only add requirements
- Require approval for production
- Role-based approver authorization
- Multi-approver for high-risk changes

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

**Scoring factors:**
- Environment (production=30, staging=15, dev=5)
- Destructive changes (20 points per resource)
- Replacements (15 points per resource)
- Drift detection (25 points; set by the `tfdriftcheck` plugin)
- Cost (set by the `c3x` plugin, see `policies/cost.rego`)
- Database resources (20 points)
- Network/security resources (15 points)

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
          "destroy": ["aws_db_instance.main"],
          "replace": []
        },
        "resources_affected": ["aws_db_instance.main"],
        "drift_detected": false
      }
    }
  }'

# Result:
# {
#   "result": {
#     "risk_level": "high",
#     "risk_score": 70,
#     "risk_factors": [
#       "Environment: production (+30)",
#       "Destroys 1 resources (+20)",
#       "Affects database resources (+20)"
#     ],
#     "recommendations": [
#       "Requires senior engineer review",
#       "Take backups before applying destructive changes",
#       "Schedule maintenance window and notify stakeholders"
#     ]
#   }
# }
```

### Inputs from plugins

Plugins add facts to `input.change` before every decision:

| Input | Plugin | Used by |
|---|---|---|
| `input.change.cost` (`available`, `diff_monthly`, `currency`, `policy` with the cost rule in force) | `c3x` | `policies/cost.rego`: a third approver above the rule's threshold, and cost risk. See [Tofu Cost Estimation](TOFU_COST_ESTIMATION.md) |
| `input.change.drift_detected`, `input.change.drift` (`unresolved`, `targets`, `is_drift_change`) | `tfdriftcheck` | `policies/risk_assessment.rego`: +25 risk and a recommendation naming the drift change. See [Drift check](DRIFT_CHECK.md) |

A plugin that is not loaded adds nothing: `cost` is then absent (treated as cost
unavailable) and `drift_detected` is false.

### Deployment Window Policy

Location: `policies/deployment_window.rego`

**Rules:**
- Development: 24/7 allowed
- Staging: 24/7 allowed
- Production: Mon-Fri 9 AM - 5 PM UTC only
- Emergency deployments: override with `is_emergency: true`
- Holiday freeze periods (production): 24 December to 7 January, and whole days listed
  as `data.freeze_periods` (`["2026-12-31", ...]`)
- Code freezes: named, time-bound, as `data.diffplane_freezes` (below)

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
queued before the freeze started does not start during it. Emergency deployments
(`is_emergency`) are not covered.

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

```python
from opa_client import get_opa_client

opa = get_opa_client()

# Check approval requirement
result = await opa.check_approval(change_data)
if result["requires_approval"]:
    print(f"Requires {result['required_approvers']} approver(s)")

# Assess risk
risk = await opa.assess_risk(change_data)
print(f"Risk: {risk['risk_level']} (score: {risk['risk_score']})")
print("Factors:", risk['risk_factors'])

# Check deployment window
window = await opa.check_deployment_window({
    "environment": "production",
    "timestamp": datetime.utcnow().isoformat() + "Z",
    "is_emergency": False
})
if not window["allow"]:
    print("Deployment blocked:", window["deny"])
```

### API Endpoints

Add to `main.py`:

```python
from opa_client import get_opa_client

opa_client = get_opa_client()

@app.post("/api/changes/{change_id}/evaluate-policy")
async def evaluate_change_policy(
    change_id: str,
    db: Session = Depends(get_db),
    user: Dict = Depends(require_role("viewer"))
):
    """Evaluate all policies for a change"""
    change = db.query(Change).filter(Change.change_id == change_id).first()
    if not change:
        raise HTTPException(status_code=404, detail="Change not found")
    
    # Convert to dict for OPA
    change_data = {
        "change_id": change.change_id,
        "environment": change.environment,
        "risk_level": change.risk_level,
        "plan_summary": change.plan_summary,
        "resources_affected": change.resources_affected or []
    }
    
    # Evaluate policies
    approval = await opa_client.check_approval(change_data)
    risk = await opa_client.assess_risk(change_data)
    
    return {
        "approval": approval,
        "risk": risk
    }
```

## Writing Custom Policies

### Example: Team-Specific Approval

```rego
package diffplane.approval

# Team-specific approval requirements
is_authorized_approver(approver, change) {
    # Extract team from change metadata
    team := change.metadata.team
    
    # Check if approver is in team's approver list
    approver.username in data.teams[team].approvers
}
```

Load team data:

```bash
curl -X PUT http://localhost:8181/v1/data/teams \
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

## Testing Policies

### Unit Tests with OPA

Create a test file alongside the policy — for example `policies/change_approval_test.rego`.
OPA's convention is a `_test.rego` suffix and rules named `test_*`, run with
`opa test policies/`:

```rego
package diffplane.approval

test_low_risk_dev_auto_approved {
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
curl http://localhost:8181/v1/policies
```

### Query Policy Data

```bash
curl http://localhost:8181/v1/data
```

## Production Deployment

### Docker Compose

```yaml
services:
  opa:
    image: openpolicyagent/opa:0.68.0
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
  template:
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

## Benefits

- **Auditable**: All policy decisions are logged
- **Testable**: Unit test policies like code
- **Flexible**: Update policies without code changes
- **Consistent**: Same rules across all changes
- **Traceable**: See exactly why decisions were made

## Next Steps

1. ✅ Review example policies in `policies/`
2. ✅ Test policies with your change data
3. ✅ Customize for your organization's needs
4. ✅ Add to CI/CD pipeline
5. ✅ Monitor policy decisions in audit logs
