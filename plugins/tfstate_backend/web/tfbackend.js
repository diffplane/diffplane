// Terraform State Backend page of the tfstate_backend plugin, served from
// plugins/tfstate_backend/web/ and loaded by the core UI while the plugin is
// enabled. Uses the core helpers esc, mermaidLabel, currentUserRole and the
// Mermaid library the core page loads. The server enforces every permission;
// admin-only controls are merely hidden from others here.

registerPluginPage('tfbackend', { show: () => tfbTab(tfbCurrentTab) });
document.addEventListener('diffplane:theme', () => { if (tfbGraphSource) tfbDrawGraph(); });

const TFB = '/api/plugins/tfstate_backend';
let tfbCurrentTab = 'workspaces';
let tfbWorkspace = null;
let tfbWsView = 'overview';
let tfbGraphSource = null;

async function tfbApi(path, opts = {}) {
    const init = { ...opts, headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) } };
    if (init.body && typeof init.body !== 'string') init.body = JSON.stringify(init.body);
    const r = await fetch(TFB + path, init);
    const text = await r.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = text; }
    if (!r.ok) {
        const d = data && data.detail !== undefined ? data.detail : data;
        const msg = typeof d === 'string' ? d : (d && d.message) || JSON.stringify(d);
        throw new Error(msg || `HTTP ${r.status}`);
    }
    return data;
}

const tfbIsAdmin = () => typeof currentUserRole !== 'undefined' && currentUserRole === 'admin';
const tfbIsEditor = () => typeof currentUserRole !== 'undefined' && ['admin', 'editor'].includes(currentUserRole);
// Auditors read everything an admin reads (verification, downloads, tokens) and change nothing.
const tfbCanReadAll = () => tfbIsAdmin() || (typeof currentUserRole !== 'undefined' && currentUserRole === 'auditor');
const tfbWhen = t => t ? new Date(t.endsWith('Z') ? t : t + 'Z').toLocaleString() : '';
const tfbPill = (text, cls) => `<span class="tfb-pill ${esc(cls || text)}">${esc(text)}</span>`;
const tfbErr = e => `<div class="tfb-error">${esc(e.message || e)}</div>`;

function tfbTab(tab) {
    tfbCurrentTab = tab;
    ['workspaces', 'transactions', 'tokens'].forEach(name => {
        document.getElementById(`tfb-tab-${name}`).className = name === tab ? 'btn-primary-small' : 'btn-secondary-small';
        document.getElementById(`tfb-${name}-panel`).style.display = name === tab ? 'block' : 'none';
    });
    document.querySelectorAll('#tfbackend-section .tfb-admin').forEach(el => { el.style.display = tfbIsAdmin() ? '' : 'none'; });
    if (tab === 'workspaces') tfbLoadWorkspaces();
    if (tab === 'transactions') { tfbFillWorkspaceSelect(); tfbLoadTxs(); }
    if (tab === 'tokens') tfbLoadTokens();
}

// --- workspaces ----------------------------------------------------------------

async function tfbLoadWorkspaces() {
    const el = document.getElementById('tfb-ws-list');
    try {
        const list = await tfbApi('/workspaces');
        el.innerHTML = list.length ? list.map(w => `
            <div class="tfb-ws ${w.name === tfbWorkspace ? 'sel' : ''}" onclick="tfbSelect('${escJs(w.name)}')">
                <b>${esc(w.name)}</b>
                <div class="tfb-meta">serial ${w.serial} · ${w.managed_instances} instances${w.environment ? ' · ' + esc(w.environment) : ''}</div>
                <div>${w.locks.length ? tfbPill(`${w.locks.length} lock${w.locks.length > 1 ? 's' : ''}`, 'lock') : ''}
                     ${w.open_transactions ? tfbPill(`${w.open_transactions} open`, 'open') : ''}
                     ${w.frozen ? tfbPill('frozen') : ''}${w.protected.length ? tfbPill('protected', '') : ''}</div>
            </div>`).join('') : '<div class="tfb-empty">No workspaces yet. Terraform creates one on its first write (when allowed), or an admin creates it here.</div>';
        if (tfbWorkspace) tfbRenderWorkspace();
    } catch (e) { el.innerHTML = tfbErr(e); }
}

