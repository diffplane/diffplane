"""Official vulnerability sources, kept as a local copy (security_advisories).

  kev        CISA Known Exploited Vulnerabilities: exploited in the wild, dateAdded
  exploitdb  Exploit-DB (files_exploits.csv from its official GitLab repository):
             public exploit code, date_published, CVE codes
  epss       FIRST EPSS: probability of exploitation in the next 30 days, fetched
             only for CVEs found in our scans
  osv        OSV.dev: vulnerabilities of the exact package versions a scan saw,
             so a commit is re-checked daily without being scanned again

Each source refreshes on its own; one failing leaves the others (and its own
previous copy) in place.
"""

import csv
import io
import logging
import os
from datetime import datetime
from typing import Dict, Iterable, List, Optional

import httpx
from sqlalchemy import delete, insert

from .models import SecurityAdvisory, SecurityFeedStatus
from .parsers import CVE

logger = logging.getLogger(__name__)

KEV_URL = os.getenv("SECURITY_KEV_URL",
                    "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json")
EXPLOITDB_URL = os.getenv("SECURITY_EXPLOITDB_URL",
                          "https://gitlab.com/exploit-database/exploitdb/-/raw/main/files_exploits.csv")
EPSS_URL = os.getenv("SECURITY_EPSS_URL", "https://api.first.org/data/v1/epss")
OSV_URL = os.getenv("SECURITY_OSV_URL", "https://api.osv.dev")
TIMEOUT = 120.0
MAX_FEED_BYTES = 64 * 1024 * 1024


def _date(value: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.strptime((value or "")[:10], "%Y-%m-%d")
    except ValueError:
        return None


# --- parsing (pure, unit-tested) -------------------------------------------------------

def kev_rows(doc: Dict) -> List[Dict]:
    rows = []
    for v in doc.get("vulnerabilities") or []:
        cve = (v.get("cveID") or "").upper()
        if not CVE.fullmatch(cve):
            continue
        rows.append({
            "source": "kev", "cve_id": cve, "ref_id": "",
            "title": f"{v.get('vendorProject', '')} {v.get('product', '')}: {v.get('vulnerabilityName', '')}".strip()[:300],
            "published_at": _date(v.get("dateAdded")),
            "url": f"https://nvd.nist.gov/vuln/detail/{cve}",
            "data": {k: v.get(k) for k in ("dueDate", "requiredAction", "knownRansomwareCampaignUse", "shortDescription")},
        })
    return rows


def exploitdb_rows(text: str) -> List[Dict]:
    rows, seen = [], set()
    for r in csv.DictReader(io.StringIO(text)):
        codes = r.get("codes") or ""
        for cve in sorted({c.upper() for c in CVE.findall(codes)}):
            key = (cve, r.get("id") or "")
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "source": "exploitdb", "cve_id": cve, "ref_id": r.get("id") or "",
                "title": (r.get("description") or "")[:300],
                "published_at": _date(r.get("date_published")),
                "url": f"https://www.exploit-db.com/exploits/{r.get('id')}",
                "data": {"type": r.get("type"), "platform": r.get("platform"), "verified": r.get("verified") == "1"},
            })
    return rows


def epss_rows(doc: Dict) -> List[Dict]:
    return [{
        "source": "epss", "cve_id": d["cve"].upper(), "ref_id": "", "title": None,
        "published_at": _date(d.get("date")), "url": f"https://api.first.org/data/v1/epss?cve={d['cve']}",
        "score": float(d.get("epss") or 0), "data": {"percentile": float(d.get("percentile") or 0)},
    } for d in doc.get("data") or [] if d.get("cve")]


# --- refresh -------------------------------------------------------------------------------

def _replace(db, source: str, rows: List[Dict], only_cves: Optional[Iterable[str]] = None) -> int:
    """Swap the stored copy of a source for `rows` in one transaction."""
    stmt = delete(SecurityAdvisory).where(SecurityAdvisory.source == source)
    if only_cves is not None:
        stmt = stmt.where(SecurityAdvisory.cve_id.in_(list(only_cves)))
    db.execute(stmt)
    now = datetime.utcnow()
    for i in range(0, len(rows), 2000):
        db.execute(insert(SecurityAdvisory), [{"score": None, **r, "fetched_at": now} for r in rows[i:i + 2000]])
    return len(rows)


def _status(db, source: str, entries: Optional[int], error: Optional[str]) -> None:
    status = db.get(SecurityFeedStatus, source) or SecurityFeedStatus(source=source)
    if error is None:
        status.refreshed_at = datetime.utcnow()
        status.entries = entries
    status.error = error
    db.merge(status)


