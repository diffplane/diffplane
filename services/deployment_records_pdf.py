"""PDFs of deployment records, for auditors.

Two documents:

* one deployment: everything in its record, whether it verifies, and how to check
  it without Diffplane (the record's body, its hash and the Ed25519 signature);
* a period: a summary, the chain's verification, the signed audit checkpoints of
  the period, a list of every deployment, then each record in full.

Built from the records as stored (services.deployment_records); nothing in a PDF is
looked up again from live tables except the verification result, which says so.
"""

import io
import json
from datetime import datetime
from typing import Any, Dict, List, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.release_notes_pdf import _inline, _styles, latin1

GREEN, RED, AMBER = "#15803d", "#dc2626", "#b45309"
WIDTH = A4[0] - 36 * mm


def _styles_with_hash():
    from reportlab.lib.styles import ParagraphStyle
    st = _styles()
    st["mono"] = ParagraphStyle("hash", parent=st["mono"], fontSize=7.5, leading=9.5)
    for name in ("h2", "h3"):   # a heading never ends a page apart from what it heads
        st[name] = ParagraphStyle(name + "k", parent=st[name], keepWithNext=1)
    return st


def _p(text: Any, style, markup: bool = False) -> Paragraph:
    value = "" if text is None else str(text)
    return Paragraph(value if markup else escape(latin1(value)), style)


def _when(value: Optional[str]) -> str:
    return value[:19].replace("T", " ") + " UTC" if value else "-"


def _table(rows: List[List[Any]], widths: List[float], header: bool = True) -> Table:
    table = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
    style = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
             ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")))
    table.setStyle(TableStyle(style))
    return table


def _fields(pairs: List[tuple], st) -> Table:
    rows = [[_p(k, st["cell"]), v if isinstance(v, Paragraph) else _p(v if v not in (None, "") else "-", st["cell"])]
            for k, v in pairs if v is not None]
    return _table(rows, [42 * mm, WIDTH - 42 * mm], header=False)


def _header_row(labels: List[str], st) -> List[Paragraph]:
    return [Paragraph(f"<b>{escape(h)}</b>", st["cell"]) for h in labels]


def _mark(ok: bool, yes: str = "valid", no: str = "INVALID") -> str:
    return f"<font color='{GREEN}'><b>{yes}</b></font>" if ok else f"<font color='{RED}'><b>{no}</b></font>"


def _verdict(verification: Optional[Dict[str, Any]], st) -> List[Any]:
    if verification is None:
        return []
    flow: List[Any] = []
    if verification["valid"]:
        flow.append(_p(f"{_mark(True, 'VERIFIED')} - the record is intact, in its place in the chain"
                       + (", and signed by a trusted key." if verification.get("signature_valid")
                          else " (not signed: signing was not configured)."), st["body"], markup=True))
    else:
        flow.append(_p(f"{_mark(False, no='DOES NOT VERIFY')}", st["body"], markup=True))
        for problem in verification["problems"]:
            flow.append(Paragraph(_inline(problem), st["bullet"], bulletText="-"))
    for diff in verification.get("live_differences") or []:
        flow.append(Paragraph(f"<font color='{AMBER}'>Changed since sealing:</font> " + _inline(diff),
                              st["bullet"], bulletText="-"))
    return flow