function tfbSelect(name) {
    tfbWorkspace = name;
    tfbWsView = 'overview';
    tfbLoadWorkspaces();
}

function tfbNewWorkspace() {
    tfbWorkspace = null;
    document.getElementById('tfb-ws-detail').innerHTML = `
        <div class="card-header"><h2>New workspace</h2></div>
        <div class="card-body">
            <div class="form-group"><label>Name</label><input type="text" id="tfb-nw-name" placeholder="production-network"></div>
            <div class="form-group"><label>Diffplane environment (approvals are checked for it)</label><input type="text" id="tfb-nw-env" placeholder="production"></div>
            <div class="form-group"><label>Protected address patterns, one per line (change only with an approved change; * = everything)</label><textarea id="tfb-nw-prot" rows="3"></textarea></div>
            <label class="tfb-check"><input type="checkbox" id="tfb-nw-tx"> Writes only through transactions</label>
            <div class="form-group"><label>Description</label><input type="text" id="tfb-nw-desc"></div>
            <button class="btn-primary" onclick="tfbCreateWorkspace()">Create</button>
            <div id="tfb-nw-result"></div>
        </div>`;
}

async function tfbCreateWorkspace() {
    const lines = id => document.getElementById(id).value.split('\n').map(s => s.trim()).filter(Boolean);
    try {
        const w = await tfbApi('/workspaces', { method: 'POST', body: {
            name: document.getElementById('tfb-nw-name').value.trim(),
            environment: document.getElementById('tfb-nw-env').value.trim() || null,
            protected: lines('tfb-nw-prot'),
            require_transaction: document.getElementById('tfb-nw-tx').checked,
            description: document.getElementById('tfb-nw-desc').value.trim() || null,
        } });
        tfbSelect(w.name);
    } catch (e) { document.getElementById('tfb-nw-result').innerHTML = tfbErr(e); }
}

function tfbWsTabs() {
    const views = [['overview', 'Overview'], ['versions', 'Versions'], ['resources', 'Resources'], ['graph', 'Graph']];
    return `<div class="tfb-sub">${views.map(([v, l]) =>
        `<button class="${v === tfbWsView ? 'btn-primary-small' : 'btn-secondary-small'}" onclick="tfbWsView='${v}';tfbRenderWorkspace()">${l}</button>`).join('')}</div>`;
}

async function tfbRenderWorkspace() {
    const box = document.getElementById('tfb-ws-detail');
    const name = tfbWorkspace;
    try {
        const w = await tfbApi(`/workspaces/${encodeURIComponent(name)}`);
        const head = `<div class="card-header"><h2>${esc(w.name)}</h2><span class="tfb-meta">serial ${w.serial}</span></div>`;
        let body = '';
        if (tfbWsView === 'overview') body = tfbOverview(w);
        box.innerHTML = head + `<div class="card-body">${tfbWsTabs()}<div id="tfb-ws-body">${body}</div></div>`;
        if (tfbWsView === 'versions') tfbVersions(name);
        if (tfbWsView === 'resources') tfbResources(name);
        if (tfbWsView === 'graph') tfbGraph(name);
    } catch (e) { box.innerHTML = `<div class="card-body">${tfbErr(e)}</div>`; }
}