async def _get(client: httpx.AsyncClient, url: str, **kw) -> httpx.Response:
    response = await client.get(url, timeout=TIMEOUT, follow_redirects=True, **kw)
    response.raise_for_status()
    if len(response.content) > MAX_FEED_BYTES:
        raise ValueError(f"{url} returned more than {MAX_FEED_BYTES // (1024 * 1024)} MB")
    return response


async def refresh_feeds(db, cves_in_use: Iterable[str] = ()) -> Dict[str, Dict]:
    """Refresh KEV and Exploit-DB, and EPSS for the CVEs our scans found."""
    results = {}
    async with httpx.AsyncClient() as client:
        for source, load in (
            ("kev", lambda: _get(client, KEV_URL)),
            ("exploitdb", lambda: _get(client, EXPLOITDB_URL)),
        ):
            try:
                response = await load()
                rows = kev_rows(response.json()) if source == "kev" else exploitdb_rows(response.text)
                if not rows:
                    raise ValueError("no entries; keeping the previous copy")
                count = _replace(db, source, rows)
                _status(db, source, count, None)
                db.commit()
                results[source] = {"entries": count}
            except Exception as e:
                db.rollback()
                logger.warning("Security feed %s failed: %s", source, e)
                _status(db, source, None, f"{type(e).__name__}: {e}"[:500])
                db.commit()
                results[source] = {"error": str(e)[:300]}

        cves = sorted(set(cves_in_use))
        if cves:
            try:
                rows = []
                for i in range(0, len(cves), 50):
                    response = await _get(client, EPSS_URL, params={"cve": ",".join(cves[i:i + 50])})
                    rows += epss_rows(response.json())
                count = _replace(db, "epss", rows, only_cves=cves)
                _status(db, "epss", count, None)
                db.commit()
                results["epss"] = {"entries": count}
            except Exception as e:
                db.rollback()
                _status(db, "epss", None, f"{type(e).__name__}: {e}"[:500])
                db.commit()
                results["epss"] = {"error": str(e)[:300]}
    return results


# OSV ecosystems by Trivy result type (unknown types are not queried).
OSV_ECOSYSTEMS = {
    "pip": "PyPI", "pipenv": "PyPI", "poetry": "PyPI", "python-pkg": "PyPI", "uv": "PyPI",
    "npm": "npm", "yarn": "npm", "pnpm": "npm", "node-pkg": "npm",
    "gomod": "Go", "gobinary": "Go", "cargo": "crates.io", "rust-binary": "crates.io",
    "composer": "Packagist", "bundler": "RubyGems", "gemspec": "RubyGems",
    "jar": "Maven", "pom": "Maven", "gradle": "Maven", "nuget": "NuGet", "dotnet-core": "NuGet",
    "pub": "Pub", "hex": "Hex", "conan": "ConanCenter", "swift": "SwiftURL",
}


async def osv_vulnerabilities(packages: List[Dict[str, str]], max_details: int = 200) -> List[Dict]:
    """Vulnerabilities OSV knows for these exact package versions (with CVE aliases)."""
    queries, keys = [], []
    for p in packages:
        eco = OSV_ECOSYSTEMS.get((p.get("ecosystem") or "").lower())
        if eco and p.get("name") and p.get("version"):
            queries.append({"package": {"name": p["name"], "ecosystem": eco}, "version": p["version"]})
            keys.append(p)
    if not queries:
        return []
    found, details = [], {}
    async with httpx.AsyncClient() as client:
        for i in range(0, len(queries), 1000):
            response = await client.post(f"{OSV_URL}/v1/querybatch", json={"queries": queries[i:i + 1000]}, timeout=TIMEOUT)
            response.raise_for_status()
            for pkg, result in zip(keys[i:i + 1000], response.json().get("results") or []):
                for v in result.get("vulns") or []:
                    found.append((pkg, v["id"]))
        for _, vid in found:
            if vid in details or len(details) >= max_details:
                continue
            r = await client.get(f"{OSV_URL}/v1/vulns/{vid}", timeout=TIMEOUT)
            if r.status_code == 200:
                details[vid] = r.json()
    out = []
    for pkg, vid in found:
        d = details.get(vid) or {}
        sev = (d.get("database_specific") or {}).get("severity")
        out.append({
            "id": vid, "package": pkg["name"], "version": pkg["version"], "ecosystem": pkg.get("ecosystem"),
            "cves": sorted({a.upper() for a in d.get("aliases") or [] if CVE.fullmatch(a)}
                           | ({vid.upper()} if CVE.fullmatch(vid) else set())),
            "summary": d.get("summary") or vid, "severity": sev,
            "url": f"https://osv.dev/vulnerability/{vid}",
        })
    return out
