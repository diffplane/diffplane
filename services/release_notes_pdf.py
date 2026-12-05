"""PDF of a release notes document with its security-key signatures."""

import io
import re
from typing import Any, Dict, List
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# The built-in PDF fonts cover Latin-1 only.
_REPLACE = {"→": "->", "←": "<-", "—": "-", "–": "-", "✅": "", "❌": "", "⚠️": "", "⚠": "", "…": "...",
            "“": '"', "”": '"', "‘": "'", "’": "'", "•": "-", "·": "-"}


def latin1(text: str) -> str:
    for k, v in _REPLACE.items():
        text = text.replace(k, v)
    return text.encode("latin-1", "replace").decode("latin-1").replace("?️", "")


def _inline(text: str) -> str:
    """Markdown **bold** and `code` to ReportLab markup, everything else escaped."""
    out = escape(latin1(text))
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    return re.sub(r"`(.+?)`", r"<font face='Courier'>\1</font>", out)


def _styles():
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=base["Title"], fontSize=16, leading=20, alignment=TA_LEFT,
                                spaceAfter=4),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=12, leading=15, spaceBefore=10,
                             spaceAfter=4, textColor=colors.HexColor("#1e3a5f")),
        "h3": ParagraphStyle("h3", parent=base["Heading3"], fontSize=10.5, leading=13, spaceBefore=6,
                             spaceAfter=3, textColor=colors.HexColor("#1e3a5f")),
        "body": ParagraphStyle("b", parent=base["BodyText"], fontSize=9.5, leading=13),
        "bullet": ParagraphStyle("li", parent=base["BodyText"], fontSize=9.5, leading=13, leftIndent=10,
                                 bulletIndent=0),
        "small": ParagraphStyle("s", parent=base["BodyText"], fontSize=8, leading=10,
                                textColor=colors.HexColor("#475569")),
        "mono": ParagraphStyle("m", parent=base["Code"], fontSize=6.5, leading=8, wordWrap="CJK"),
        "cell": ParagraphStyle("c", parent=base["BodyText"], fontSize=8.5, leading=11),
    }


def _content(text: str, st) -> List[Any]:
    flow: List[Any] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("# "):
            flow.append(Paragraph(_inline(line[2:]), st["title"]))
        elif line.startswith("## "):
            flow.append(Paragraph(_inline(line[3:]), st["h2"]))
        elif line.startswith("### "):
            flow.append(Paragraph(_inline(line[4:]), st["h3"]))
        elif line.lstrip().startswith("- "):
            flow.append(Paragraph(_inline(line.lstrip()[2:]), st["bullet"], bulletText="-"))
        else:
            flow.append(Paragraph(_inline(line), st["body"]))
    return flow


def render(doc: Dict[str, Any], sigs: List[Dict[str, Any]], roles: List[Dict[str, Any]],
           evidence_sigs: List[Dict[str, Any]]) -> bytes:
    st = _styles()
    buf = io.BytesIO()
    sha = doc["sha256"]

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(18 * mm, 10 * mm, f"Diffplane release notes {doc['id']} - SHA-256 {sha}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {d.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=latin1(f"Release notes {doc['change_id']}"),
                            author="Diffplane", subject=f"SHA-256 {sha}")
    flow: List[Any] = _content(doc["content"], st)

    signed = {s["role"]: s for s in sigs}
    flow += [Spacer(1, 8), Paragraph("Signatures", st["h2"]),
             Paragraph(_inline(f"Document SHA-256: `{sha}` - generated {doc['created_at'][:19].replace('T', ' ')} UTC "
                               f"by {doc['created_by']}. {len(signed)} of {len(roles)} signed."), st["small"]),
             Spacer(1, 4)]
    rows = [[Paragraph(f"<b>{h}</b>", st["cell"]) for h in ("Role", "Signer", "Signed (UTC)", "Security key", "Check")]]
    for r in roles:
        s = signed.get(r["role"])
        if not s:
            rows.append([Paragraph(_inline(r["label"]), st["cell"]), Paragraph("<i>not signed</i>", st["cell"]),
                         "", "", ""])
            continue
        key = " - ".join(x for x in (s.get("key_name"), s.get("maker")) if x)
        key += "; PIN/biometric verified" if s.get("user_verified") else "; touch only (no PIN)"
        ok = (s.get("verification") or {}).get("valid")
        rows.append([Paragraph(_inline(r["label"]), st["cell"]), Paragraph(_inline(s["username"]), st["cell"]),
                     Paragraph(_inline(s["signed_at"][:19].replace("T", " ")), st["cell"]),
                     Paragraph(_inline(key), st["cell"]),
                     Paragraph("<b>valid</b>" if ok else "<font color='#dc2626'><b>INVALID</b></font>", st["cell"])])
    table = Table(rows, colWidths=[30 * mm, 28 * mm, 30 * mm, 70 * mm, 16 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    flow.append(table)

    if evidence_sigs:
        flow += [Spacer(1, 10), Paragraph("Verification data", st["h2"]),
                 Paragraph(_inline(
                     "Each signature can be checked without Diffplane: challenge = SHA-256(\"diffplane/release-notes/v1\" "
                     "\\n sha256 \\n role \\n nonce); clientDataJSON holds it; the signature, checked with the "
                     "COSE public key, is over authenticatorData || SHA-256(clientDataJSON). "
                     "The same data is in the evidence JSON."), st["small"])]
        for e in evidence_sigs:
            lines = [f"role={e['role']} signer={e['username']} nonce={e['nonce']} aaguid={e.get('aaguid') or '-'}",
                     f"credential_id={e['credential_id']}", f"public_key_cose={e['public_key_cose']}",
                     f"authenticator_data={e['authenticator_data']}", f"client_data_json={e['client_data_json']}",
                     f"signature={e['signature']}"]
            flow.append(KeepTogether([Spacer(1, 4)] + [Paragraph(escape(latin1(x)), st["mono"]) for x in lines]))

    pdf.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