function tfbOverview(w) {
    const locks = w.locks.length ? `<table class="tfb-table"><thead><tr><th>Lock</th><th>Operation</th><th>Who</th><th>Since</th><th></th></tr></thead><tbody>
        ${w.locks.map(l => `<tr><td class="tfb-mono">${esc(l.id)}${l.tx_id ? `<br>${tfbPill('transaction ' + l.tx_id.slice(0, 8), 'open')}` : ''}</td>
            <td>${esc(l.operation || '')}</td><td>${esc(l.who || l.holder || '')}</td><td>${tfbWhen(l.created_at)}</td>
            <td>${tfbIsAdmin() ? `<button class="btn-secondary-small" onclick="tfbForceUnlock('${escJs(w.name)}','${escJs(l.id)}')">Force unlock</button>` : ''}</td></tr>`).join('')}
        </tbody></table>` : '<p class="tfb-meta">Not locked.</p>';
    const policy = tfbIsAdmin() ? `
        <h3>Rules</h3>
        <div class="form-group"><label>Environment</label><input type="text" id="tfb-p-env" value="${esc(w.environment || '')}"></div>
        <div class="form-group"><label>Protected address patterns (one per line)</label><textarea id="tfb-p-prot" rows="3">${esc(w.protected.join('\n'))}</textarea></div>
        <label class="tfb-check"><input type="checkbox" id="tfb-p-tx" ${w.require_transaction ? 'checked' : ''}> Writes only through transactions</label>
        <label class="tfb-check"><input type="checkbox" id="tfb-p-frozen" ${w.frozen ? 'checked' : ''}> Frozen: nothing may write</label>
        <button class="btn-primary-small" onclick="tfbSavePolicy('${escJs(w.name)}')">Save rules</button>
        <div id="tfb-p-result"></div>` : `
        <div class="tfb-kv"><span>Environment</span><span>${esc(w.environment || '—')}</span>
            <span>Protected</span><span class="tfb-mono">${esc(w.protected.join(', ') || '—')}</span>
            <span>Transactions only</span><span>${w.require_transaction ? 'yes' : 'no'}</span>
            <span>Frozen</span><span>${w.frozen ? 'yes' : 'no'}</span></div>`;
    return `
        <div class="tfb-kv">
            <span>Lineage</span><span class="tfb-mono">${esc(w.lineage || '—')}</span>
            <span>Managed instances</span><span>${w.managed_instances}</span>
            <span>Open transactions</span><span>${w.open_transactions}</span>
            <span>Updated</span><span>${tfbWhen(w.updated_at)}</span>
            ${w.description ? `<span>Description</span><span>${esc(w.description)}</span>` : ''}
        </div>
        ${tfbCanReadAll() ? `<h3>Integrity</h3>
        <p class="tfb-help">Every version is chained to the previous one and signed with Diffplane's governance key,
            and so are the rules below. Terraform is only ever given a version that verifies.
            Verifying walks the whole history and compares it with Diffplane's audit log.</p>
        <button class="btn-secondary-small" onclick="tfbVerify('${escJs(w.name)}')">Verify ledger</button>
        <div id="tfb-verify-result"></div>` : ''}
        <h3>Backend configuration</h3>
        <p class="tfb-help">Whole-state access. For work on part of the state, open a transaction: it gets its own address.</p>
        <pre class="tfb-pre">${esc(w.backend.hcl)}</pre>
        <h3>Locks</h3>${locks}
        ${policy}`;
}

async function tfbVerify(name) {
    const el = document.getElementById('tfb-verify-result');
    el.innerHTML = '<p class="tfb-meta">Verifying…</p>';
    try {
        const r = await tfbApi(`/workspaces/${encodeURIComponent(name)}/verify`);
        const audit = r.audit_log.checked ? `${r.audit_log.versions_in_audit_log} in Diffplane's audit log` : 'audit log not checked';
        const head = r.head_hash ? `, head <span class="tfb-mono">${esc(r.head_hash.slice(0, 16))}…</span>` : '';
        const sigs = r.signatures_checked ? '' : ' Signatures not checked: no signing key is configured.';
        el.innerHTML = r.valid
            ? `<p class="tfb-ok">Intact: ${r.versions_checked} version(s)${head}; ${audit}.${esc(sigs)}</p>`
            : `<div class="tfb-error"><strong>Integrity problems</strong><ul>${r.problems.map(p =>
                `<li>${p.serial != null ? `serial ${p.serial}: ` : p.version_id != null ? `version ${p.version_id}: ` : ''}${esc(p.problem)}</li>`).join('')}</ul>
                <p class="tfb-meta">Do not repair the database: snapshot it first. A version that does not verify is never
                served; roll back to the newest good version to continue (see docs/TFSTATE_BACKEND.md).</p></div>`;
    } catch (e) { el.innerHTML = tfbErr(e); }
}

