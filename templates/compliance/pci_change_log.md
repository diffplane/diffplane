# PCI DSS v4.0 Requirement 6.5.1 - Change Control Record

## 1. Change Description & Reason (6.5.1 a)
- **Change Reference ID**: [CHANGE_ID]
- **Date**: [DATE]
- **Environment**: [ENVIRONMENT]
- **Requester**: [REQUESTER]
- **System Component**: [SYSTEM]
- **Commit**: [COMMIT]
- **Merge Request**: [MERGE_REQUEST]

### Changes included
[COMMIT_RANGE]

[COMMITS]

## 2. Security Impact (6.5.1 b)
- **Risk Score**: [RISK_SCORE]
- **Risk Level**: [RISK_LEVEL]
- **Impact on System Components**: [IMPACT]
- **Vulnerability & Secrets Scan**: [SECURITY]

### Policy checks (OPA)
[POLICY_CHECKS]

## 3. Authorization (6.5.1 c)
- **Approved by Authorized Parties**: [PEER_REVIEW]

## 4. Testing (6.5.1 d)
- **Testing Verifies No Adverse Impact**: [TEST_STATUS]
- **Deployments**: [DEPLOYMENTS]

## 5. Back-out Procedures (6.5.1 f)
- **Return to a Secure State**: In case of failure, revert the git tag/commit and re-trigger the pipeline to restore the previous configuration.
- **Back-out Tested**: [ROLLBACK_TESTED]

## 6. Sign-off Registry
Signed with hardware security keys (FIDO2/WebAuthn, e.g. YubiKey), not by hand. Each signer's key signs
the SHA-256 of this document; the signatures, and the data to verify them, follow the document.
[SIGN_OFF_ROLES]
