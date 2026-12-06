# DORA (EU 2022/2554) Art. 9(4)(e) - ICT Change Management Record

Per Commission Delegated Regulation (EU) 2024/1774, Article 17.

## 1. ICT Change
- **Change Reference ID**: [CHANGE_ID]
- **Date**: [DATE]
- **ICT System**: [SYSTEM]
- **Environment**: [ENVIRONMENT]
- **Requester**: [REQUESTER]
- **Commit**: [COMMIT]
- **Merge Request**: [MERGE_REQUEST]

### Changes recorded
[COMMIT_RANGE]

[COMMITS]

## 2. Risk Assessment
- **Risk Score**: [RISK_SCORE]
- **Risk Level**: [RISK_LEVEL]
- **Impact on ICT Systems**: [IMPACT]
- **Security Scan**: [SECURITY]

### Policy checks
[POLICY_CHECKS]

## 3. Testing
- **Tests**: [TEST_STATUS]

## 4. Approval (independent of the developer)
- **Approvals**: [PEER_REVIEW]

## 5. Implementation & Fallback
- **Deployments**: [DEPLOYMENTS]
- **Fallback Procedure**: Revert the git tag/commit and re-trigger the pipeline to restore the previous version.
- **Fallback Tested**: [ROLLBACK_TESTED]

## 6. Sign-off
Signed with hardware security keys (FIDO2/WebAuthn, e.g. YubiKey), not by hand. Each signer's key signs
the SHA-256 of this document; the signatures, and the data to verify them, follow the document.
[SIGN_OFF_ROLES]
