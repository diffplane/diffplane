"""The software bill of materials of a commit, and the license policy applied to it.

Packages come from the tools that list them: the own scanner (Trivy, with license
scanning), Grype, and CycloneDX / SPDX SBOMs found in CI artifacts or uploaded. A
commit's SBOM is the union of the packages of its latest results, as CycloneDX 1.5
JSON. The document is deterministic -- same packages, same bytes -- so its SHA-256
identifies it: it is written into the release notes, which are signed with security
keys, and anyone can check a downloaded SBOM against that digest with sha256sum.

The license policy is evaluated when results are read, not when they are stored, so a
change to it applies to every commit at once:

  SECURITY_LICENSE_DENY    globs; a package under one of them is a high finding and
                           makes the level elevated (default AGPL-*,SSPL-*,BUSL-*)
  SECURITY_LICENSE_REVIEW  globs; a low finding, listed for review (default empty)

A license expression ("MIT OR Apache-2.0") is denied only if every alternative is;
an alternative is denied if any of its AND-ed parts is. License findings can be
mitigated like any other (a legal exception); they have no fix deadline.
"""

import fnmatch
import hashlib
import json
import os
import re
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .parsers import fingerprint

SBOM_NAMESPACE = uuid.UUID("6f1c2b4e-3d9a-4f7e-9b1a-5e8c0d2a7f13")


def _globs(name: str, default: str) -> List[str]:
    return [g.strip().lower() for g in os.getenv(name, default).split(",") if g.strip()]


def license_policy() -> Dict[str, List[str]]:
    return {"deny": _globs("SECURITY_LICENSE_DENY", "AGPL-*,SSPL-*,BUSL-*"),
            "review": _globs("SECURITY_LICENSE_REVIEW", "")}


def _matches(license_id: str, globs: Iterable[str]) -> bool:
    lid = re.sub(r"\s+WITH\s+.*$", "", license_id.strip(" ()"), flags=re.IGNORECASE).lower()
    return any(fnmatch.fnmatchcase(lid, g) for g in globs)


def classify(expression: str, policy: Dict[str, List[str]]) -> Optional[str]:
    """"deny", "review" or None for one license expression."""
    for verdict in ("deny", "review"):
        globs = policy.get(verdict) or []
        if not globs:
            continue
        alternatives = re.split(r"\s+OR\s+", expression, flags=re.IGNORECASE)
        if all(any(_matches(part, globs) for part in re.split(r"\s+AND\s+", alt, flags=re.IGNORECASE))
               for alt in alternatives):
            return verdict
    return None


def merge_packages(package_lists: Iterable[Iterable[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """One entry per package (purl, else ecosystem/name/version), licenses combined; sorted."""
    merged: Dict[Tuple, Dict[str, Any]] = {}
    for packages in package_lists:
        for p in packages or []:
            if not (p.get("name") and p.get("version")):
                continue
            key = (p.get("purl") or "",) if p.get("purl") else ("", p.get("ecosystem") or "", p["name"], p["version"])
            entry = merged.setdefault(key, {"ecosystem": p.get("ecosystem") or "", "name": p["name"],
                                            "version": p["version"], "purl": p.get("purl"), "licenses": []})
            entry["licenses"] = sorted(set(entry["licenses"]) | set(p.get("licenses") or []))
    return sorted(merged.values(), key=lambda p: (p["ecosystem"], p["name"], p["version"], p["purl"] or ""))


def license_findings(packages: List[Dict[str, Any]], policy: Optional[Dict[str, List[str]]] = None) -> List[Dict[str, Any]]:
    """Findings for packages whose license the policy denies or asks to review."""
    policy = policy or license_policy()
    out = []
    for p in packages:
        for lic in p.get("licenses") or []:
            verdict = classify(lic, policy)
            if verdict is None:
                continue
            out.append({
                "fingerprint": fingerprint("license", p["ecosystem"], p["name"], p["version"], lic),
                "tool": "License policy", "rule_id": f"license-{verdict}", "category": "license",
                "title": f"{lic} license {'denied' if verdict == 'deny' else 'to review'}: {p['name']}",
                "severity": "high" if verdict == "deny" else "low", "verdict": verdict, "license": lic,
                "location": p.get("purl") or f"{p['ecosystem']}:{p['name']}", "cves": [], "cwes": [],
                "package": p["name"], "installed_version": p["version"], "fixed_version": None,
                "help_url": f"https://spdx.org/licenses/{lic}.html" if re.fullmatch(r"[A-Za-z0-9.\-+]+", lic) else None,
            })
    return out


def cyclonedx(packages: List[Dict[str, Any]], *, repository: Optional[str], commit: str,
              generated_at: Optional[datetime], tools: Iterable[Tuple[str, Optional[str]]]) -> Dict[str, Any]:
    """CycloneDX 1.5 JSON for the packages. Deterministic: the serial number derives
    from the content, the timestamp is that of the newest result it was built from."""
    components = []
    for p in packages:
        c = {"type": "library", "name": p["name"], "version": p["version"]}
        if p.get("purl"):
            c["purl"] = p["purl"]
            c["bom-ref"] = p["purl"]
        else:
            c["bom-ref"] = f"{p['ecosystem']}:{p['name']}@{p['version']}"
        if p.get("licenses"):
            c["licenses"] = [{"expression": l} if re.search(r"\s(OR|AND|WITH)\s", l) else
                             ({"license": {"id": l}} if re.fullmatch(r"[A-Za-z0-9.\-+]+", l) else {"license": {"name": l}})
                             for l in p["licenses"]]
        components.append(c)
    body = {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {
            "timestamp": (generated_at or datetime(1970, 1, 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tools": {"components": [{"type": "application", "name": n, **({"version": v} if v else {})}
                                     for n, v in sorted(set(tools), key=lambda t: (t[0], t[1] or ""))]},
            "component": {"type": "application", "name": repository or "repository", "version": commit,
                          "bom-ref": f"{repository or 'repository'}@{commit}"},
        },
        "components": components,
    }
    body["serialNumber"] = f"urn:uuid:{uuid.uuid5(SBOM_NAMESPACE, canonical(body).decode())}"
    return body


def canonical(doc: Dict[str, Any]) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(doc: Dict[str, Any]) -> str:
    return hashlib.sha256(canonical(doc)).hexdigest()