def _execution(ex: Dict[str, Any], st) -> List[Any]:
    tool = ex.get("tool")
    flow: List[Any] = []
    if tool == "opentofu":
        flow.append(_fields([
            ("Tool", "OpenTofu / Terraform"), ("Command", ex.get("command")),
            ("Directory", ex.get("working_dir")), ("Workspace", ex.get("workspace")),
            ("Executor", ex.get("executor_id")),
            ("Variables set", ", ".join(ex.get("variable_names") or []) or "none"),
            ("Settings SHA-256", ex.get("settings_sha256")),
        ], st))
        state = ex.get("state")
        if state:
            flow += [Spacer(1, 4), Paragraph("State (Diffplane state backend)", st["h3"])]
            if state.get("unavailable"):
                flow.append(_p(f"{state.get('workspace') or state.get('transaction')}: {state['unavailable']}",
                               st["body"]))
            else:
                tx = state.get("transaction") or {}
                flow.append(_fields([
                    ("Workspace", state.get("workspace")),
                    ("Transaction", f"{tx.get('id')} ({tx.get('status')}, "
                                    f"{'approved' if tx.get('approved') else 'not approved'})"),
                    ("Scope", ", ".join(tx.get("scope") or []) or "-"),
                ], st))
                rows = [_header_row(["", "Serial", "Content SHA-256", "State ledger hash", "Written"], st)]
                versions = [("Before", state.get("before"))] + [("Written", v) for v in state.get("written") or []]
                for label, v in versions:
                    if v:
                        rows.append([_p(label, st["cell"]), _p(v.get("serial"), st["cell"]),
                                     _p(v.get("sha256"), st["mono"]), _p(v.get("record_hash"), st["mono"]),
                                     _p(_when(v.get("created_at")), st["cell"])])
                if len(rows) > 1:
                    flow += [Spacer(1, 4), _table(rows, [16 * mm, 14 * mm, 52 * mm, 52 * mm, WIDTH - 134 * mm])]
                if not state.get("written"):
                    flow.append(_p("The deployment wrote no new state version.", st["small"]))
    elif tool == "ansible":
        flow.append(_fields([
            ("Tool", "Ansible" + (" (Taskfile)" if ex.get("mode") == "task" else "")
             + (" - manual playbook" if ex.get("mode") == "manual" else "")),
            ("Playbook", ex.get("playbook")), ("Task", ex.get("task")), ("Inventory", ex.get("inventory")),
            ("Directory", ex.get("dir")), ("Receptor node", ex.get("target_node_id")),
            ("Receptor job", ex.get("receptor_job_id")),
            ("Variables set", ", ".join(ex.get("variable_names") or ex.get("extra_var_names") or []) or "none"),
        ], st))
        recap = ex.get("play_recap") or []
        if recap:
            flow += [Spacer(1, 4), Paragraph("Hosts (play recap)", st["h3"])]
            cols = ["ok", "changed", "unreachable", "failed", "skipped"]
            rows = [_header_row(["Host"] + cols, st)]
            for h in recap:
                rows.append([_p(h["host"], st["cell"])] + [_p(h.get(c, 0), st["cell"]) for c in cols])
            flow.append(_table(rows, [WIDTH - 5 * 22 * mm] + [22 * mm] * 5))
    elif tool == "argocd":
        flow.append(_fields([("Tool", "Argo CD"), ("Application", ex.get("application")),
                             ("Revision", ex.get("revision")), ("Prune", "yes" if ex.get("prune") else "no")], st))
    else:
        flow.append(_fields([("Executor", ex.get("executor")), ("Settings SHA-256", ex.get("settings_sha256"))], st))
    runner = ex.get("runner")
    if runner:
        flow += [Spacer(1, 4), Paragraph("Runner (governed)", st["h3"])]
        if runner.get("unavailable"):
            flow.append(_p(f"{runner.get('runner_id')}: {runner['unavailable']}", st["body"]))
        else:
            session = runner.get("aws_session") or {}
            pairs = [
                ("Runner", f"{runner.get('runner_id')} version #{runner.get('version')} ({runner.get('kind')})"),
                ("Proposed / approved by", f"{runner.get('proposed_by')} / {runner.get('approved_by')}"
                                           f"{' (signed)' if runner.get('decision_signed') else ' (NOT signed)'}"),
                ("Definition SHA-256", runner.get("definition_sha256")),
            ]
            if runner.get("kind") == "receptor":
                pairs += [("Receptor node", runner.get("node_id")), ("Datacenter", runner.get("datacenter"))]
            else:
                pairs += [
                    ("AWS account / region", f"{runner.get('account_id')} / {runner.get('region')}"),
                    ("Launcher role", runner.get("role_arn") or "Diffplane's own role"),
                    ("AWS session (CloudTrail)", session.get("assumed_role_arn") or session.get("session_name")),
                    ("Source identity", session.get("source_identity")),
                    ("Cluster", runner.get("cluster")), ("Image", runner.get("image")),
                    ("Task definition", runner.get("task_definition_arn")),
                    ("Task / Job", runner.get("external_id")),
                    ("Source archive SHA-256", runner.get("source_sha256")),
                    ("Exit code (platform / job)", f"{runner.get('exit_code')} / {runner.get('reported_exit_code')}"),
                    ("Stop reason", runner.get("stop_reason")),
                ]
            flow.append(_fields([(k, v) for k, v in pairs if v not in (None, "")], st))
    return flow


