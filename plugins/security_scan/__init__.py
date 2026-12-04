"""
Security Scan Plugin

Security results from GitLab CI and an own scanner, compared with recent exploits
(CISA KEV, Exploit-DB, EPSS, OSV)
"""
from .plugin import SecurityScanPlugin, plugin_class

__all__ = ['SecurityScanPlugin', 'plugin_class']