async function tfbSavePolicy(name) {
    try {
        await tfbApi(`/workspaces/${encodeURIComponent(name)}`, { method: 'PATCH', body: {
            environment: document.getElementById('tfb-p-env').value.trim() || null,
            protected: document.getElementById('tfb-p-prot').value.split('\n').map(s => s.trim()).filter(Boolean),
            require_transaction: document.getElementById('tfb-p-tx').checked,
            frozen: document.getElementById('tfb-p-frozen').checked,
        } });
        tfbLoadWorkspaces();
    } catch (e) { document.getElementById('tfb-p-result').innerHTML = tfbErr(e); }
}

async function tfbForceUnlock(name, id) {
    try {
        await tfbApi(`/workspaces/${encodeURIComponent(name)}/locks/${encodeURIComponent(id)}`, { method: 'DELETE' });
        tfbLoadWorkspaces();
    } catch (e) { document.getElementById('tfb-ws-body').insertAdjacentHTML('afterbegin', tfbErr(e)); }
}

// --- versions ----------------------------------------------------------------------

async function tfbVersions(name) {
    const el = document.getElementById('tfb-ws-body');
    try {
        const vs = await tfbApi(`/workspaces/${encodeURIComponent(name)}/versions?limit=200`);
        const sum = s => ['create', 'update', 'delete'].filter(k => s[k]).map(k => tfbPill(`${s[k]} ${k}`, k)).join('') +
            (s.outputs ? tfbPill(`${s.outputs} outputs`, '') : '');
        el.innerHTML = `<div class="tfb-scroll"><table class="tfb-table"><thead><tr><th>Serial</th><th>Source</th><th>Changes</th><th>By</th><th>When</th><th>Ledger</th><th></th></tr></thead><tbody>
            ${vs.map((v, i) => `<tr>
                <td><a href="#" onclick="tfbVersion('${escJs(name)}',${v.id},${vs[i + 1] ? vs[i + 1].id : 'null'});return false">${v.serial}</a></td>
                <td>${tfbPill(v.source)}${v.tx_id ? `<br><span class="tfb-meta tfb-mono">tx ${esc(v.tx_id.slice(0, 8))}</span>` : ''}${v.change_id ? `<br><span class="tfb-meta">${esc(v.change_id)}</span>` : ''}</td>
                <td>${sum(v.summary || {})}</td><td>${esc(v.created_by || '')}</td><td>${tfbWhen(v.created_at)}</td>
                <td>${tfbLedgerCell(v)}</td>
                <td>${tfbIsAdmin() && i > 0 ? `<button class="btn-secondary-small" onclick="tfbRollback('${escJs(name)}',${v.id},${v.serial})">Make live</button>` : ''}
                    ${tfbCanReadAll() ? `<a class="btn-secondary-small" href="${TFB}/workspaces/${encodeURIComponent(name)}/versions/${v.id}/state"${tfbIsAdmin() ? '' : ' title="Secrets are masked as ***"'}>${tfbIsAdmin() ? 'Download' : 'Download (secrets masked)'}</a>` : ''}</td>
            </tr>`).join('')}</tbody></table></div><div id="tfb-version-detail"></div>`;
    } catch (e) { el.innerHTML = tfbErr(e); }
}

// A version's place in the ledger, as the server verified it (chain, digest, signature).
function tfbLedgerCell(v) {
    const problems = v.ledger_problems || [];
    const pill = problems.length ? tfbPill('does not verify', 'delete')
        : !v.signatures_checked ? tfbPill('chained, signature not checked', 'update')
        : tfbPill('verified', 'create');
    const hash = v.record_hash ? `<br><span class="tfb-meta tfb-mono" title="chain hash ${esc(v.record_hash)}">${esc(v.record_hash.slice(0, 10))}</span>` : '';
    const why = problems.length ? `<div class="tfb-meta tfb-bad">${problems.map(esc).join('<br>')}</div>` : '';
    return pill + hash + why;
}