def record_flow(view: Dict[str, Any], st, signing_key: Optional[str]) -> List[Any]:
    """One record, as a sequence of flowables."""
    r = view["record"]
    d, change, source, auth = r["deployment"], r["change"], r["source"], r["authorisation"]
    flow: List[Any] = [
        Paragraph(escape(latin1(f"Deployment {d['id']}")), st["title"]),
        _p(f"{d['status'].upper()} - {d.get('environment')}"
           f"{' / ' + d['datacenter'] if d.get('datacenter') else ''} - finished {_when(d.get('completed_at'))}",
           st["small"]),
        Spacer(1, 4),
    ]
    flow += _verdict(view.get("verification"), st)

    flow += [Paragraph("Deployment", st["h2"]), _fields([
        ("Status", d["status"] + (f" - {d['error']}" if d.get("error") else "")),
        ("Environment", d.get("environment")), ("Datacenter", d.get("datacenter")),
        ("Executor", d.get("executor")), ("Requested by", d.get("triggered_by")),
        ("Queued", _when(d.get("triggered_at"))), ("Started", _when(d.get("started_at"))),
        ("Finished", _when(d.get("completed_at"))), ("Attempts", d.get("attempts")),
    ], st)]

    flow += [Paragraph("Change and source", st["h2"]), _fields([
        ("Change", f"{change['id']}" + (f" - {change['title']}" if change.get("title") else "")
         + ("" if change.get("exists") else " (no longer exists)")),
        ("Repository", source.get("project_path") or source.get("repository")),
        ("Ref", source.get("ref")), ("Commit", source.get("commit_sha")),
        ("Directory", source.get("directory")), ("Change author", change.get("author")),
        ("Merge requests", ", ".join(str(m) for m in source.get("merge_requests") or []) or None),
        ("Risk score", change.get("risk_score")),
    ], st)]

    order = auth.get("order") or {}
    flow += [Paragraph("Authorisation", st["h2"])]
    if auth.get("rollback"):
        flow.append(_p("A rollback: it undoes an earlier deployment and is not approved again.", st["body"]))
    flow.append(_fields([
        ("Deployment order", _p(f"SHA-256 {order.get('sha256')} - signature "
                                + (_mark(order.get("signature_valid")) if order.get("signed") else "<b>none</b>"),
                                st["cell"], markup=True)),
        ("Approvers required", auth.get("required_approvers")),
        ("Counted toward four-eyes", ", ".join(auth.get("counted_approvers") or []) or "none"),
        ("Excluded (authors)", ", ".join(auth.get("excluded_as_authors") or []) or "none"),
        ("Approved content", auth.get("subject_hash")),
    ], st))
    decisions = auth.get("approvals") or []
    if decisions:
        rows = [_header_row(["Approver", "Role", "Decision", "Decided", "Counted", "Signature"], st)]
        for a in decisions:
            rows.append([_p(a["approver"] + (f" ({a['source']})" if a.get("source") else ""), st["cell"]),
                         _p(a.get("role"), st["cell"]), _p(a.get("decision"), st["cell"]),
                         _p(_when(a.get("decided_at")), st["cell"]), _p("yes" if a.get("counted") else "no", st["cell"]),
                         _p(_mark(a.get("signature_valid")) if a.get("signature_sha256") else "unsigned",
                            st["cell"], markup=True)])
        flow += [Spacer(1, 4), _table(rows, [40 * mm, 18 * mm, 22 * mm, 34 * mm, 20 * mm, WIDTH - 134 * mm])]
    else:
        flow.append(_p("No approval decisions for this commit and environment.", st["body"]))

    origin = r.get("origin")
    if isinstance(origin, dict) and origin:
        flow += [Paragraph("Requested from", st["h2"]), _fields([
            ("Platform", origin.get("platform")), ("Project", origin.get("project_path")),
            ("Ref", f"{origin.get('ref')}{' (protected)' if origin.get('ref_protected') else ''}"),
            ("Pipeline", origin.get("pipeline_id")), ("Job", origin.get("job_url") or origin.get("job_id")),
            ("Started by", origin.get("user_login")),
        ], st)]

    flow += [Paragraph("What ran", st["h2"])] + _execution(r.get("execution") or {}, st)

    log = r.get("log") or {}
    flow += [Paragraph("Log", st["h2"]), _p(
        f"The full log ({log.get('bytes', 0)} bytes) is kept in Diffplane. Its SHA-256 when the record was "
        f"sealed: {log.get('sha256')}", st["body"])]

    flow += [Paragraph("Ledger", st["h2"]), _fields([
        ("Record", f"#{view['record_id']}, sealed {_when(view.get('sealed_at'))}"
         + (" (sealed late, after a restart)" if r.get("sealed_late") else "")),
        ("Body SHA-256", _p(view["body_sha256"], st["mono"])),
        ("Previous record hash", _p(view.get("prev_hash") or "none (first record)", st["mono"])),
        ("Record hash", _p(view["record_hash"], st["mono"])),
        ("Signature (Ed25519)", _p(view.get("signature") or "none", st["mono"])),
        ("Signing public key", _p(signing_key or "not identified", st["mono"])),
    ], st)]
    return flow


