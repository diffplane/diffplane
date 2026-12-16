// Drift page of the tfdriftcheck plugin, served from plugins/tfdriftcheck/web/ and loaded
// by the core UI (loadPluginPages in web/app.js) while the plugin is enabled. Uses the
// core helpers esc, escJs, utcDate, driftFindingsHtml and the global currentUserRole.

registerPluginPage('drift', { show: () => loadDriftPage() });

const DRIFT_API = '/api/plugins/tfdriftcheck';
const DRIFT_STATES = {
    drift: ['elevated', 'drift'], accepted: ['normal', 'drift accepted'], in_sync: ['normal', 'in sync'],
    unknown: ['unknown', 'not checked yet'],
};
let driftPage = null;

function driftStateBadge(t) {
    const [level, label] = DRIFT_STATES[t.state] || ['unknown', t.state];
    return `<span class="security-badge level-${level}">${esc(label)}</span>`;
}

function driftWhen(iso) { return iso ? esc(utcDate(iso).toLocaleString()) : '–'; }

async function loadDriftPage() {
    const response = await fetch(`${DRIFT_API}/status`);
    if (!response.ok) {
        document.getElementById('drift-targets').innerHTML = `<p class="rejected">Could not load drift status (${response.status}).</p>`;
        return;
    }
    driftPage = await response.json();
    const m = driftPage.metrics;
    document.getElementById('drift-metrics').innerHTML = [
        ['Workspaces', driftPage.targets.length, ''],
        ['Drifted now', driftPage.targets.filter(t => t.state === 'drift').length, 'stat-danger'],
        [`Drift events (${m.days} d)`, m.drift_events, 'stat-warning'],
        ['Median time to resolve', m.median_hours_to_resolve == null ? '–' : `${m.median_hours_to_resolve} h`, ''],
    ].map(([label, value, cls]) => `<div class="stat-card"><div class="stat-label">${esc(label)}</div><div class="stat-value ${cls}">${esc(value)}</div></div>`).join('');
    document.getElementById('drift-schedule').innerHTML = driftPage.interval_seconds
        ? `Checked every ${esc(Math.round(driftPage.interval_seconds / 60))} min${driftPage.next_round_at ? `; next round ${driftWhen(driftPage.next_round_at)}` : ''}.
           <code>tofu plan -refresh-only -detailed-exitcode</code>, then the inventory for resources outside every state. Nothing is applied.`
        : 'The hourly schedule is off (DRIFT_CHECK_INTERVAL=0); checks run with Check now.';

    const isAdmin = currentUserRole === 'admin';
    const canRun = ['admin', 'editor'].includes(currentUserRole);
    const rows = driftPage.targets.map(t => {
        const c = t.last_check;
        const lastLine = !c ? 'never'
            : c.status === 'error' ? `<span class="rejected">error</span> ${driftWhen(c.checked_at)}<div class="approval-detail">${esc((c.error || '').slice(0, 160))}</div>`
            : `${driftWhen(c.checked_at)}<div class="approval-detail">${esc(c.drifted_count)} drifted · ${esc(c.unmanaged_count)} out of state · ${esc(c.duration_seconds)} s</div>`;
        return `<tr>
            <td><strong>${esc(t.name)}</strong>${t.enabled ? '' : ' <span class="approval-detail">(off)</span>'}
                <div class="approval-detail">${esc(t.repository)} · ${esc(t.environment)}${t.datacenter ? ' · ' + esc(t.datacenter) : ''}</div></td>
            <td><code>${esc(t.workspace)}</code><div class="approval-detail">${t.config === 'repository' ? `applied commit ${esc((t.commit_sha || '').slice(0, 10))}` : 'executor configuration'} · ${esc(t.executor_id || 'default')}</div></td>
            <td>${driftStateBadge(t)}${t.drift_change_id ? `<div class="approval-detail"><a href="#" onclick="openDriftChange('${escJs(t.drift_change_id)}'); return false;">${esc(t.drift_change_id)}</a> ${esc(t.drift_change_status || '')}</div>` : ''}</td>
            <td>${lastLine}</td>
            <td style="white-space:nowrap;">
                ${canRun ? `<button class="btn-primary btn-sm" onclick="runDriftCheck(${Number(t.id)}, this)" ${t.running ? 'disabled' : ''}>${t.running ? 'Running…' : 'Check now'}</button>` : ''}
                <button class="btn-secondary btn-sm" onclick="showDriftTarget(${Number(t.id)})">Details</button>
                ${isAdmin ? `<button class="btn-secondary btn-sm" onclick="toggleDriftTarget(${Number(t.id)}, ${t.enabled ? 'false' : 'true'})">${t.enabled ? 'Turn off' : 'Turn on'}</button>` : ''}
            </td></tr>`;
    }).join('');
    document.getElementById('drift-targets').innerHTML = rows
        ? `<table class="security-table"><thead><tr><th>Target</th><th>Workspace</th><th>State</th><th>Last check</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
        : '<p class="text-muted">No workspaces yet: they appear after the first successful OpenTofu apply, or add one below.</p>';

    document.getElementById('drift-add-card').style.display = isAdmin ? '' : 'none';
    if (isAdmin) {
        const executors = await fetch('/api/plugins/terraform_executor/executors').then(r => r.ok ? r.json() : []).catch(() => []);
        document.getElementById('drift-executor').innerHTML = executors.map(e => `<option value="${esc(e.executor_id)}">${esc(e.executor_name)} (${esc(e.executor_id)})</option>`).join('');
    }
}

function openDriftChange(changeId) {
    showSection('dashboard');
    setTimeout(() => showChangeDetails(changeId, 'drift'), 300);
}

async function runDriftCheck(targetId, button) {
    button.disabled = true;
    button.textContent = 'Checking…';
    const response = await fetch(`${DRIFT_API}/targets/${targetId}/check`, { method: 'POST' });
    const result = await response.json().catch(() => ({}));
    await loadDriftPage();
    if (response.ok) showDriftTarget(targetId, result);
    else document.getElementById('drift-targets').insertAdjacentHTML('afterbegin', `<p class="rejected">${esc(result.detail || response.status)}</p>`);
}

async function showDriftTarget(targetId, latest) {
    const t = (driftPage.targets || []).find(x => x.id === targetId);
    const history = await fetch(`${DRIFT_API}/targets/${targetId}/checks?limit=20`).then(r => r.ok ? r.json() : []);
    const check = latest || (history[0] ? await fetch(`${DRIFT_API}/checks/${history[0].id}`).then(r => r.json()) : null);
    const isAdmin = currentUserRole === 'admin';
    const kinds = driftPage.inventory_kinds || [];
    document.getElementById('drift-detail-card').style.display = '';
    document.getElementById('drift-detail-title').textContent = `${t.name}: workspace ${t.workspace}`;
    document.getElementById('drift-detail').innerHTML = `
        ${check ? `<h3 style="margin-top:0;">Latest check: ${esc(check.status.replace('_', ' '))}${check.exit_code != null ? ` (exit code ${esc(check.exit_code)})` : ''}</h3>
            ${check.error ? `<p class="rejected">${esc(check.error)}</p>` : ''}
            ${check.status === 'in_sync' ? '<p>The resources in state match the cloud, and the inventory found nothing outside every state.</p>' : ''}
            ${driftFindingsHtml(check)}
            ${check.log ? `<details style="margin-top:8px;"><summary style="cursor:pointer;">Executor log</summary><pre class="log-output" style="max-height:320px;overflow:auto;">${esc(check.log)}</pre></details>` : ''}` : '<p>Not checked yet.</p>'}
        <h3>Inventory</h3>
        <p class="approval-detail">${t.inventory.length ? `Listed: ${t.inventory.map(k => `<code>${esc(k)}</code>`).join(' ')}` : 'Off.'}
            Ignored: ${t.ignore.length ? t.ignore.map(p => `<code>${esc(p)}</code>`).join(' ') : 'nothing'}.</p>
        ${isAdmin ? `<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-end;">
            <div style="flex-basis:100%;"><div class="approval-detail" style="margin-bottom:4px;">Kinds listed</div>
                <div style="display:flex;flex-wrap:wrap;gap:6px 16px;">${kinds.map(k => `<span title="${esc(k.note)}" style="display:inline-flex;align-items:center;gap:5px;font-size:0.85rem;">
                <input type="checkbox" class="drift-kind" id="drift-kind-${esc(k.name)}" value="${esc(k.name)}" ${t.inventory.includes(k.name) ? 'checked' : ''} style="width:auto;margin:0;"><code>${esc(k.name)}</code></span>`).join('')}</div></div>
            <div class="form-group" style="margin:0;flex:1;min-width:220px;"><label for="drift-edit-ignore">Ignore (type:id globs)</label>
                <input type="text" id="drift-edit-ignore" value="${esc(t.ignore.join(', '))}"></div>
            <button class="btn-secondary btn-sm" onclick="saveDriftInventory(${Number(t.id)})">Save</button></div>` : ''}
        <h3>History</h3>
        <table class="security-table"><thead><tr><th>Checked</th><th>Result</th><th>By</th><th>Change</th></tr></thead><tbody>
        ${history.map(h => `<tr><td>${driftWhen(h.checked_at)}</td>
            <td>${esc(h.status.replace('_', ' '))}${h.status === 'error' ? '' : ` · ${esc(h.drifted_count)} drifted · ${esc(h.unmanaged_count)} out of state`}</td>
            <td>${esc(h.triggered_by)}</td><td>${h.change_id ? esc(h.change_id) : ''}</td></tr>`).join('')}
        </tbody></table>`;
    document.getElementById('drift-detail-card').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function toggleDriftTarget(targetId, enabled) {
    await fetch(`${DRIFT_API}/targets/${targetId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enabled }) });
    loadDriftPage();
}

async function saveDriftInventory(targetId) {
    const inventory = [...document.querySelectorAll('.drift-kind:checked')].map(c => c.value);
    const ignore = document.getElementById('drift-edit-ignore').value.split(',').map(s => s.trim()).filter(Boolean);
    await fetch(`${DRIFT_API}/targets/${targetId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ inventory, ignore }) });
    await loadDriftPage();
    showDriftTarget(targetId);
}

async function addDriftTarget(button) {
    const value = id => document.getElementById(id).value.trim();
    const body = {
        name: value('drift-name'), repository: value('drift-repository'), environment: value('drift-environment'),
        executor_id: value('drift-executor'), workspace: value('drift-workspace') || null,
        ignore: value('drift-ignore').split(',').map(s => s.trim()).filter(Boolean),
    };
    button.disabled = true;
    try {
        const response = await fetch(`${DRIFT_API}/targets`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const result = await response.json().catch(() => ({}));
        document.getElementById('drift-add-result').textContent = response.ok ? `Added; it is checked in the next round, or now with Check now.`
            : `Not added: ${typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail || response.status)}`;
    } finally {
        button.disabled = false;
        loadDriftPage();
    }
}