async function tfbVersion(name, id, previousId) {
    const el = document.getElementById('tfb-version-detail');
    try {
        const v = await tfbApi(`/workspaces/${encodeURIComponent(name)}/versions/${id}`);
        el.innerHTML = `<h3>Serial ${v.serial}: what changed</h3>
            ${v.changes.length ? `<table class="tfb-table"><tbody>${v.changes.map(c =>
                `<tr><td>${tfbPill(c.action)}</td><td><code>${esc(c.address)}</code>${c.mode === 'data' ? ' <span class="tfb-meta">(data)</span>' : ''}</td></tr>`).join('')}</tbody></table>`
              : '<p class="tfb-meta">No resource changes (outputs or metadata only).</p>'}`;
    } catch (e) { el.innerHTML = tfbErr(e); }
}

async function tfbRollback(name, id, serial) {
    const el = document.getElementById('tfb-version-detail');
    el.innerHTML = `<div class="tfb-secret"><b>Make serial ${serial} live again?</b>
        <p class="tfb-help">A new version with its content is written; history is kept. The infrastructure is not
        touched: this repairs a wrong state, it does not undo a change.</p>
        <div class="tfb-row"><input type="text" id="tfb-rb-change" placeholder="approved change (if protected resources change)">
        <button class="btn-primary-small" onclick="tfbDoRollback('${escJs(name)}',${id})">Roll back</button></div><div id="tfb-rb-result"></div></div>`;
}

async function tfbDoRollback(name, id) {
    try {
        const change = document.getElementById('tfb-rb-change').value.trim() || null;
        await tfbApi(`/workspaces/${encodeURIComponent(name)}/rollback`, { method: 'POST', body: { version_id: id, change_id: change } });
        tfbRenderWorkspace();
        tfbLoadWorkspaces();
    } catch (e) { document.getElementById('tfb-rb-result').innerHTML = tfbErr(e); }
}

// --- resources -----------------------------------------------------------------------

async function tfbResources(name, q = '') {
    const el = document.getElementById('tfb-ws-body');
    if (!document.getElementById('tfb-res-q')) {
        el.innerHTML = `<div class="tfb-row"><input type="text" id="tfb-res-q" placeholder="filter by address" oninput="tfbResourcesFilter()">
            <select id="tfb-res-mode" class="filter-select" onchange="tfbResourcesFilter()"><option value="managed">managed</option><option value="data">data</option><option value="">all</option></select></div>
            <div class="tfb-layout" style="grid-template-columns: 1.2fr 1fr"><div id="tfb-res-list" class="tfb-scroll"></div><div id="tfb-res-detail"></div></div>`;
    }
    const mode = document.getElementById('tfb-res-mode').value;
    try {
        const rows = await tfbApi(`/workspaces/${encodeURIComponent(name)}/resources?q=${encodeURIComponent(q)}&mode=${mode}&limit=2000`);
        document.getElementById('tfb-res-list').innerHTML = `<table class="tfb-table"><thead><tr><th>Address</th><th>Last changed in</th></tr></thead><tbody>
            ${rows.map(r => `<tr><td><a href="#" onclick="tfbResource('${escJs(name)}','${escJs(r.address)}');return false"><code>${esc(r.address)}</code></a>
                ${r.status ? tfbPill(r.status, 'delete') : ''}</td><td class="tfb-meta">version ${r.version_id}</td></tr>`).join('')}
            </tbody></table>${rows.length >= 2000 ? '<p class="tfb-meta">First 2000 shown; filter to narrow.</p>' : ''}`;
    } catch (e) { document.getElementById('tfb-res-list').innerHTML = tfbErr(e); }
}

let tfbResTimer = null;
function tfbResourcesFilter() {
    clearTimeout(tfbResTimer);
    tfbResTimer = setTimeout(() => tfbResources(tfbWorkspace, document.getElementById('tfb-res-q').value.trim()), 250);
}

