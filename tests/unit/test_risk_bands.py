"""Risk banding must agree across the three places that classify a score.

policies/risk_assessment.rego scores 0-100 and labels low <30, medium <60,
high <90, critical >=90. The API and the frontend previously used their own
thresholds (>=4 CRITICAL in one place, >=70 high in another), so the same change
was labelled differently depending on where you looked at it.
"""

import os
import re

import pytest

from core.security import risk_level_for_score

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.mark.parametrize("score,expected", [
    (0, "low"), (1, "low"), (29, "low"),
    (30, "medium"), (59, "medium"),
    (60, "high"), (89, "high"),
    (90, "critical"), (100, "critical"), (250, "critical"),
])
def test_bands_match_rego_boundaries(score, expected):
    assert risk_level_for_score(score) == expected


def test_none_and_garbage_are_handled():
    assert risk_level_for_score(None) == "low"
    assert risk_level_for_score("not-a-number") == "unknown"


def test_rego_thresholds_have_not_drifted():
    """Fail loudly if the policy changes its boundaries without the code."""
    rego = open(os.path.join(ROOT, "policies", "risk_assessment.rego"), encoding="utf-8").read()
    for boundary in ("30", "60", "90"):
        assert f"risk_score >= {boundary}" in rego or f"risk_score < {boundary}" in rego, (
            f"boundary {boundary} missing from risk_assessment.rego; "
            "RISK_BANDS in core/security.py and riskLevelForScore() in web/app.js must be updated together"
        )


def test_frontend_uses_the_same_boundaries():
    js = open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8").read()
    fn = re.search(r"function riskLevelForScore\(score\) \{.*?\n\}", js, re.S).group(0)
    assert "90" in fn and "60" in fn and "30" in fn
    # The old 0-5 scale must be gone.
    assert "risk_score >= 4" not in js


def test_cost_factor_is_scored_and_explained():
    """The cost term (policies/cost.rego via plugins/c3x) is part of the score
    with +10 above the threshold and +20 above 5x, and explained by services/risk.py."""
    from services.risk import TERMS

    rego = open(os.path.join(ROOT, "policies", "risk_assessment.rego"), encoding="utf-8").read()
    total = re.search(r"risk_score = score \{.*?\}", rego, re.S).group(0)
    assert "cost_risk" in total
    assert re.search(r"cost_risk = 20 \{\s*data\.diffplane\.cost\.far_above_threshold", rego)
    assert re.search(r"cost_risk = 10 \{\s*data\.diffplane\.cost\.above_threshold", rego)
    assert "cost_risk" in [term for term, _, _ in TERMS]
