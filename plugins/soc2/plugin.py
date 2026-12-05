"""SOC2 framework pack.

Registers the SOC2 Trust Services Criteria controls with Diffplane's compliance core
(`core.compliance`). Controls, evidence review and the signed attestation ledger are
core features served at /api/compliance; this plugin only decides whether SOC2 is
one of the frameworks this instance tracks. Disable it with PLUGINS_DISABLED=soc2.

This was the `attestation_ledged_soc2` plugin, which carried the whole compliance
implementation. Its tables, renamed from soc2_* to compliance_*, and its routes now
live in core.
"""
import logging

from plugins.base import BasePlugin
from core.compliance import register_framework

logger = logging.getLogger(__name__)

FRAMEWORK = "SOC2"

CONTROLS = [
    {
        "control_code": "CC1.1",
        "title": "Ethics and Integrity",
        "description": "The entity demonstrates a commitment to integrity and ethical values.",
        "category": "Control Environment",
    },
    {
        "control_code": "CC6.1",
        "title": "Access Authorization",
        "description": "The entity authorizes and manages access permissions for users to systems, databases, and software.",
        "category": "Logical Access Controls",
    },
    {
        "control_code": "CC6.3",
        "title": "Perimeter Security & Firewall Configurations",
        "description": "Boundary defense systems (firewalls, security groups) are configured and audited to restrict unauthorized traffic.",
        "category": "Logical Access Controls",
    },
    {
        "control_code": "CC7.1",
        "title": "Vulnerability Assessments",
        "description": "Vulnerability scans and code analysis are performed regularly to detect and remediate potential security flaws.",
        "category": "System Operations",
    },
    {
        "control_code": "CC8.1",
        "title": "Change Control Authorization",
        "description": "All infrastructure and application code modifications are authorized, tested, and audited prior to production release.",
        "category": "Change Management Control",
    },
]


class SOC2FrameworkPlugin(BasePlugin):
    """SOC2 Trust Services Criteria framework pack"""

    name = "soc2"
    version = "2.0.0"
    description = "SOC2 Trust Services Criteria controls for the compliance core"

    def setup(self):
        register_framework(FRAMEWORK, "SOC2 Trust Services Criteria", CONTROLS, self.db_session)

    def get_config(self):
        return {"framework": FRAMEWORK, "controls": [c["control_code"] for c in CONTROLS]}


plugin_class = SOC2FrameworkPlugin