async function tfbResource(name, address) {
    const el = document.getElementById('tfb-res-detail');
    try {
        const [hist, rows] = await Promise.all([
            tfbApi(`/workspaces/${encodeURIComponent(name)}/history?address=${encodeURIComponent(address)}`),
            (tfbIsEditor() || tfbCanReadAll()) ? tfbApi(`/workspaces/${encodeURIComponent(name)}/resources?attributes=true&mode=&q=${encodeURIComponent(address)}`) : Promise.resolve([]),
        ]);
        const row = rows.find(r => r.address === address);
        el.innerHTML = `<h3 class="tfb-mono">${esc(address)}</h3>
            ${row ? `<div class="tfb-kv"><span>Type</span><span>${esc(row.type)}</span><span>Provider</span><span class="tfb-mono">${esc(row.provider || '')}</span>
                <span>Depends on</span><span class="tfb-mono">${esc((row.dependencies || []).join(', ') || '—')}</span></div>
                <pre class="tfb-pre">${esc(row.attributes === null ? '(hidden: sensitive values could not be located)' : JSON.stringify(row.attributes, null, 2))}</pre>` : ''}
            <h3>History</h3>
            <table class="tfb-table"><tbody>${hist.map(h => `<tr><td>${tfbPill(h.action)}</td><td>serial ${h.serial}</td>
                <td>${tfbPill(h.source)}</td><td>${esc(h.created_by || '')}</td><td>${tfbWhen(h.created_at)}</td></tr>`).join('')}</tbody></table>`;
    } catch (e) { el.innerHTML = tfbErr(e); }
}

// --- graph -----------------------------------------------------------------------------

async function tfbGraph(name) {
    const el = document.getElementById('tfb-ws-body');
    el.innerHTML = `<div class="tfb-row"><input type="text" id="tfb-g-module" placeholder="module (e.g. module.network), empty for all">
        <button class="btn-secondary-small" onclick="tfbGraphLoad()">Draw</button><span class="tfb-meta" id="tfb-g-info"></span></div>
        <div id="tfb-g-out" class="tfb-graph"></div>`;
    tfbGraphLoad();
}

async function tfbGraphLoad() {
    const module = document.getElementById('tfb-g-module').value.trim();
    try {
        const g = await tfbApi(`/workspaces/${encodeURIComponent(tfbWorkspace)}/graph${module ? '?module=' + encodeURIComponent(module) : ''}`);
        const limit = 250;
        const nodes = g.nodes.slice(0, limit);
        const ids = new Map(nodes.map((n, i) => [n.id, 'n' + i]));
        const byModule = new Map();
        nodes.forEach(n => { const m = n.module || '(root)'; if (!byModule.has(m)) byModule.set(m, []); byModule.get(m).push(n); });
        const out = ['flowchart LR'];
        let sg = 0;
        for (const [m, ns] of byModule) {
            out.push(`  subgraph s${sg++}["${mermaidLabel([m])}"]`);
            ns.forEach(n => out.push(`    ${ids.get(n.id)}["${mermaidLabel([n.id.split('.').slice(-2).join('.') + (n.instances > 1 ? ` ×${n.instances}` : '')])}"]`));
            out.push('  end');
        }
        g.edges.filter(e => ids.has(e.from) && ids.has(e.to)).forEach(e => out.push(`  ${ids.get(e.from)} --> ${ids.get(e.to)}`));
        tfbGraphSource = out.join('\n');
        document.getElementById('tfb-g-info').textContent =
            `${g.nodes.length} resources, ${g.edges.length} dependencies${g.nodes.length > limit ? ` (first ${limit} drawn: pick a module)` : ''}`;
        tfbDrawGraph();
    } catch (e) { document.getElementById('tfb-g-out').innerHTML = tfbErr(e); }
}

let tfbGraphSeq = 0;
async function tfbDrawGraph() {
    const out = document.getElementById('tfb-g-out');
    if (!out || !tfbGraphSource || !window.mermaid) return;
    try {
        const { svg } = await window.mermaid.render(`tfb-graph-${++tfbGraphSeq}`, tfbGraphSource);
        out.innerHTML = svg;
    } catch (e) { out.innerHTML = tfbErr(e); }
}

// --- transactions --------------------------------------------------------------------

async function tfbFillWorkspaceSelect() {
    try {
        const list = await tfbApi('/workspaces');
        document.getElementById('tfb-tx-ws').innerHTML = list.map(w =>
            `<option value="${esc(w.name)}" ${w.name === tfbWorkspace ? 'selected' : ''}>${esc(w.name)}</option>`).join('');
    } catch (e) { /* the list below shows the error */ }
}