def _how_to_verify(st, plural: bool = False) -> List[Any]:
    steps = [
        "The record's body is the JSON in the appendix, exactly as stored and signed (canonical JSON: keys "
        "sorted, no spaces). Diffplane also serves it unchanged at `/api/deployments/{id}/record.json`.",
        "Its SHA-256 must equal **Body SHA-256**.",
        "The signed message is the canonical JSON of "
        "`{\"kind\":\"deployment_record\",\"payload\":{\"body_sha256\":<body SHA-256>,\"prev_hash\":<previous record hash>}}`; "
        "the Ed25519 **Signature** must verify over it with the **Signing public key**, which must be one Diffplane "
        "publishes. The signature binds the record to the record before it, so it cannot be moved or dropped.",
        "The record hash (HMAC-SHA256) chains the records; Diffplane checks it with its ledger key, and every "
        "sealed record is also in the audit log, whose chain head is checkpointed outside the database.",
    ]
    title = "How to verify these records without Diffplane" if plural else "How to verify this record without Diffplane"
    return [Paragraph(title, st["h3"])] + [
        Paragraph(_inline(s), st["bullet"], bulletText=f"{i}.") for i, s in enumerate(steps, 1)]


def _body_appendix(view: Dict[str, Any], st) -> List[Any]:
    flow: List[Any] = [Paragraph("Appendix: record body", st["h3"]),
                       _p("Pretty-printed for reading below; the signed bytes are the compact form served by the API.",
                          st["small"])]
    pretty = json.dumps(json.loads(view["body"]), indent=2, sort_keys=True, ensure_ascii=False)
    for line in pretty.splitlines():
        flow.append(Paragraph(escape(latin1(line)).replace(" ", "&nbsp;"), st["mono"]))
    return flow


def _doc(buf, title: str, footer_text: str) -> tuple:
    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(18 * mm, 10 * mm, latin1(footer_text))
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {d.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title=latin1(title), author="Diffplane")
    return pdf, footer


