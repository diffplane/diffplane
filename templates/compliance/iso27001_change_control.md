# ISO/IEC 27001:2022 Annex A 8.32 - Change Management Record

## 1. Change Request
- **Change Reference ID**: [CHANGE_ID]
- **Date**: [DATE]
- **Information System**: [SYSTEM]
- **Environment**: [ENVIRONMENT]
- **Requester**: [REQUESTER]
- **Commit**: [COMMIT]
- **Merge Request**: [MERGE_REQUEST]

### Changes
[COMMIT_RANGE]

[COMMITS]

## 2. Impact Assessment (8.32: potential impacts, including on information security)
- **Risk Score**: [RISK_SCORE]
- **Risk Level**: [RISK_LEVEL]
- **Impact**: [IMPACT]

## 3. Security Testing (8.29)
- **Security Scan**: [SECURITY]
- **Acceptance Tests**: [TEST_STATUS]

### Policy checks
[POLICY_CHECKS]

## 4. Authorization (8.32: formal authorization of the change)
- **Approvals**: [PEER_REVIEW]

## 5. Implementation & Fall-back
- **Deployments (separated environments, 8.31)**: [DEPLOYMENTS]
- **Fall-back Procedure**: Revert the git tag/commit and re-trigger the pipeline to restore the previous version.
- **Fall-back Tested**: [ROLLBACK_TESTED]

## 6. Sign-off
Signed with hardware security keys (FIDO2/WebAuthn, e.g. YubiKey), not by hand. Each signer's key signs
the SHA-256 of this document; the signatures, and the data to verify them, follow the document.
[SIGN_OFF_ROLES]