async function tfbOpenTx() {
    const res = document.getElementById('tfb-tx-result');
    const body = {
        workspace: document.getElementById('tfb-tx-ws').value,
        scope: document.getElementById('tfb-tx-scope').value.split('\n').map(s => s.trim()).filter(Boolean),
        change_id: document.getElementById('tfb-tx-change').value.trim() || null,
        note: document.getElementById('tfb-tx-note').value.trim() || null,
        include_dependents: document.getElementById('tfb-tx-deps').checked,
    };
    const file = document.getElementById('tfb-tx-plan').files[0];
    try {
        if (file) body.plan = JSON.parse(await file.text());
        const tx = await tfbApi('/transactions', { method: 'POST', body });
        res.innerHTML = `<div class="tfb-secret"><b>Transaction ${esc(tx.id)}</b>
            <p class="tfb-help">Scope: <code>${esc(tx.scope.join(', '))}</code>${tx.dependents.length ? ` (${tx.dependents.length} dependents added)` : ''}.
            The password is shown once. Valid until ${tfbWhen(tx.expires_at)} or until committed.</p>
            ${tx.overlapping.length ? `<p class="tfb-error">Overlaps ${tx.overlapping.length} open transaction(s): its runs will wait for theirs.</p>` : ''}
            <pre class="tfb-pre">export TF_HTTP_ADDRESS=${esc(tx.backend.address)}
export TF_HTTP_LOCK_ADDRESS=$TF_HTTP_ADDRESS
export TF_HTTP_UNLOCK_ADDRESS=$TF_HTTP_ADDRESS
export TF_HTTP_USERNAME=${esc(tx.credentials.username)}
export TF_HTTP_PASSWORD=${esc(tx.credentials.password)}</pre></div>`;
        tfbLoadTxs();
    } catch (e) { res.innerHTML = tfbErr(e); }
}

async function tfbLoadTxs() {
    const el = document.getElementById('tfb-tx-list');
    const status = document.getElementById('tfb-tx-filter').value;
    try {
        const txs = await tfbApi(`/transactions?limit=200${status ? '&status=' + status : ''}`);
        el.innerHTML = txs.length ? `<table class="tfb-table"><thead><tr><th>Transaction</th><th>Workspace</th><th>Scope</th><th>By</th><th></th></tr></thead><tbody>
            ${txs.map(t => `<tr>
                <td><a href="#" onclick="tfbTx('${escJs(t.id)}');return false" class="tfb-mono">${esc(t.id.slice(0, 8))}</a><br>${tfbPill(t.status)}
                    ${t.approved ? tfbPill('approved', 'committed') : ''}${t.last_refusal ? tfbPill('refused write', 'delete') : ''}</td>
                <td>${esc(t.workspace)}${t.change_id ? `<br><span class="tfb-meta">${esc(t.change_id)}</span>` : ''}</td>
                <td class="tfb-mono">${esc(t.scope.slice(0, 4).join(', '))}${t.scope.length > 4 ? ` +${t.scope.length - 4}` : ''}</td>
                <td>${esc(t.created_by || '')}<br><span class="tfb-meta">${tfbWhen(t.created_at)}</span></td>
                <td>${t.status === 'open' ? `<button class="btn-secondary-small" onclick="tfbCloseTx('${escJs(t.id)}','commit')">Commit</button>
                    <button class="btn-secondary-small" onclick="tfbCloseTx('${escJs(t.id)}','abort')">Abort</button>` : ''}</td>
            </tr><tr id="tfb-tx-${esc(t.id)}" style="display:none"><td colspan="5"></td></tr>`).join('')}</tbody></table>`
            : '<p class="tfb-meta">None.</p>';
    } catch (e) { el.innerHTML = tfbErr(e); }
}