def render_record(view: Dict[str, Any], signing_key: Optional[str], exported_by: str) -> bytes:
    st = _styles_with_hash()
    buf = io.BytesIO()
    pdf, footer = _doc(buf, f"Deployment record {view['deployment_id']}",
                       f"Diffplane deployment record #{view['record_id']} - {view['deployment_id']} - "
                       f"record hash {view['record_hash'][:16]}")
    flow = record_flow(view, st, signing_key)
    flow += [Spacer(1, 8)] + _how_to_verify(st)
    flow += [Spacer(1, 4), _p(f"Exported {datetime.utcnow().isoformat()[:19].replace('T', ' ')} UTC by {exported_by}. "
                              "The verification result is as of the export.", st["small"])]
    flow += [PageBreak()] + _body_appendix(view, st)
    pdf.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def render_period(views: List[Dict[str, Any]], verification: Dict[str, Any], checkpoints: List[Dict[str, Any]],
                  start: Optional[datetime], end: Optional[datetime], filters: Dict[str, Any],
                  keys: Dict[int, Optional[str]], exported_by: str) -> bytes:
    st = _styles_with_hash()
    buf = io.BytesIO()
    span = f"{start.date() if start else 'the beginning'} to {end.date() if end else 'now'}"
    pdf, footer = _doc(buf, f"Deployment ledger {span}", f"Diffplane deployment ledger, {span}")
    flow: List[Any] = [Paragraph(escape(latin1(f"Deployment ledger: {span}")), st["title"])]
    scope = ", ".join(f"{k} {v}" for k, v in filters.items() if v)
    flow.append(_p(f"Every deployment record sealed in the period{' (' + scope + ')' if scope else ''}. "
                   f"Exported {datetime.utcnow().isoformat()[:19].replace('T', ' ')} UTC by {exported_by}.",
                   st["small"]))

    by_status: Dict[str, int] = {}
    for v in views:
        by_status[v["status"]] = by_status.get(v["status"], 0) + 1
    flow += [Paragraph("Summary", st["h2"]), _fields([
        ("Deployments", str(len(views)) + (" - " + ", ".join(f"{n} {s}" for s, n in sorted(by_status.items()))
                                           if by_status else "")),
        ("Environments", ", ".join(sorted({v["environment"] for v in views})) or "-"),
    ], st)]

    flow += [Paragraph("Verification", st["h2"])]
    flow.append(_p(_mark(verification["valid"], "THE LEDGER VERIFIES", "THE LEDGER DOES NOT VERIFY")
                   + escape(f" - {verification['checked']} records in the whole chain checked, "
                            f"head {str(verification.get('head_hash'))[:16]}..."), st["body"], markup=True))
    problems = ([f"record #{r['record_id']} ({r['deployment_id']}): {p}" for r in verification["invalid_records"]
                 for p in r["problems"]]
                + verification["audit_problems"]
                + [f"{d}: finished, but has no record" for d in verification["missing_records"]])
    for p in problems:
        flow.append(Paragraph(_inline(p), st["bullet"], bulletText="-"))
    if verification.get("live_differences"):
        flow.append(_p(f"{verification['live_differences']} record(s) differ from the deployment as stored now "
                       "(details on each record's page).", st["body"]))

    flow += [Paragraph("Signed audit checkpoints in the period", st["h2"])]
    if checkpoints:
        rows = [_header_row(["#", "Created", "Audit records", "Chain head hash", "Signature"], st)]
        for c in checkpoints:
            rows.append([_p(c["checkpoint_id"], st["cell"]), _p(_when(c["created_at"]), st["cell"]),
                         _p(c["chained_count"], st["cell"]), _p(c["head_hash"], st["mono"]),
                         _p(_mark(c["signature_valid"]) if c.get("signature") else "unsigned", st["cell"], markup=True)])
        flow.append(_table(rows, [10 * mm, 34 * mm, 22 * mm, 80 * mm, WIDTH - 146 * mm]))
    else:
        flow.append(_p("None in the period.", st["body"]))

    flow += [Paragraph("Deployments", st["h2"])]
    if views:
        rows = [_header_row(["Finished", "Deployment", "Where", "Change / commit", "Approved by", "Result", "Record"], st)]
        valid = {r["record_id"]: r["valid"] for r in verification["records"]}
        for v in views:
            r = v["record"]
            rows.append([
                _p(_when(v.get("completed_at")), st["cell"]), _p(v["deployment_id"], st["cell"]),
                _p(f"{v['environment']}{' / ' + r['deployment']['datacenter'] if r['deployment'].get('datacenter') else ''}",
                   st["cell"]),
                _p(f"{v['change_id']} {str(r['source'].get('commit_sha') or '')[:10]}", st["cell"]),
                _p(", ".join(r["authorisation"].get("counted_approvers") or []) or "-", st["cell"]),
                _p(v["status"], st["cell"]),
                _p(_mark(valid.get(v["record_id"], False), "ok", "FAIL"), st["cell"], markup=True)])
        flow.append(_table(rows, [24 * mm, 28 * mm, 22 * mm, 28 * mm, 30 * mm, 22 * mm, WIDTH - 154 * mm]))
    else:
        flow.append(_p("No deployments in the period.", st["body"]))
    flow += [Spacer(1, 8)] + _how_to_verify(st, plural=True)

    results = {r["record_id"]: r for r in verification["records"]}
    for v in views:
        flow.append(PageBreak())
        flow += record_flow({**v, "verification": results.get(v["record_id"])}, st, keys.get(v["record_id"]))
        flow += [Spacer(1, 6)] + _body_appendix(v, st)
    pdf.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
