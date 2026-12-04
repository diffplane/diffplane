# ITIL 4 Change Enablement - Normal Change Record

## 1. Request for Change
- **Change Reference ID**: [CHANGE_ID]
- **Date**: [DATE]
- **Service / Configuration Item**: [SYSTEM]
- **Environment**: [ENVIRONMENT]
- **Change Initiator**: [REQUESTER]
- **Commit**: [COMMIT]
- **Merge Request**: [MERGE_REQUEST]

### Scope
[COMMIT_RANGE]

[COMMITS]

## 2. Change Assessment
- **Risk Score**: [RISK_SCORE]
- **Risk Level**: [RISK_LEVEL]
- **Impact**: [IMPACT]
- **Security Scan**: [SECURITY]

### Policy checks
[POLICY_CHECKS]

## 3. Build & Test
- **Tests**: [TEST_STATUS]

## 4. Change Authority
- **Approvals**: [PEER_REVIEW]

## 5. Deployment & Remediation
- **Deployments**: [DEPLOYMENTS]
- **Remediation (Back-out) Plan**: Revert the git tag/commit and re-trigger the pipeline.
- **Back-out Tested**: [ROLLBACK_TESTED]

## 6. Post-Implementation Sign-off
Signed with hardware security keys (FIDO2/WebAuthn, e.g. YubiKey), not by hand. Each signer's key signs
the SHA-256 of this document; the signatures, and the data to verify them, follow the document.
[SIGN_OFF_ROLES]