async function tfbTx(id) {
    const row = document.getElementById(`tfb-tx-${id}`);
    if (row.style.display !== 'none') { row.style.display = 'none'; return; }
    try {
        const t = await tfbApi(`/transactions/${id}`);
        row.firstElementChild.innerHTML = `
            ${t.last_refusal ? `<div class="tfb-secret"><b>Last refused write (${t.last_refusal.status})</b><p class="tfb-help">${esc(t.last_refusal.message)}</p>
                <p class="tfb-meta">Terraform saved what it had to errored.tfstate. Widen the transaction (open a new one) or plan again.</p></div>` : ''}
            <div class="tfb-kv"><span>Scope</span><span class="tfb-mono">${esc(t.scope.join(', '))}</span>
                ${t.dependents.length ? `<span>Added as dependents</span><span class="tfb-mono">${esc(t.dependents.join(', '))}</span>` : ''}
                <span>Expires</span><span>${tfbWhen(t.expires_at)}</span>${t.note ? `<span>Note</span><span>${esc(t.note)}</span>` : ''}</div>
            ${t.changes.length ? `<table class="tfb-table"><tbody>${t.changes.map(c => `<tr><td>${tfbPill(c.action)}</td><td><code>${esc(c.address)}</code></td><td class="tfb-meta">v${c.version_id}</td></tr>`).join('')}</tbody></table>`
              : '<p class="tfb-meta">Nothing written yet.</p>'}`;
        row.style.display = '';
    } catch (e) { row.firstElementChild.innerHTML = tfbErr(e); row.style.display = ''; }
}

async function tfbCloseTx(id, action) {
    try {
        await tfbApi(`/transactions/${id}/${action}`, { method: 'POST' });
        tfbLoadTxs();
    } catch (e) { document.getElementById('tfb-tx-list').insertAdjacentHTML('afterbegin', tfbErr(e)); }
}

// --- tokens ----------------------------------------------------------------------------

async function tfbLoadTokens() {
    const el = document.getElementById('tfb-tok-list');
    if (!tfbCanReadAll()) { el.innerHTML = '<p class="tfb-meta">Tokens are managed by admins.</p>'; return; }
    try {
        const toks = await tfbApi('/tokens');
        el.innerHTML = `<table class="tfb-table"><thead><tr><th>Username</th><th>Name</th><th>Workspaces</th><th>Permission</th><th>Last used</th><th></th></tr></thead><tbody>
            ${toks.map(t => `<tr><td class="tfb-mono">${esc(t.id)}</td><td>${esc(t.name)}</td><td class="tfb-mono">${esc((t.workspaces || []).join(', '))}</td>
                <td>${tfbPill(t.permission, t.permission === 'write' ? 'update' : '')}</td><td>${tfbWhen(t.last_used_at) || '—'}</td>
                <td>${t.revoked_at ? tfbPill('revoked', 'delete') : tfbIsAdmin() ? `<button class="btn-secondary-small" onclick="tfbRevoke('${escJs(t.id)}')">Revoke</button>` : ''}</td></tr>`).join('')}
            </tbody></table>`;
    } catch (e) { el.innerHTML = tfbErr(e); }
}

async function tfbNewToken() {
    const out = document.getElementById('tfb-tok-new');
    try {
        const days = parseInt(document.getElementById('tfb-tok-days').value, 10);
        const t = await tfbApi('/tokens', { method: 'POST', body: {
            name: document.getElementById('tfb-tok-name').value.trim() || 'token',
            workspaces: document.getElementById('tfb-tok-ws').value.split(',').map(s => s.trim()).filter(Boolean),
            permission: document.getElementById('tfb-tok-perm').value,
            expires_in_days: Number.isFinite(days) ? days : null,
        } });
        out.innerHTML = `<div class="tfb-secret"><b>Shown once.</b><pre class="tfb-pre">TF_HTTP_USERNAME=${esc(t.username)}
TF_HTTP_PASSWORD=${esc(t.password)}</pre></div>`;
        tfbLoadTokens();
    } catch (e) { out.innerHTML = tfbErr(e); }
}

async function tfbRevoke(id) {
    try { await tfbApi(`/tokens/${encodeURIComponent(id)}`, { method: 'DELETE' }); tfbLoadTokens(); }
    catch (e) { document.getElementById('tfb-tok-new').innerHTML = tfbErr(e); }
}
