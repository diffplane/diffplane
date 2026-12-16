// Cost Rules page of the c3x plugin, served from plugins/c3x/web/ and loaded by the
// core UI (loadPluginPages in web/app.js) while the plugin is enabled. Uses the core
// helpers esc, escJs, money, utcDate and the globals currentUsername/currentUserRole.

registerPluginPage('costrules', { show: () => loadCostRules() });

const COSTRULES_API = '/api/plugins/c3x/policies';

function costRuleScope(r) {
    return r.workspace ? `workspace <code>${esc(r.workspace)}</code>` : '<strong>global</strong>';
}

function costRuleValues(r) {
    return `extra approver above <strong>${esc(money(r.extra_approver_threshold))}</strong>/mo ·
        +20 risk above ${esc(r.far_multiplier)}× · unknown cost: ${r.unavailable_requires_approver ? 'extra approver' : 'no extra approver'}`;
}

function costRuleTable(rows, cols) {
    if (!rows.length) return '<p class="text-muted">None.</p>';
    return `<table class="security-table"><thead><tr>${cols.map(c => `<th>${c[0]}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r => `<tr>${cols.map(c => `<td>${c[1](r)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

async function loadCostRules() {
    const response = await fetch(COSTRULES_API);
    if (!response.ok) {
        document.getElementById('costrules-in-force').innerHTML = `<p class="rejected">Could not load cost rules (${response.status}).</p>`;
        return;
    }
    const data = await response.json();
    const isAdmin = currentUserRole === 'admin';
    document.getElementById('costrules-propose-card').style.display = isAdmin ? '' : 'none';

    const builtIn = data.built_in;
    document.getElementById('costrules-in-force').innerHTML = costRuleTable(data.in_force, [
        ['Scope', s => s.workspace ? `workspace <code>${esc(s.workspace)}</code>` : '<strong>global</strong>'],
        ['Rule', s => s.error ? `<span class="rejected">Unknown: ${esc(s.error)} (changes need an extra approver)</span>`
            : s.rule ? `#${esc(s.rule.id)} · ${costRuleValues(s.rule)}` : `built-in · ${costRuleValues(builtIn)}`],
        ['Approved', s => s.rule ? `${esc(s.rule.decided_by)} (proposed by ${esc(s.rule.proposed_by)}) ${esc(utcDate(s.rule.decided_at).toLocaleString())}${s.rule.signed ? ' · signed' : ''}` : '–'],
    ]);

    document.getElementById('costrules-pending').innerHTML = costRuleTable(data.pending, [
        ['#', p => esc(p.id)],
        ['Scope', costRuleScope],
        ['Proposed values', costRuleValues],
        ['Reason', p => esc(p.reason)],
        ['Proposed by', p => `${esc(p.proposed_by)}<div class="approval-detail">${esc(utcDate(p.proposed_at).toLocaleString())}</div>`],
        ['', p => !isAdmin ? '' : p.proposed_by === currentUsername
            ? '<span class="approval-detail">Waiting for another admin</span>'
            : `<button class="btn-primary btn-sm" onclick="decideCostRule(${Number(p.id)}, 'approve', this)">Approve</button>
               <button class="btn-secondary btn-sm" onclick="decideCostRule(${Number(p.id)}, 'reject', this)">Reject</button>`],
    ]);

    document.getElementById('costrules-history').innerHTML = costRuleTable(data.history, [
        ['#', p => esc(p.id)],
        ['Scope', costRuleScope],
        ['Values', costRuleValues],
        ['Decision', p => `<span class="${p.status === 'approved' ? '' : 'rejected'}">${esc(p.status)}</span> by ${esc(p.decided_by)}${p.signed ? ' · signed' : ''}${p.comment ? `<div class="approval-detail">${esc(p.comment)}</div>` : ''}`],
        ['Proposed by', p => `${esc(p.proposed_by)}: ${esc(p.reason)}`],
    ]);
}

async function proposeCostRule(button) {
    const out = document.getElementById('costrules-propose-result');
    const workspace = document.getElementById('costrules-workspace').value.trim();
    const body = {
        workspace: workspace || null,
        extra_approver_threshold: Number(document.getElementById('costrules-threshold').value),
        far_multiplier: Number(document.getElementById('costrules-multiplier').value),
        unavailable_requires_approver: document.getElementById('costrules-unknown').checked,
        reason: document.getElementById('costrules-reason').value.trim(),
    };
    button.disabled = true;
    try {
        const response = await fetch(`${COSTRULES_API}/proposals`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
        });
        const result = await response.json().catch(() => ({}));
        out.textContent = response.ok ? `Proposed as #${result.id}; another admin must approve it.`
            : `Not proposed: ${typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail || response.status)}`;
    } finally {
        button.disabled = false;
        loadCostRules();
    }
}

async function decideCostRule(id, decision, button) {
    button.disabled = true;
    const response = await fetch(`${COSTRULES_API}/proposals/${id}/${decision}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        button.insertAdjacentHTML('afterend', `<span class="rejected"> ${esc(result.detail || response.status)}</span>`);
    }
    loadCostRules();
}
