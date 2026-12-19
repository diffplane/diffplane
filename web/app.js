// Diffplane - Simple application logic

// Performance tracking - Mark when script starts executing
performance.mark('script-start');
const PAGE_LOAD_START = performance.now();
console.log(`⏱️ [0.00ms] Script execution started`);

// Debug logging
const DEBUG = true;
function debugLog(message, data) {
    if (DEBUG) {
        const timestamp = new Date().toISOString();
        const elapsed = (performance.now() - PAGE_LOAD_START).toFixed(2);
        console.log(`⏱️ [${elapsed}ms] ${message}`, data || '');
    }
}

// ---------------------------------------------------------------------------
// Output escaping
//
// This file builds markup with template literals and assigns it via innerHTML.
// Much of the interpolated data is externally controlled -- repository and
// branch names arrive from CI webhooks, change payloads come from the API,
// node addresses from operators -- so every such value must be escaped for the
// context it lands in. Two contexts occur here and they are not the same:
//
//   esc(v)    HTML text or a double-quoted attribute value.
//   escJs(v)  a JS string literal inside an inline handler, e.g.
//             onclick="doThing('${escJs(id)}')". HTML-escaping alone is wrong
//             here: the parser decodes &#39; back to ' before the JS is parsed,
//             so the quote would still break out of the literal.
// ---------------------------------------------------------------------------
function esc(value) {
    if (value === null || value === undefined) return '';
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// Risk bands, kept identical to policies/risk_assessment.rego and to
// RISK_BANDS in main.py. Three different scales were previously in play.
// pending_review -> "Pending review", for display; the class keeps the raw value.
function statusText(status) {
    const text = String(status || 'unknown').replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
}

function riskLevelForScore(score) {
    const value = Number(score) || 0;
    if (value >= 90) return 'critical';
    if (value >= 60) return 'high';
    if (value >= 30) return 'medium';
    return 'low';
}

function escUrl(value) {
    // For href/src. Escaping alone does not make a URL safe: `javascript:` and
    // `data:` survive it intact. These URLs arrive in CI webhook payloads, so
    // only absolute http(s) links and the inert '#' are allowed through.
    const raw = String(value === null || value === undefined ? '' : value).trim();
    if (raw === '#' || raw === '') return '#';
    if (/^https?:\/\//i.test(raw)) return esc(raw);
    return '#';
}

function escJs(value) {
    if (value === null || value === undefined) return '';
    // Escape for a single-quoted JS string, then for the surrounding attribute.
    return String(value)
        .replace(/\\/g, '\\\\')
        .replace(/'/g, "\\'")
        .replace(/"/g, '&quot;')
        .replace(/</g, '\\u003C')
        .replace(/>/g, '\\u003E')
        .replace(/&/g, '\\u0026')
        .replace(/\r?\n/g, '\\n');
}

// Most recently fetched change list, shared by the change detail view and the
// compliance note generator. Declared here so it is initialised before any
// function that reads it can run.
let loadedChangesData = [];
// Signed-in username, used to hide the Approve button from a change's own author.
let currentUsername = null;
let currentUserRole = null;

// Load changes from API
async function loadChanges() {
    debugLog('🔄 Starting loadChanges()');
    const startTime = performance.now();
    
    try {
        debugLog('📡 Fetching /api/changes...');
        const fetchStart = performance.now();
        // Filters are applied server-side; the dropdowns previously just
        // triggered a reload of the unfiltered list.
        const params = new URLSearchParams();
        const env = document.getElementById('filter-env')?.value || '';
        const st  = document.getElementById('filter-status')?.value || '';
        if (env) params.set('environment', env);
        if (st) params.set('status_filter', st);
        const qs = params.toString();

        const response = await fetch(`/api/changes${qs ? '?' + qs : ''}`, { credentials: 'include' });
        const fetchDuration = performance.now() - fetchStart;
        debugLog(`📡 Fetch completed in ${fetchDuration.toFixed(2)}ms`, { status: response.status });
        if (!response.ok) {
            if (response.status === 401) {
                // Not authenticated, reload to show login
                window.location.reload();
                return;
            }
            throw new Error(`HTTP ${response.status}`);
        }
        
        debugLog('📦 Parsing JSON response...');
        const parseStart = performance.now();
        const changes = await response.json();
        const parseDuration = performance.now() - parseStart;
        debugLog(`📦 JSON parsed in ${parseDuration.toFixed(2)}ms`, { count: changes.length });

        // Keep the shared cache current so the compliance generator no longer
        // depends on the Settings tab having been opened first.
        loadedChangesData = changes;
        loadSecuritySummaries();
        loadDriftSummaries();

        debugLog('🎨 Rendering changes...');
        const renderStart = performance.now();
        updateStats(changes);
        renderChangesList();
        const renderDuration = performance.now() - renderStart;
        debugLog(`🎨 Rendering completed in ${renderDuration.toFixed(2)}ms`);
        
        const totalDuration = performance.now() - startTime;
        debugLog(`✅ Total loadChanges() time: ${totalDuration.toFixed(2)}ms`);
    } catch (error) {
        console.error('❌ Failed to load changes:', error);
        document.getElementById('changes-list').innerHTML = 
            '<div class="error">Failed to load changes</div>';
    }
}

// Release Changes are created by the GitLab release sync (plugins/gitlab_cicd/release_sync.py).
function isReleaseChange(change) {
    return change && change.payload && change.payload.source === 'gitlab-release-sync';
}

const PIPELINE_STATUS_COLOR = { pending: '#d97706', running: '#0891b2', success: '#16a34a', failed: '#dc2626', canceled: '#64748b', skipped: '#64748b', manual: '#7c3aed' };

function pipelineBadge(pipeline) {
    if (!pipeline) return '<span style="color:var(--text-muted);">no pipeline</span>';
    const color = PIPELINE_STATUS_COLOR[pipeline.status] || '#64748b';
    return `<a href="${escUrl(pipeline.web_url)}" target="_blank" onclick="event.stopPropagation()" style="color:${color}; font-weight:600;">pipeline ${esc(pipeline.status)}</a>`;
}

// Warnings that matter to an approver.
function releaseWarnings(p) {
    const warnings = [];
    if (p.branch_exists === false) warnings.push('Branch no longer exists in GitLab');
    return warnings.map(w => `<div style="color:#d97706; font-size:0.8rem;">${w}</div>`).join('');
}

function releaseDetailsHtml(change) {
    const p = change.payload;
    const mrs = (p.merge_requests || []).map(mr => `
        <li>
            <a href="${escUrl(mr.web_url)}" target="_blank" style="color:var(--primary);">!${esc(mr.iid)}</a>
            ${esc(mr.title)}
            <span style="color:var(--text-muted); font-family:monospace; font-size:0.8rem;">${esc(mr.source_branch)} → ${esc(mr.target_branch)}</span>
        </li>`).join('');
    return `
        <div class="release-info" style="margin:12px 0; padding:12px; border:1px solid var(--border); border-radius:8px;">
            <div><strong>Release branch:</strong>
                <a href="${escUrl(p.branch_url)}" target="_blank" style="font-family:monospace; color:var(--primary);">${esc(p.branch)}</a>
                <span style="color:var(--text-muted);">in ${esc(p.project_path)}</span>
            </div>
            <div style="font-size:0.85rem; margin-top:4px;"><strong>Head:</strong>
                <code>${esc((p.head_sha || '').slice(0, 8))}</code> ${esc(p.head_title || '')}
                <span style="color:var(--text-muted);">${p.head_committed_at ? utcDate(p.head_committed_at).toLocaleString() : ''}</span>
            </div>
            <div style="font-size:0.85rem; margin-top:4px;"><strong>Latest pipeline:</strong> ${pipelineBadge(p.latest_pipeline)}</div>
            <div style="font-size:0.85rem; margin-top:4px;"><strong>Open merge requests:</strong>
                ${mrs ? `<ul style="margin:4px 0 0 18px;">${mrs}</ul>` : '<span style="color:var(--text-muted);">none</span>'}
            </div>
            ${releaseWarnings(p)}
        </div>`;
}

// Reload the lists when a release sync finished elsewhere: the poller, or one a
// GitLab webhook started when an MR was opened or a release branch was pushed.
const RELEASE_SYNC_WATCH_MS = 15000;
let lastReleaseSyncAt;  // undefined until the first check

function watchReleaseSync() {
    const check = async () => {
        if (document.hidden) return;
        try {
            const response = await fetch('/api/plugins/gitlab_cicd/release-sync', { credentials: 'include' });
            if (!response.ok) return;
            const last = (await response.json()).last || null;
            // A sync started by a webhook or the MR watch covers one project: merge it in.
            if (last && last.trigger === 'webhook' && lastReleaseSync) {
                const names = new Set([...(last.projects || []), ...(last.errors || [])].map(p => p.project));
                lastReleaseSync = {
                    ...last,
                    projects: [...(lastReleaseSync.projects || []).filter(p => !names.has(p.project)), ...(last.projects || [])],
                    errors: [...(lastReleaseSync.errors || []).filter(e => !names.has(e.project)), ...(last.errors || [])],
                };
            } else if (last) {
                lastReleaseSync = last;
            }
            const syncedAt = (last || {}).synced_at || null;
            if (lastReleaseSyncAt === undefined) renderChangesList();
            const changed = lastReleaseSyncAt !== undefined && syncedAt !== lastReleaseSyncAt;
            lastReleaseSyncAt = syncedAt;
            if (!changed) return;
            if (document.getElementById('changes-section')?.style.display !== 'none') loadChanges();
            if (document.getElementById('mr-tracking-section')?.style.display !== 'none') loadMRTracking();
        } catch (e) { /* offline or signed out: try again next tick */ }
    };
    check();
    setInterval(check, RELEASE_SYNC_WATCH_MS);
}

async function syncReleases(button) {
    const original = button ? button.textContent : '';
    if (button) { button.disabled = true; button.textContent = 'Syncing…'; }
    try {
        const response = await fetch('/api/plugins/gitlab_cicd/release-sync', { method: 'POST', credentials: 'include' });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            alert(`Release sync failed: ${result.detail || 'HTTP ' + response.status}`);
        } else {
            lastReleaseSync = result;
        }
        if (response.ok && result.errors && result.errors.length) {
            alert('Release sync finished with errors:\n' + result.errors.map(e => `${e.project}: ${e.error}`).join('\n'));
        }
    } catch (e) {
        alert(`Release sync failed: ${e.message}`);
    } finally {
        if (button) { button.disabled = false; button.textContent = original; }
        loadChanges();
        if (document.getElementById('mr-tracking-section')?.style.display !== 'none') loadMRTracking();
    }
}

// --- Risk: the score is a button that explains itself -------------------------

function riskBadge(change) {
    const level = riskLevelForScore(change.risk_score);
    return `<button type="button" class="change-risk risk-${level}" style="cursor:pointer; font:inherit;"
        title="Why this score?" onclick="event.stopPropagation(); openRiskModal('${escJs(change.id)}')">Risk: ${esc(change.risk_score)} (${esc(level)})</button>`;
}

async function openRiskModal(changeId) {
    const modal = document.getElementById('risk-modal');
    const body = document.getElementById('risk-modal-body');
    document.getElementById('risk-modal-title').textContent = `Risk: ${changeId}`;
    body.innerHTML = '<p class="text-muted">Assessing…</p>';
    modal.style.display = 'flex';

    let r;
    try {
        const response = await fetch(`/api/changes/${encodeURIComponent(changeId)}/risk`);
        r = await response.json();
        if (!response.ok) throw new Error(r.detail || `HTTP ${response.status}`);
    } catch (e) {
        body.innerHTML = `<p style="color:#dc2626;">Could not load the risk assessment: ${esc(e.message)}</p>`;
        return;
    }
    const levelColor = { low: '#16a34a', medium: '#d97706', high: '#f97316', critical: '#dc2626' };
    const max = Math.max(100, r.risk_score);
    const scale = (r.bands || []).slice().reverse().map(b =>
        `<div style="flex:${((b.to === null ? max : b.to + 1) - b.from)}; background:${levelColor[b.level]}33; border-top:3px solid ${levelColor[b.level]}; padding:2px 4px; font-size:0.7rem;">${esc(b.level)} ${esc(b.from)}${b.to === null ? '+' : '–' + esc(b.to)}</div>`).join('');
    const marker = `<div style="position:relative; height:14px;"><div style="position:absolute; left:calc(${Math.min(r.risk_score, max) / max * 100}% - 6px); font-size:0.8rem;">▲</div></div>`;

    if (!r.assessed) {
        body.innerHTML = `
            <p style="font-size:1.4rem; margin:0;"><strong style="color:${levelColor[r.risk_level]};">${esc(r.risk_score)}</strong> (${esc(r.risk_level)})</p>
            <p style="color:#d97706;">Not assessed: ${esc(r.reason)}</p>
            <p class="text-muted">This is the stored score, not a current evaluation of ${esc(r.policy)}.</p>`;
        return;
    }
    const components = r.components.map(c => `
        <tr style="border-bottom:1px solid var(--border); ${c.points ? '' : 'color:var(--text-muted);'}">
            <td style="padding:6px; white-space:nowrap;"><strong>${esc(c.label)}</strong></td>
            <td style="padding:6px; text-align:right; white-space:nowrap; font-weight:600; color:${c.points ? levelColor[r.risk_level] : 'inherit'};">${c.points ? '+' + esc(c.points) : '0'}</td>
            <td style="padding:6px;">${esc(c.reason)}</td>
        </tr>`).join('');
    body.innerHTML = `
        <p style="font-size:1.4rem; margin:0 0 8px;"><strong style="color:${levelColor[r.risk_level]};">${esc(r.risk_score)}</strong> = ${r.components.filter(c => c.points).map(c => esc(c.points)).join(' + ') || '0'} → <strong>${esc(r.risk_level)}</strong></p>
        <div style="display:flex; border-radius:4px; overflow:hidden;">${scale}</div>
        ${marker}
        <h3 style="margin:16px 0 6px;">How the score is made</h3>
        <table style="width:100%; border-collapse:collapse; font-size:0.85rem;"><tbody>${components}</tbody></table>
        ${r.recommendations.length ? `<h3 style="margin:16px 0 6px;">Recommendations</h3><ul style="margin:0 0 0 18px;">${r.recommendations.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}
        <p class="text-muted" style="font-size:0.8rem; margin-top:16px;">Assessed just now by the policy engine (${esc(r.policy)}, package diffplane.risk). Inputs: environment <code>${esc(r.input.environment)}</code>, ${esc((r.input.resources_affected || []).length)} resource(s) listed, plan summary ${esc(['add', 'change', 'destroy', 'replace'].map(k => `${k} ${(r.input.plan_summary[k] || []).length}`).join(', '))}.</p>`;
    loadChanges();  // the stored score may have been refreshed
}

function closeRiskModal() {
    document.getElementById('risk-modal').style.display = 'none';
}

// Short names for deploy targets (services.targets.LABELS).
const TARGET_LABELS = { production: 'PRODUCTION', staging: 'STAGING', development: 'DEV', dev: 'DEV' };
function targetLabel(env) {
    return TARGET_LABELS[env] || String(env || '').toUpperCase();
}

// The API's timestamps are UTC without a zone suffix; read them as UTC.
function utcDate(value) {
    if (value instanceof Date || typeof value === 'number') return new Date(value);
    const text = String(value || '');
    return new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(text) ? text : text + 'Z');
}

// Display changes in the list (the API orders them: unapproved first, newest-opened first)
// Last release sync result (GET/POST /api/plugins/gitlab_cicd/release-sync).
let lastReleaseSync = null;
// Per viewer: {repo: open?} for sections opened or closed by hand.
const REPO_GROUPS_KEY = 'diffplane.repoGroups';

function changeRepo(change) {
    return isReleaseChange(change) ? change.payload.project_path : (change.repository || 'Unknown repository');
}

function repoGroupState() {
    try { return JSON.parse(localStorage.getItem(REPO_GROUPS_KEY) || '{}'); } catch (e) { return {}; }
}

function toggleRepoGroup(details) {
    const state = repoGroupState();
    if (details.open === (details.dataset.defaultOpen === '1')) delete state[details.dataset.repo];
    else state[details.dataset.repo] = details.open;
    try { localStorage.setItem(REPO_GROUPS_KEY, JSON.stringify(state)); } catch (e) { /* per-viewer nicety */ }
}

// The repo's open MRs, by target branch, shown when hovering its name.
function repoMrsPopover(changes) {
    const byTarget = new Map();
    for (const c of changes.filter(isReleaseChange)) {
        for (const mr of c.payload.merge_requests || []) {
            const key = mr.target_branch || c.payload.branch;
            if (!byTarget.has(key)) byTarget.set(key, new Map());
            byTarget.get(key).set(mr.iid, mr);  // an MR between two release branches is listed once
        }
    }
    if (!byTarget.size) return '<div class="repo-mrs-empty">No open merge requests</div>';
    return [...byTarget.entries()].sort().map(([target, mrs]) => `
        <div class="repo-mrs-target">→ <code>${esc(target)}</code></div>
        <ul>${[...mrs.values()].map(mr => `
            <li><a href="${escUrl(mr.web_url)}" target="_blank" onclick="event.stopPropagation()">!${esc(mr.iid)}</a>
                ${esc(mr.title)}
                <span class="repo-mrs-meta">${esc(mr.source_branch)}${mr.author ? ' · ' + esc(mr.author) : ''}</span></li>`).join('')}
        </ul>`).join('');
}

function repoGroupHtml(repo, changes, syncInfo, syncError) {
    const releases = changes.filter(isReleaseChange);
    const mrCount = new Set(releases.flatMap(c => (c.payload.merge_requests || []).map(mr => mr.iid))).size;
    const webUrl = releases[0]?.payload.branch_url?.replace(/\/-\/tree\/.*$/, '');
    const syncedAt = (lastReleaseSync || {}).synced_at;
    const status = syncError
        ? `<span class="repo-sync repo-sync-error" title="${esc(syncError)}">sync failed</span>`
        : syncInfo ? `<span class="repo-sync" title="${esc(`${syncInfo.release_branches} release branch(es), ${syncInfo.merge_requests} open MR(s), ${syncInfo.pipelines} pipeline(s)`)}">synced ${syncedAt ? esc(utcDate(syncedAt).toLocaleTimeString()) : ''}</span>`
        : '';
    const counts = releases.length
        ? `${releases.length} release branch${releases.length === 1 ? '' : 'es'} · ${mrCount} open MR${mrCount === 1 ? '' : 's'}`
        : syncInfo ? 'no release branches' : `${changes.length} change${changes.length === 1 ? '' : 's'}`;
    // Repos the release sync follows start open; the rest start closed.
    const defaultOpen = releases.length > 0 || !!syncInfo || !!syncError;
    const saved = repoGroupState()[repo];
    const open = saved === undefined ? defaultOpen : saved;
    return `
        <details class="repo-group" data-repo="${esc(repo)}" data-default-open="${defaultOpen ? 1 : 0}" ${open ? 'open' : ''} ontoggle="toggleRepoGroup(this)">
            <summary class="repo-group-header">
                <span class="repo-name-wrap" tabindex="0">
                    <span class="repo-name">${esc(repo)}</span>
                    ${releases.length || syncInfo ? `<div class="repo-mrs" role="tooltip" onclick="event.preventDefault()">
                        <div class="repo-mrs-title">${webUrl ? `<a href="${escUrl(webUrl + '/-/merge_requests')}" target="_blank" onclick="event.stopPropagation()">Open merge requests</a>` : 'Open merge requests'}</div>
                        ${repoMrsPopover(changes)}
                    </div>` : ''}
                </span>
                <span class="repo-counts">${counts}</span>
                ${status}
            </summary>
            ${changes.map(change => `
        <div class="change-item" onclick="showChangeDetails('${escJs(change.id)}')" style="cursor: pointer;">
            <div class="change-header">
                <span class="change-id">${esc(change.id)}</span>
                <span class="change-status status-${esc(change.status)}">${esc(statusText(change.status))}</span>
            </div>
            ${isReleaseChange(change) ? `
                <div class="change-title"><span style="font-family:monospace;">${esc(change.payload.branch)}</span>
                    <span style="color:var(--text-muted); font-weight:normal;">· ${esc(change.payload.project_path)}</span></div>
            ` : `<div class="change-title">${esc(change.repository || 'Unknown repository')}</div>`}
            <div class="change-meta">
                <span class="change-env">${(change.payload && Array.isArray(change.payload.targets) && change.payload.targets.length > 1)
                    ? change.payload.targets.map(t => esc(targetLabel(t))).join(' → ')
                    : esc(change.environment || 'unknown')}</span>
                ${riskBadge(change)}
                ${securityBadge(change.id)}
                ${driftBadge(change)}
                ${isReleaseChange(change) ? `
                    <span>${(change.payload.merge_requests || []).length} open MR(s)</span>
                    ${pipelineBadge(change.payload.latest_pipeline)}
                ` : ''}
                <span style="color:var(--color-text-muted);">${!change.opened_at ? 'no merge requests'
                    : `opened ${esc(utcDate(change.opened_at).toLocaleString())}`}</span>
            </div>
            ${isReleaseChange(change) ? releaseWarnings(change.payload) : ''}
        </div>
    `).join('')}
        </details>`;
}

// Hovering a repo name: put its MR list just under the name, inside the window.
function positionRepoPopover(event) {
    const wrap = event.target.closest && event.target.closest('.repo-name-wrap');
    const pop = wrap && wrap.querySelector('.repo-mrs');
    if (!pop) return;
    const r = wrap.getBoundingClientRect();
    const width = Math.min(560, window.innerWidth * 0.9);
    pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - width - 8)) + 'px';
    const below = r.bottom;  // no gap: the pointer must not leave the name on its way in
    pop.style.top = (below + 200 < window.innerHeight ? below : Math.max(8, r.top - Math.min(window.innerHeight * 0.6, 400))) + 'px';
}
document.addEventListener('mouseover', positionRepoPopover);
document.addEventListener('focusin', positionRepoPopover);

function displayChanges(changes) {
    const container = document.getElementById('changes-list');
    if (!container) return;
    
    if (changes.length === 0) {
        container.innerHTML = `<div class="no-data">${activeStatFilter === 'total' ? 'No changes found' : 'No changes in this group'}</div>`;
        document.getElementById('changes-count').textContent = '0';
        return;
    }
    
    // One section per repository: release Changes by GitLab project, others by repository.
    const groups = new Map();
    for (const change of changes) {
        const repo = changeRepo(change);
        if (!groups.has(repo)) groups.set(repo, []);
        groups.get(repo).push(change);
    }
    // Repos the last release sync covered show up even without release branches.
    const synced = new Map(((lastReleaseSync || {}).projects || []).map(p => [p.project, p]));
    const failed = new Map(((lastReleaseSync || {}).errors || []).map(e => [e.project, e.error]));
    if (activeStatFilter === 'total') {
        for (const repo of [...synced.keys(), ...failed.keys()]) if (!groups.has(repo)) groups.set(repo, []);
    }
    const order = [...groups.keys()].sort((a, b) =>
        (synced.has(b) || failed.has(b)) - (synced.has(a) || failed.has(a)) || a.localeCompare(b));
    container.innerHTML = order.map(repo => repoGroupHtml(repo, groups.get(repo), synced.get(repo), failed.get(repo))).join('');
    document.getElementById('changes-count').textContent = changes.length;
}

// What each dashboard card counts; clicking a card lists those changes below.
const STAT_FILTERS = {
    total: { label: 'All', test: () => true },
    production: { label: 'Production', test: c => c.environment === 'production' },
    // Bands as core.security.RISK_BANDS: medium 30-59, high 60 and up (critical included).
    medium: { label: 'Medium risk', test: c => c.risk_score >= 30 && c.risk_score < 60 },
    high: { label: 'High risk', test: c => c.risk_score >= 60 },
    // Anything not approved cannot be deployed: the approval policy blocks it.
    blocked: { label: 'Policy blocked', test: c => c.status !== 'approved' },
    // tfdriftcheck plugin: drift changes and changes of a drifted workspace.
    drift: { label: 'Drift', test: c => !!driftOf(c) },
};
const STAT_IDS = { total: 'stat-total', production: 'stat-production', medium: 'stat-medium-risk', high: 'stat-high-risk', blocked: 'stat-blocked', drift: 'stat-drift' };
let activeStatFilter = 'total';

// Update statistics (always over all loaded changes, whatever the card filter)
function updateStats(changes) {
    Object.entries(STAT_IDS).forEach(([key, id]) => {
        document.getElementById(id).textContent = changes.filter(STAT_FILTERS[key].test).length;
    });
}

// Clicking the active card again, or Total, shows everything.
function applyStatFilter(key) {
    activeStatFilter = key === activeStatFilter ? 'total' : key;
    renderChangesList();
}

function renderChangesList() {
    const filter = STAT_FILTERS[activeStatFilter] || STAT_FILTERS.total;
    const shown = (loadedChangesData || []).filter(filter.test);
    displayChanges(shown);
    document.querySelectorAll('#stats-grid .stat-filter').forEach(card => {
        const on = card.dataset.stat === activeStatFilter && activeStatFilter !== 'total';
        card.classList.toggle('active', on);
        card.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const label = document.getElementById('changes-filter-label');
    if (activeStatFilter === 'total') {
        label.style.display = 'none';
    } else {
        label.innerHTML = `${esc(filter.label)} <button type="button" onclick="applyStatFilter('total')" title="Show all changes" aria-label="Show all changes">✕</button>`;
        label.style.display = '';
    }
}

// Filter changes
function filterChanges() {
    loadChanges();
}

// Deployment functions
let currentChangeId = null;
// The commit the open change is bound to (release branches); decisions are sent with
// it so the API can refuse one made on a commit that is no longer the branch head.
let currentChangeCommit = null;
let currentDeploymentId = null;

let currentDeployPlan = null;

function describeSettings(settings) {
    return Object.entries(settings || {})
        .filter(([, v]) => v !== null && v !== '' && !(typeof v === 'object' && Object.keys(v).length === 0))
        .map(([k, v]) => `<div><span style="color:var(--text-muted);">${esc(k)}:</span> <code>${esc(typeof v === 'object' ? JSON.stringify(v) : String(v))}</code></div>`)
        .join('');
}

let currentDeploySecurity = null;

function openDeploymentModal(changeId, environment = null) {
    currentChangeId = changeId;
    showDeploymentError('');
    currentDeployPlan = null;
    currentDeploySecurity = null;
    const securityDiv = document.getElementById('deployment-security');
    securityDiv.style.display = 'none';
    fetch(`/api/plugins/security_scan/changes/${encodeURIComponent(changeId)}`)
        .then(r => r.ok ? r.json() : null)
        .then(sec => {
            currentDeploySecurity = sec;
            const html = securityAdviceHtml(sec);
            securityDiv.innerHTML = html;
            securityDiv.style.display = html ? '' : 'none';
        })
        .catch(() => {});
    loadDatacenters(); // Load available datacenters
    // A repository with deploy settings is deployed as configured: show what will
    // run, at which commit, instead of the manual Ansible fields.
    const planDiv = document.getElementById('deployment-plan');
    const manual = document.getElementById('deployment-manual-fields');
    fetch(`/api/changes/${encodeURIComponent(changeId)}/deploy-plan`, { credentials: 'include' })
        .then(r => r.ok ? r.json() : null)
        .then(plan => {
            // A multi-target change deploys to the target chosen (its own plan).
            if (plan && environment) plan = (plan.targets || []).find(t => t.environment === environment) || plan;
            currentDeployPlan = plan;
            const configured = plan && plan.configured;
            // What runs is never chosen here: it is the repository's deploy settings or,
            // without them, the run the change declared (payload.deploy) and reviewers
            // approved. The old free-form fields stay hidden.
            manual.style.display = 'none';
            planDiv.style.display = plan ? '' : 'none';
            if (plan && !configured) {
                planDiv.innerHTML = plan.manual_error
                    ? `<div style="color:#dc2626;">${esc(plan.manual_error)}</div>`
                    : `<div style="padding:12px; border:1px solid var(--border); border-radius:8px; margin-bottom:12px;">
                           <div><strong>Executor:</strong> ansible <span style="color:var(--text-muted);">(declared on the change and approved with it)</span></div>
                           <div style="margin-top:6px; font-size:0.85rem;">${describeSettings(plan.manual_run)}</div>
                       </div>`;
            }
            if (configured) {
                // Repositories deployed per datacenter: one deployment per datacenter,
                // each running that datacenter's settings.
                const dcs = Object.keys(plan.datacenters || {});
                const dcPicker = dcs.length
                    ? `<div style="margin-top:6px;"><label for="deployment-plan-datacenter"><strong>Datacenter:</strong></label>
                           <select id="deployment-plan-datacenter" class="filter-select" style="margin-left:6px;">
                               ${dcs.map(dc => `<option value="${esc(dc)}">${esc(dc)}</option>`).join('')}
                           </select></div>`
                    : '';
                const settingsFor = dc => describeSettings(dc ? plan.datacenters[dc] : plan.settings);
                planDiv.innerHTML = plan.error
                    ? `<div style="color:#dc2626;">Deploy settings are invalid: ${esc(plan.error)}</div>`
                    : `<div style="padding:12px; border:1px solid var(--border); border-radius:8px; margin-bottom:12px;">
                           <div><strong>Executor:</strong> ${esc(executorLabel(plan.executor))} <span style="color:var(--text-muted);">(settings: ${esc(plan.from.join(' + '))})</span></div>
                           <div><strong>Commit:</strong> <code>${esc((plan.commit_sha || 'none').slice(0, 12))}</code></div>
                           ${dcPicker}
                           <div id="deployment-plan-settings" style="margin-top:6px; font-size:0.85rem;">${settingsFor(dcs[0])}</div>
                       </div>`;
                const picker = document.getElementById('deployment-plan-datacenter');
                if (picker) picker.onchange = () => {
                    showDeploymentError('');
                    document.getElementById('deployment-plan-settings').innerHTML = settingsFor(picker.value);
                };
            }
        })
        .catch(() => {});
    // A change can only deploy to the environment it was approved for (or the
    // target chosen), so lock the selector to it rather than let the server reject
    // a mismatch.
    const envSelect = document.getElementById('deployment-environment');
    const lockTo = env => {
        if (!envSelect || !env) return;
        if (![...envSelect.options].some(o => o.value === env)) envSelect.add(new Option(targetLabel(env), env));
        envSelect.value = env;
        envSelect.disabled = true;
    };
    if (environment) {
        lockTo(environment);
    } else {
        fetch(`/api/changes/${changeId}`, { credentials: 'include' })
            .then(r => r.ok ? r.json() : null)
            .then(change => change && lockTo(change.environment))
            .catch(() => {});
    }
    const modal = document.getElementById('deployment-modal');
    if (modal) {
        modal.style.display = 'flex';
    }
}

function closeDeploymentModal() {
    const modal = document.getElementById('deployment-modal');
    if (modal) {
        modal.style.display = 'none';
    }
    currentChangeId = null;
}

async function submitDeployment() {
    if (!currentChangeId) {
        alert('No change selected');
        return;
    }
    
    const environment = document.getElementById('deployment-environment').value;
    if (currentDeploySecurity && currentDeploySecurity.advise_against_deploy
        && !confirm(`Security advises against deploying this commit:\n\n- ${(currentDeploySecurity.reasons || []).join('\n- ')}\n\nDeploy anyway?`)) {
        return;
    }
    // Everything else comes from the repository's deploy settings, or from the run
    // the change declared; the server refuses anything chosen here.
    if (currentDeployPlan) {
        const picker = document.getElementById('deployment-plan-datacenter');
        return startDeployment(picker ? { environment, datacenter: picker.value } : { environment });
    }
    const playbook = document.getElementById('deployment-playbook').value;
    const inventory = document.getElementById('deployment-inventory').value;
    const datacenter = document.getElementById('deployment-datacenter').value;
    const targetNodeId = document.getElementById('deployment-target-node').value;
    const extraVarsText = document.getElementById('deployment-extra-vars').value;
    
    let extraVars = {};
    if (extraVarsText.trim()) {
        try {
            extraVars = JSON.parse(extraVarsText);
        } catch (e) {
            alert('Invalid JSON in extra variables');
            return;
        }
    }
    
    return startDeployment({
        playbook_name: playbook,
        environment: environment,
        inventory: inventory || null,
        datacenter: datacenter || null,
        target_node_id: targetNodeId || null,
        extra_vars: Object.keys(extraVars).length > 0 ? extraVars : null
    });
}

function showDeploymentError(message) {
    const box = document.getElementById('deployment-error');
    if (!box) { alert(message); return; }
    box.textContent = message;
    box.style.display = message ? '' : 'none';
}

async function startDeployment(payload) {
    showDeploymentError('');
    try {
        const response = await fetch(`/api/changes/${currentChangeId}/deploy`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify(payload)
        });
        
        if (!response.ok) {
            // Refusals (window closed, already deployed, not approved, ...) stay in the
            // dialog, so another datacenter can be chosen.
            const text = await response.text();
            let detail = text;
            try { detail = JSON.parse(text).detail || text; } catch (e) {}
            throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
        }

        const deployment = await response.json();
        const changeId = currentChangeId;
        closeDeploymentModal();
        // The log follows the deployment until it finishes.
        openDeploymentLogsModal(deployment.deployment_id);
        if (changeId) showChangeDetails(changeId);
    } catch (error) {
        showDeploymentError(`Not deployed: ${error.message}`);
    }
}

// Executors as people know them: "terraform" is the OpenTofu executor's key, kept for
// existing settings and URLs.
function executorLabel(key) {
    return { terraform: 'OpenTofu', ansible: 'Ansible', task: 'Taskfile', argocd: 'Argo CD' }[key] || key || '';
}

// Where a deployment ran and who asked for it: the executor, the datacenter, the
// commit, and for a GitLab CI request the pipeline and job (linked) and GitLab user.
function deploymentMeta(dep) {
    const parts = [];
    const executor = executorLabel(dep.executor);
    if (executor) parts.push(`<span><strong>Executor:</strong> ${esc(executor)}${dep.playbook_name ? ` (${esc(dep.playbook_name)})` : ''}</span>`);
    parts.push(`<span><strong>Where:</strong> ${esc(targetLabel(dep.environment))}${dep.datacenter ? ` / ${esc(dep.datacenter)}` : ''}</span>`);
    const node = dep.target_node_id || (dep.executor_config && dep.executor_config.settings &&
        (dep.executor_config.settings.target_node_id || dep.executor_config.settings.executor_id));
    if (node) parts.push(`<span><strong>On:</strong> <code>${esc(node)}</code></span>`);
    if (dep.commit_sha) parts.push(`<span><strong>Commit:</strong> <code>${esc(dep.commit_sha.slice(0, 8))}</code></span>`);
    const o = dep.origin;
    if (o && o.platform === 'gitlab-ci') {
        const job = /^https?:\/\//.test(o.job_url || '')
            ? `<a href="${esc(o.job_url)}" target="_blank" rel="noopener">job ${esc(o.job_id)}</a>` : `job ${esc(o.job_id)}`;
        parts.push(`<span><strong>Requested by:</strong> GitLab CI, ${esc(o.project_path)} pipeline ${esc(o.pipeline_id)}, ${job}` +
                   `${o.user_login ? `, started by ${esc(o.user_login)}` : ''} on <code>${esc(o.ref)}</code></span>`);
    } else {
        parts.push(`<span><strong>Requested by:</strong> ${esc(dep.triggered_by)}</span>`);
    }
    parts.push(`<span><strong>Queued:</strong> ${utcDate(dep.triggered_at).toLocaleString()}</span>`);
    if (dep.completed_at) parts.push(`<span><strong>Finished:</strong> ${utcDate(dep.completed_at).toLocaleString()}</span>`);
    if (dep.error_message) parts.push(`<span style="color:#dc2626;"><strong>Error:</strong> ${esc(dep.error_message)}</span>`);
    return parts.join('');
}

// Set while the open log is of a pending or running deployment: when it ends, the
// change panel (which still says pending) is reloaded.
let deploymentLogWasActive = false;

function openDeploymentLogsModal(deploymentId) {
    currentDeploymentId = deploymentId;
    deploymentLogWasActive = false;
    const modal = document.getElementById('deployment-logs-modal');
    if (modal) {
        modal.style.display = 'flex';
    }
    refreshDeploymentLogs();
}

function closeDeploymentLogsModal() {
    const modal = document.getElementById('deployment-logs-modal');
    if (modal) {
        modal.style.display = 'none';
    }
    currentDeploymentId = null;
}

async function refreshDeploymentLogs() {
    if (!currentDeploymentId) return;
    
    try {
        // Fetch deployment status
        const statusResponse = await fetch(`/api/deployments/${currentDeploymentId}`, { credentials: 'include' });
        if (!statusResponse.ok) throw new Error('Failed to fetch deployment status');
        const deployment = await statusResponse.json();
        
        const details = document.getElementById('deployment-log-details');
        if (details) details.innerHTML = `<div class="deployment-meta">${deploymentMeta(deployment)}</div>`;
        showDeploymentRecord(deployment);

        // Update status badge
        const statusBadge = document.getElementById('deployment-log-status');
        if (statusBadge) {
            statusBadge.textContent = deployment.status;
            statusBadge.className = `status-badge status-${deployment.status}`;
        }
        
        // Fetch logs
        const logsResponse = await fetch(`/api/deployments/${currentDeploymentId}/logs`, { credentials: 'include' });
        if (!logsResponse.ok) throw new Error('Failed to fetch logs');
        const logsData = await logsResponse.json();
        
        // Update logs content
        const logsContent = document.getElementById('deployment-logs-content');
        if (logsContent) {
            logsContent.textContent = logsData.logs || 'No logs available yet...';
        }
        
        // Auto-refresh if still running
        if (deployment.status === 'pending' || deployment.status === 'running') {
            deploymentLogWasActive = true;
            setTimeout(refreshDeploymentLogs, 2000);
        } else if (deploymentLogWasActive) {
            deploymentLogWasActive = false;
            const panel = document.getElementById('change-details');
            if (panel && deployment.change_id && panel.dataset.changeId === deployment.change_id) {
                showChangeDetails(deployment.change_id);
            }
        }
    } catch (error) {
        console.error('Error refreshing logs:', error);
        const logsContent = document.getElementById('deployment-logs-content');
        if (logsContent) {
            logsContent.textContent = `Error loading logs: ${error.message}`;
        }
    }
}

// The ledger record of a finished deployment: whether it verifies, and downloads.
let deploymentRecordShown = null;
async function showDeploymentRecord(deployment) {
    const box = document.getElementById('deployment-log-record');
    if (!box) return;
    const finished = ['succeeded', 'failed', 'timeout'].includes(deployment.status);
    if (!finished) { box.style.display = 'none'; deploymentRecordShown = null; return; }
    if (deploymentRecordShown === deployment.deployment_id) return;
    const id = encodeURIComponent(deployment.deployment_id);
    try {
        const res = await fetch(`/api/deployments/${id}/record`, { credentials: 'include' });
        box.style.display = '';
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            box.innerHTML = `<span style="color:var(--text-muted);"><strong>Ledger record:</strong> ${esc(err.detail || `HTTP ${res.status}`)}</span>`;
            return;
        }
        const r = await res.json();
        const v = r.verification || {};
        const mark = v.valid
            ? `<span style="color:#16a34a;font-weight:600;">✓ verified${v.signature_valid ? ', signed' : ''}</span>`
            : `<span style="color:#dc2626;font-weight:600;">✗ does not verify: ${esc((v.problems || []).join('; '))}</span>`;
        const drift = (v.live_differences || []).length
            ? `<div style="color:#d97706;">Changed since sealing: ${esc(v.live_differences.join('; '))}</div>` : '';
        box.innerHTML = `<strong>Ledger record #${esc(r.record_id)}</strong> ${mark}
            <code style="font-size:0.75rem;margin-left:6px;" title="Record hash">${esc(r.record_hash.slice(0, 16))}…</code>
            <a class="btn-secondary btn-sm" style="margin-left:8px;" href="/api/deployments/${id}/record.pdf">PDF</a>
            <a class="btn-secondary btn-sm" href="/api/deployments/${id}/record.json" title="The record exactly as signed">JSON</a>${drift}`;
        deploymentRecordShown = deployment.deployment_id;
    } catch (e) {
        box.style.display = '';
        box.innerHTML = `<span style="color:#dc2626;">Could not load the ledger record: ${esc(e.message)}</span>`;
    }
}

// --- Deployment ledger (Audit Log page) ---
function ledgerQuery() {
    const p = new URLSearchParams();
    const start = document.getElementById('ledger-start')?.value;
    const end = document.getElementById('ledger-end')?.value;
    const env = document.getElementById('ledger-environment')?.value.trim();
    if (start) p.set('start', start);
    if (end) p.set('end', end);
    if (env) p.set('environment', env);
    return p;
}

async function loadDeploymentLedger() {
    const list = document.getElementById('ledger-list');
    if (!list) return;
    list.innerHTML = '<p style="color:var(--text-muted)">Loading...</p>';
    try {
        const p = ledgerQuery();
        p.set('limit', '200');
        const res = await fetch(`/api/deployment-records?${p}`, { credentials: 'include' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!data.records.length) { list.innerHTML = '<p style="color:var(--text-muted)">No deployment records in the period.</p>'; return; }
        list.innerHTML = `<p style="font-size:0.8rem;color:var(--text-muted);">${esc(data.total)} record(s)${data.total > data.records.length ? `, newest ${data.records.length} shown` : ''}.</p>
            <table style="width:100%;border-collapse:collapse;font-size:0.82rem;"><thead><tr style="text-align:left;border-bottom:1px solid var(--border);">
            <th>Finished</th><th>Deployment</th><th>Where</th><th>Change</th><th>Commit</th><th>Approved by</th><th>Result</th><th></th></tr></thead><tbody>
            ${data.records.map(r => `<tr style="border-bottom:1px solid var(--border);">
                <td>${r.completed_at ? utcDate(r.completed_at).toLocaleString() : '—'}</td>
                <td><a href="#" onclick="openDeploymentLogsModal('${escJs(r.deployment_id)}');return false;">${esc(r.deployment_id)}</a></td>
                <td>${esc(targetLabel(r.environment))}</td><td>${esc(r.change_id)}</td>
                <td><code>${esc((r.commit_sha || '').slice(0, 8))}</code></td>
                <td>${esc((r.approvers || []).join(', ') || '—')}</td>
                <td><span class="status-badge status-${esc(r.status)}">${esc(r.status)}</span></td>
                <td><a class="btn-secondary btn-sm" href="/api/deployments/${encodeURIComponent(r.deployment_id)}/record.pdf">PDF</a></td>
            </tr>`).join('')}</tbody></table>`;
    } catch (e) {
        list.innerHTML = `<p style="color:#dc2626">Could not load the deployment ledger: ${esc(e.message)}</p>`;
    }
}

async function verifyDeploymentLedger() {
    const box = document.getElementById('ledger-result');
    if (!box) return;
    box.style.display = '';
    box.innerHTML = '<p style="color:var(--text-muted)">Verifying every record...</p>';
    try {
        const p = ledgerQuery();
        p.delete('environment');
        const res = await fetch(`/api/deployment-records/verify?${p}`, { credentials: 'include' });
        if (!res.ok) throw new Error(res.status === 403 ? 'Only admins can verify the deployment ledger.' : `HTTP ${res.status}`);
        const v = await res.json();
        const color = v.valid ? '#16a34a' : '#dc2626';
        const problems = [
            ...v.invalid_records.flatMap(r => r.problems.map(x => `record #${r.record_id} (${r.deployment_id}): ${x}`)),
            ...v.audit_problems,
            ...v.missing_records.map(d => `${d}: finished, but has no record`),
        ];
        box.innerHTML = `<div style="border:1px solid ${color};border-left-width:4px;border-radius:8px;padding:12px 14px;margin-bottom:14px;font-size:0.85rem;">
            <div style="font-weight:700;color:${color};margin-bottom:6px;">${v.valid ? '✓ The deployment ledger is intact' : '✗ The deployment ledger does not verify'}</div>
            <div>${esc(v.checked)} record(s) in the chain checked; ${esc(v.in_period)} in the period.</div>
            ${problems.length ? `<ul style="margin:6px 0 0 18px;">${problems.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : ''}
            ${v.live_differences ? `<div style="color:#d97706;margin-top:6px;">${esc(v.live_differences)} record(s) differ from the deployment as stored now; open one to see what changed.</div>` : ''}
        </div>`;
    } catch (e) {
        box.innerHTML = `<p style="color:#dc2626">Could not verify: ${esc(e.message)}</p>`;
    }
}

async function exportDeploymentLedger() {
    const box = document.getElementById('ledger-result');
    try {
        const res = await fetch(`/api/deployment-records/export.pdf?${ledgerQuery()}`, { credentials: 'include' });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(res.status === 403 ? 'Only admins can export the deployment ledger.' : (err.detail || `HTTP ${res.status}`));
        }
        const blob = await res.blob();
        const name = (res.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/);
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = name ? name[1] : 'deployment-ledger.pdf';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    } catch (e) {
        if (box) { box.style.display = ''; box.innerHTML = `<p style="color:#dc2626">Could not export: ${esc(e.message)}</p>`; }
    }
}

async function loadDeploymentsForChange(changeId) {
    try {
        const response = await fetch(`/api/changes/${changeId}/deployments`, { credentials: 'include' });
        if (!response.ok) return [];
        return await response.json();
    } catch (error) {
        console.error('Error loading deployments:', error);
        return [];
    }
}

// ============================================================
// Audit Log
// ============================================================

// A record's details and its place in the hash chain.
function auditRecordDetail(r) {
    const hash = (label, h) => `<div><span style="color:var(--text-muted);display:inline-block;width:92px;">${label}</span>` +
        `<code style="font-size:0.75rem;word-break:break-all;">${h ? esc(h) : '— (not chained)'}</code></div>`;
    const details = r.details && Object.keys(r.details).length
        ? `<pre style="margin:0 0 8px;font-size:0.75rem;white-space:pre-wrap;max-height:220px;overflow:auto;">${esc(JSON.stringify(r.details, null, 2))}</pre>` : '';
    return `${details}<div style="font-size:0.78rem;"><div style="color:var(--text-muted);">Record #${esc(r.id)}</div>` +
        `${hash('prev_hash', r.prev_hash)}${hash('record_hash', r.record_hash)}</div>`;
}

function toggleAuditRecord(row) {
    const detail = row.nextElementSibling;
    if (detail && detail.classList.contains('audit-detail')) {
        detail.style.display = detail.style.display === 'none' ? '' : 'none';
    }
}

// Sign the chain head now (they are also written every AUDIT_CHECKPOINT_INTERVAL_SECONDS),
// then verify, so the new checkpoint is checked at once.
async function checkpointAuditLog() {
    const box = document.getElementById('audit-verify-result');
    try {
        const res = await fetch('/api/audit-log/checkpoints', { method: 'POST', credentials: 'include' });
        if (!res.ok) throw new Error(res.status === 403 ? 'Only admins can write checkpoints.' : `HTTP ${res.status}`);
        await res.json();
        await verifyAuditLog();
    } catch (e) {
        if (box) { box.style.display = ''; box.innerHTML = `<p style="color:#dc2626">Could not write a checkpoint: ${esc(e.message)}</p>`; }
    }
}

// Recompute the whole chain and check the signed checkpoints (admins only).
async function verifyAuditLog() {
    const box = document.getElementById('audit-verify-result');
    if (!box) return;
    box.style.display = '';
    box.innerHTML = '<p style="color:var(--text-muted)">Verifying the hash chain and signed checkpoints...</p>';
    try {
        const res = await fetch('/api/audit-log/verify', { credentials: 'include' });
        if (!res.ok) throw new Error(res.status === 403 ? 'Only admins can verify the audit log.' : `HTTP ${res.status}`);
        const v = await res.json();
        const ok = v.valid;
        const color = ok ? '#16a34a' : '#dc2626';
        const row = (k, val) => `<div><span style="color:var(--text-muted);display:inline-block;width:190px;">${k}</span>${val}</div>`;
        box.innerHTML = `
            <div style="border:1px solid ${color};border-left-width:4px;border-radius:8px;padding:12px 14px;margin-bottom:14px;font-size:0.85rem;">
                <div style="font-weight:700;color:${color};margin-bottom:6px;">${ok ? '✓ The audit log is intact' : '✗ Tampering detected'}</div>
                ${ok ? '' : row('Reason', esc(v.reason || ''))}
                ${v.broken_at ? row('First bad record', '#' + esc(v.broken_at)) : ''}
                ${ok || v.records_total != null
                    ? row('Records chained', `${esc(v.records_chained ?? v.checked)} of ${esc(v.records_total ?? '?')}`)
                    : row('Records checked', `${esc(v.checked ?? 0)}, up to the first bad record`)}
                ${v.head_hash ? row('Chain head', `#${esc(v.head_id)} <code style="font-size:0.75rem;">${esc(v.head_hash)}</code>`) : ''}
                ${row('Signed checkpoints', `${esc(v.checkpoints_checked ?? 0)} verified (${esc(v.checkpoints_external ?? 0)} outside the database)`)}
                ${(v.checkpoint_problems || []).length ? row('Checkpoint problems', esc(v.checkpoint_problems.map(p => p.problem).join('; '))) : ''}
                ${v.warning ? `<div style="color:#d97706;margin-top:6px;">${esc(v.warning)}</div>` : ''}
            </div>`;
    } catch (e) {
        box.innerHTML = `<p style="color:#dc2626">Could not verify: ${esc(e.message)}</p>`;
    }
}
async function loadAuditLog() {
    const actor = document.getElementById('audit-filter-actor')?.value || '';
    const action = document.getElementById('audit-filter-action')?.value || '';
    const logStatus = document.getElementById('audit-filter-status')?.value || '';

    let url = '/api/audit-log?limit=100';
    if (actor) url += `&actor=${encodeURIComponent(actor)}`;
    if (action) url += `&action=${encodeURIComponent(action)}`;
    if (logStatus) url += `&log_status=${encodeURIComponent(logStatus)}`;

    const container = document.getElementById('audit-log-list');
    if (!container) return;
    container.innerHTML = '<p style="color:var(--text-muted)">Loading...</p>';
    try {
        const res = await fetch(url);
        const records = await res.json();
        if (!records.length) {
            container.innerHTML = '<p style="color:var(--text-muted)">No audit log entries found.</p>';
            return;
        }
        const statusColor = { success: '#16a34a', failed: '#dc2626', denied: '#d97706', error: '#dc2626' };
        container.innerHTML = `
            <table style="width:100%;border-collapse:collapse;font-size:0.82rem;">
                <thead>
                    <tr style="border-bottom:1px solid var(--border);">
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Timestamp</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Actor</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Action</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Resource</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Status</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">IP</th>
                    </tr>
                </thead>
                <tbody>
                    ${records.map(r => `
                    <tr class="audit-row" style="border-bottom:1px solid var(--border);cursor:pointer;" onclick="toggleAuditRecord(this)" title="Show details and hashes">
                        <td style="padding:8px 12px;color:var(--text-muted);">${utcDate(r.timestamp).toLocaleString()}</td>
                        <td style="padding:8px 12px;"><strong>${esc(r.actor)}</strong>${r.actor_role ? ` <span style="font-size:0.75rem;color:var(--text-muted);">(${esc(r.actor_role)})</span>` : ''}</td>
                        <td style="padding:8px 12px;font-family:monospace;">${esc(r.action)}</td>
                        <td style="padding:8px 12px;color:var(--text-muted);">${r.resource_type ? `${esc(r.resource_type)}:${esc(r.resource_id || '')}` : '—'}</td>
                        <td style="padding:8px 12px;"><span style="color:${statusColor[r.status] || '#64748b'};font-weight:600;">${esc(r.status)}</span></td>
                        <td style="padding:8px 12px;color:var(--text-muted);font-size:0.75rem;">${esc(r.remote_ip || '—')}</td>
                    </tr>
                    <tr class="audit-detail" style="display:none;border-bottom:1px solid var(--border);background:var(--surface-2, rgba(100,116,139,.06));">
                        <td colspan="6" style="padding:10px 14px;">${auditRecordDetail(r)}</td>
                    </tr>`).join('')}
                </tbody>
            </table>`;
    } catch (e) {
        container.innerHTML = `<p style="color:#dc2626">Error loading audit log: ${esc(e.message)}</p>`;
    }
}

// ============================================================
// Plan Ingestion
// ============================================================
// Reading a plan from a file: the text goes in the box (to check or edit before
// submitting), and the type and counts are taken from it where it says them.
const MAX_PLAN_FILE_BYTES = 20 * 1024 * 1024;

function summarisePlanText(raw) {
    // Logs copied from a terminal or CI keep their colours, even in the recap.
    const text = raw.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, '');
    const trimmed = text.trimStart();
    if (trimmed.startsWith('{')) {
        try {
            const plan = JSON.parse(trimmed);
            if (Array.isArray(plan.resource_changes)) {          // terraform show -json
                const n = { add: 0, change: 0, destroy: 0 };
                for (const rc of plan.resource_changes) {
                    const a = (rc.change && rc.change.actions) || [];
                    if (a.includes('create')) n.add++;
                    if (a.includes('delete')) n.destroy++;
                    if (a.includes('update')) n.change++;
                }
                return { type: 'terraform', ...n, note: `${plan.resource_changes.length} resource change(s) in the JSON plan` };
            }
            if (Array.isArray(plan.plays)) {                     // ansible json callback
                const changed = Object.values(plan.stats || {}).reduce((t, h) => t + (h.changed || 0), 0);
                return { type: 'ansible', add: 0, change: changed, destroy: 0, check: true, note: 'Ansible json callback output' };
            }
        } catch (e) { /* not JSON after all: read as text */ }
    }
    const tf = text.match(/Plan: (\d+) to add, (\d+) to change, (\d+) to destroy/);
    if (tf) return { type: /OpenTofu/i.test(text) ? 'opentofu' : 'terraform', add: +tf[1], change: +tf[2], destroy: +tf[3], note: tf[0] };
    if (/No changes\. Your infrastructure matches the configuration/.test(text)) {
        return { type: /OpenTofu/i.test(text) ? 'opentofu' : 'terraform', add: 0, change: 0, destroy: 0, note: 'No changes' };
    }
    if (/^PLAY RECAP/m.test(text) || /^TASK \[/m.test(text)) {
        const changed = [...text.matchAll(/^\S+\s+:\s+ok=\d+\s+changed=(\d+)/gm)].reduce((t, m) => t + +m[1], 0);
        return { type: 'ansible', add: 0, change: changed, destroy: 0, check: true,
                 note: `Ansible run: ${changed} change(s) in the PLAY RECAP` };
    }
    return null;
}

let ingestPlanFileName = null;

function resetPlanFields() {
    document.getElementById('ingest-plan-output').value = '';
    ['added', 'changed', 'destroyed'].forEach(k => { document.getElementById('ingest-resources-' + k).value = 0; });
    document.getElementById('ingest-check-env-group').style.display = 'none';
    ingestPlanFileName = null;
}

async function onPlanFile(file) {
    const info = document.getElementById('ingest-plan-file-info');
    // Cleared so that choosing the same file again (after editing the text) reads it again.
    document.getElementById('ingest-plan-file').value = '';
    if (!file) return;
    const refuse = message => { resetPlanFields(); info.textContent = message; info.style.color = '#dc2626'; };
    if (file.size > MAX_PLAN_FILE_BYTES) {
        return refuse(`${file.name} is too large (${Math.round(file.size / 1048576)} MB; at most 20 MB).`);
    }
    const head = new Uint8Array(await file.slice(0, 4).arrayBuffer());
    if (head[0] === 0x50 && head[1] === 0x4b) {   // "PK": a saved terraform plan is a zip
        return refuse(`${file.name} is a binary saved plan. Upload "terraform show ${file.name}" (or "terraform show -json") instead.`);
    }
    const text = await file.text();
    ingestPlanFileName = file.name;
    document.getElementById('ingest-plan-output').value = text;
    const found = summarisePlanText(text);
    info.style.color = '';
    info.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)` + (found ? ` · ${found.note}` : '');
    if (found) {
        document.getElementById('ingest-plan-type').value = found.type;
        document.getElementById('ingest-resources-added').value = found.add;
        document.getElementById('ingest-resources-changed').value = found.change;
        document.getElementById('ingest-resources-destroyed').value = found.destroy;
    }
    document.getElementById('ingest-check-env-group').style.display = found && found.check ? '' : 'none';
}

// Suggestions for the Change field: every Change, labelled by branch and open MRs.
// The field also takes a branch or MR as typed; the server resolves it.
async function loadIngestChangeOptions() {
    const list = document.getElementById('ingest-change-options');
    if (!list) return;
    try {
        const response = await fetch('/api/changes', { credentials: 'include' });
        if (!response.ok) return;
        const body = await response.json();
        const changes = Array.isArray(body) ? body : (body.changes || []);
        list.innerHTML = changes.map(c => {
            const p = c.payload || {};
            const label = isReleaseChange(c)
                ? `${p.branch} · ${(p.merge_requests || []).map(mr => '!' + mr.iid).join(' ') || 'no open MRs'}`
                : `${c.repository || ''} · ${c.environment || ''}`;
            return `<option value="${esc(c.id)}">${esc(label)}</option>`;
        }).join('');
    } catch (e) { /* suggestions only */ }
}

// --- API: the core API and one per plugin (api/api_docs.py) -------------------

async function loadApis() {
    const container = document.getElementById('apis-list');
    container.innerHTML = '<p class="text-muted">Loading…</p>';
    try {
        const r = await fetch('/api/apis', { credentials: 'include' });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const { apis, combined } = await r.json();
        container.innerHTML = `
            <table class="apis-table">
                <thead><tr><th>API</th><th>Base path</th><th>Version</th><th>Endpoints</th><th></th></tr></thead>
                <tbody>${apis.map(a => `
                    <tr>
                        <td><strong>${esc(a.kind === 'core' ? 'Core' : a.name)}</strong>
                            <div class="text-muted">${esc(a.description || '')}</div></td>
                        <td><code>${esc(a.prefix)}</code></td>
                        <td>${esc(a.version)}</td>
                        <td>${esc(a.endpoints)}</td>
                        <td class="apis-links">
                            <a class="btn-sm" href="${escUrl(a.docs_url)}" target="_blank" rel="noopener">Docs</a>
                            <a class="btn-sm" href="${escUrl(a.openapi_url)}" target="_blank" rel="noopener">OpenAPI</a>
                        </td>
                    </tr>`).join('')}
                </tbody>
            </table>
            <p class="text-muted" style="margin-top:12px;">Everything in one document:
                <a href="${escUrl(combined.docs_url)}" target="_blank" rel="noopener">${esc(combined.docs_url)}</a> ·
                <a href="${escUrl(combined.openapi_url)}" target="_blank" rel="noopener">${esc(combined.openapi_url)}</a></p>`;
    } catch (e) {
        container.innerHTML = `<p style="color:#dc2626">Could not list the APIs: ${esc(e.message)}</p>`;
    }
}

let lastDrawnCheckRun = null;

async function submitPlan() {
    lastDrawnCheckRun = null;
    const changeId = document.getElementById('ingest-change-id')?.value?.trim();
    const planType = document.getElementById('ingest-plan-type')?.value || 'terraform';
    const planOutput = document.getElementById('ingest-plan-output')?.value?.trim();
    const resourcesAdded = parseInt(document.getElementById('ingest-resources-added')?.value || '0');
    const resourcesChanged = parseInt(document.getElementById('ingest-resources-changed')?.value || '0');
    const resourcesDestroyed = parseInt(document.getElementById('ingest-resources-destroyed')?.value || '0');
    const resultEl = document.getElementById('ingest-result');

    if (!changeId || !planOutput) {
        if (resultEl) { resultEl.textContent = 'Change ID and Plan Output are required.'; resultEl.style.color = '#dc2626'; }
        return;
    }

    try {
        const res = await fetch('/api/plans', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ change_id: changeId, plan_type: planType, plan_output: planOutput,
                resources_added: resourcesAdded, resources_changed: resourcesChanged, resources_destroyed: resourcesDestroyed })
        });
        if (res.ok) {
            const data = await res.json();
            let message = `Plan ingested (ID: ${data.id}) for ${data.change_id}`;
            // An Ansible --check --diff log can also be drawn, per environment.
            const checkEnv = document.getElementById('ingest-check-env')?.value?.trim();
            if (planType === 'ansible' && checkEnv) {
                const fileName = ingestPlanFileName || 'ingest plan';
                const r = await fetch(`/api/plugins/ansible_facts/changes/${encodeURIComponent(data.change_id)}/check-runs/log`
                    + `?environment=${encodeURIComponent(checkEnv)}&source_ref=${encodeURIComponent(fileName)}`,
                    { method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: planOutput });
                const c = await r.json().catch(() => ({}));
                if (r.ok) lastDrawnCheckRun = { changeId: c.change_id, id: c.check_run_id };
                message += r.ok ? ` · check run #${c.check_run_id} drawn for ${checkEnv}`
                                : ` · not drawn: ${c.detail || r.statusText}`;
            }
            if (resultEl) {
                resultEl.textContent = message;
                resultEl.style.color = '#16a34a';
                if (lastDrawnCheckRun) {
                    const view = document.createElement('button');
                    view.className = 'btn-sm';
                    view.style.marginLeft = '8px';
                    view.textContent = 'Open in Ansible Facts Viz';
                    const { changeId: cid, id } = lastDrawnCheckRun;
                    view.onclick = () => showFactsPage(cid, null, 'check', id);
                    resultEl.appendChild(view);
                }
            }
            loadPlans();
        } else {
            const err = await res.json();
            if (resultEl) { resultEl.textContent = `${err.detail || 'Failed'}`; resultEl.style.color = '#dc2626'; }
        }
    } catch (e) {
        if (resultEl) { resultEl.textContent = `${esc(e.message)}`; resultEl.style.color = '#dc2626'; }
    }
}

async function loadPlans() {
    const changeId = document.getElementById('plans-filter-change-id')?.value?.trim();
    let url = '/api/plans';
    if (changeId) url += `?change_id=${encodeURIComponent(changeId)}`;

    const container = document.getElementById('plans-list');
    if (!container) return;
    container.innerHTML = '<p style="color:var(--text-muted)">Loading...</p>';
    try {
        const res = await fetch(url);
        const plans = await res.json();
        if (!plans.length) {
            container.innerHTML = '<p style="color:var(--text-muted)">No plans ingested yet.</p>';
            return;
        }
        container.innerHTML = `
            <table style="width:100%;border-collapse:collapse;font-size:0.82rem;">
                <thead>
                    <tr style="border-bottom:1px solid var(--border);">
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">ID</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Change ID</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Type</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">+Added</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">~Changed</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">-Destroyed</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">By</th>
                        <th style="padding:8px 12px;text-align:left;color:var(--text-muted);">Date</th>
                        <th></th>
                    </tr>
                </thead>
                <tbody>
                    ${plans.map(p => `
                    <tr style="border-bottom:1px solid var(--border);">
                        <td style="padding:8px 12px;color:var(--text-muted);">${esc(p.id)}</td>
                        <td style="padding:8px 12px;font-family:monospace;font-size:0.78rem;">${esc(p.change_id)}</td>
                        <td style="padding:8px 12px;">${esc(p.plan_type)}</td>
                        <td style="padding:8px 12px;color:#16a34a;">+${esc(p.resources_added)}</td>
                        <td style="padding:8px 12px;color:#d97706;">~${esc(p.resources_changed)}</td>
                        <td style="padding:8px 12px;color:#dc2626;">-${esc(p.resources_destroyed)}</td>
                        <td style="padding:8px 12px;">${esc(p.ingested_by)}</td>
                        <td style="padding:8px 12px;color:var(--text-muted);">${utcDate(p.created_at).toLocaleString()}</td>
                        <td style="padding:8px 12px;">${p.plan_type === 'ansible'
                            ? `<button class="btn-sm" onclick="showFactsPage('${escJs(p.change_id)}',null,'check')">Visualize</button>` : ''}</td>
                    </tr>`).join('')}
                </tbody>
            </table>`;
    } catch (e) {
        container.innerHTML = `<p style="color:#dc2626">Error loading plans: ${esc(e.message)}</p>`;
    }
}

// Facts gathered before and after an Ansible deployment (ansible_facts plugin).
function factsLine(f, changeId) {
    if (!f) return '';
    const changed = f.hosts_before && f.hosts_after
        ? `${f.changed_facts} fact${f.changed_facts === 1 ? '' : 's'} changed on ${f.changed_hosts} of ${f.hosts_after} host${f.hosts_after === 1 ? '' : 's'}`
        : `captured on ${f.hosts_before} host(s) before, ${f.hosts_after} after`;
    const unreachable = f.unreachable ? ` · ${f.unreachable} unreachable` : '';
    return `<div class="deployment-meta"><span>Facts: ${esc(changed)}${esc(unreachable)}</span>
        <button class="btn-sm" onclick="showFactsPage('${escJs(changeId)}','${escJs(f.deployment_id)}','applied')">Fact graphs</button></div>`;
}

// focus: 'security' scrolls to the Security section once the details are shown.
function showChangeDetails(changeId, focus = null) {
    currentChangeId = changeId;
    const detailsDiv = document.getElementById('change-details');
    if (!detailsDiv) return;
    detailsDiv.dataset.changeId = changeId;
    
    // Show loading state
    detailsDiv.innerHTML = '<div class="loading">Loading details...</div>';
    
    // Load the change and its deployments. The change is fetched rather than
    // read from loadedChangesData, which is only populated by the compliance
    // tab -- so the status here was 'unknown' unless that tab had been opened.
    Promise.all([
        fetch(`/api/changes/${encodeURIComponent(changeId)}`).then(r => r.ok ? r.json() : null).catch(() => null),
        loadDeploymentsForChange(changeId),
        fetch(`/api/changes/${encodeURIComponent(changeId)}/approvals`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch(`/api/changes/${encodeURIComponent(changeId)}/deploy-plan`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch(`/api/plugins/security_scan/changes/${encodeURIComponent(changeId)}`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch(`/api/plugins/ansible_facts/changes/${encodeURIComponent(changeId)}`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch(`/api/plugins/c3x/changes/${encodeURIComponent(changeId)}`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch(`/api/plugins/tfdriftcheck/changes/${encodeURIComponent(changeId)}`).then(r => r.ok ? r.json() : null).catch(() => null)
    ]).then(([fetchedChange, deployments, approvals, deployPlan, security, facts, cost, drift]) => {
        const factsByDeployment = Object.fromEntries(((facts && facts.deployments) || []).map(f => [f.deployment_id, f]));
        const factsPlanButton = facts
            ? `<button class="btn-sm" onclick="showFactsPage('${escJs(changeId)}',null,'plan')">Expected changes</button>` : '';
        // Who may deploy is set per repository; the API enforces it, this only
        // avoids offering a button that would be refused.
        const mayDeploy = !deployPlan || deployPlan.can_deploy !== false;
        const deploymentsHtml = deployments.length > 0 
            ? deployments.map(dep => `
                <div class="deployment-item">
                    <div class="deployment-header">
                        <span class="deployment-id">${esc(dep.deployment_id)}</span>
                        <span class="status-badge status-${esc(dep.status)}">${esc(statusText(dep.status))}</span>
                        <button class="btn-sm" onclick="openDeploymentLogsModal('${escJs(dep.deployment_id)}')">View Logs</button>
                    </div>
                    <div class="deployment-meta">${deploymentMeta(dep)}</div>
                    ${factsLine(factsByDeployment[dep.deployment_id], changeId)}
                </div>
            `).join('')
            : '<div class="no-data">No deployments yet</div>';
        
        const change = fetchedChange || loadedChangesData.find(c => c.id === changeId) || {};
        const status = change.status || 'unknown';
        const hasSucceeded = deployments.some(d => d.status === 'succeeded');

        // Approve / reject / rollback have existed on the API and been covered
        // by the smoke suite for a while, but there was no way to reach them
        // from the UI -- the core governance workflow was API-only.
        // Four-eyes progress. required_approvers comes from policy; the author is
        // excluded from approving, so the button is hidden for them.
        let approvalHtml = '';
        let isAuthor = false;
        currentChangeCommit = approvals ? approvals.commit_sha : null;
        if (approvals) {
            // approvals.authors: the recorded author plus, for release Changes, the
            // Diffplane users of the merged MRs' authors. None of them may approve.
            isAuthor = (approvals.authors || [approvals.author]).includes(currentUsername);
            const releaseAuthors = isReleaseChange(change) ? (change.payload.authors || []) : null;
            const done = approvals.approvals_collected;
            const need = approvals.required_approvers;
            const who = approvals.approved_by.length
                ? approvals.approved_by.map(n => approverHtml(n, approvals.decisions)).join(', ') : 'nobody yet';
            // Decisions on an earlier commit are history: they no longer count.
            const outdated = (approvals.decisions || []).filter(d => !d.current);
            approvalHtml = `
                <div class="approval-state">
                    ${(approvals.targets || []).length > 1
                        ? (approvals.commit_sha ? `<span class="approval-detail">decisions are per target, for commit <code>${esc(approvals.commit_sha.slice(0, 8))}</code></span>` : '')
                        : `<span class="approval-count ${done >= need ? 'met' : 'pending'}">${done} of ${need} approvals${approvals.commit_sha ? ` for commit <code>${esc(approvals.commit_sha.slice(0, 8))}</code>` : ''}</span>`}
                    ${outdated.length ? `<span class="approval-detail">earlier commits (not counted): ${outdated.map(d => `${esc(d.approver)} ${esc(d.decision)} <code>${esc((d.commit_sha || '?').slice(0, 8))}</code>`).join(', ')}</span>` : ''}
                    ${releaseAuthors ? `
                    <span class="approval-detail">authors (merged MRs): ${releaseAuthors.length ? releaseAuthors.map(a => `${esc(a.username)} <span style="color:var(--text-muted);">(${a.mrs.map(i => '!' + esc(i)).join(', ')})</span>`).join(', ') : 'none yet'}</span>
                    <span class="approval-detail">may not approve: ${(approvals.authors || []).filter(a => a !== approvals.author).map(esc).join(', ') || 'nobody'} · created by ${esc(approvals.author)} · approved by: ${who}</span>
                    ` : `<span class="approval-detail">author: ${esc(approvals.author || 'unknown')} · approved by: ${who}</span>`}
                    ${approvals.rejected_by.length ? `<span class="approval-detail rejected">rejected by: ${approvals.rejected_by.map(esc).join(', ')}</span>` : ''}
                    ${isAuthor ? '<span class="approval-detail">You authored this change (or an MR merged into it) and cannot approve it.</span>' : ''}
                </div>`;
        }

        const targets = (deployPlan && deployPlan.targets) || [];
        if (targets.length > 1) {
            detailsDiv.innerHTML = `
                <div class="change-governance">
                    <span class="status-badge status-${esc(status)}">${esc(statusText(status))}</span>
                    ${change.id ? riskBadge(change) : ''}
                </div>
                ${approvalHtml}
                ${securityHtml(changeId, security)}
                ${costHtml(changeId, cost)}
                ${driftHtml(changeId, drift)}
                ${targetsHtml(changeId, targets, deployments, isAuthor, approvals ? approvals.decisions : [])}
                ${isReleaseChange(change) ? releaseDetailsHtml(change) : ''}
                <div class="deployments-section">
                    <h3>Deployment History ${factsPlanButton}</h3>
                    ${deploymentsHtml}
                </div>`;
            focusChangeDetail(focus);
            return;
        }

        const governance = `
            <div class="change-governance">
                <span class="status-badge status-${esc(status)}">${esc(statusText(status))}</span>
                ${change.id ? riskBadge(change) : ''}
                ${status !== 'approved' && !isAuthor ? `<button class="btn-primary" onclick="setChangeDecision('${escJs(changeId)}','approve')">Approve</button>` : ''}
                ${status !== 'rejected' ? `<button class="btn-secondary" onclick="setChangeDecision('${escJs(changeId)}','reject')">Reject</button>` : ''}
                ${hasSucceeded && mayDeploy ? rollbackButtons(changeId, deployments) : ''}
            </div>
            ${approvalHtml}`;

        detailsDiv.innerHTML = `
            ${governance}
            ${securityHtml(changeId, security)}
            ${costHtml(changeId, cost)}
            ${driftHtml(changeId, drift)}
            ${isReleaseChange(change) ? releaseDetailsHtml(change) : ''}
            <div class="change-actions">
                ${drift && drift.is_drift_change ? '<span style="color:var(--text-muted);">A drift change is accepted by approving it; it is not deployed.</span>' : mayDeploy ? `<button class="btn-primary" onclick="openDeploymentModal('${escJs(changeId)}')">
                    Deploy Change
                </button>` : `<span style="color:var(--text-muted);">${esc(deployPlan.deny_reason)}</span>`}
            </div>
            <div class="deployments-section">
                <h3>Deployment History ${factsPlanButton}</h3>
                ${deploymentsHtml}
            </div>
        `;
        focusChangeDetail(focus);
    });
}

function focusChangeDetail(focus) {
    if (focus !== 'security' && focus !== 'drift') return;
    const el = document.querySelector(focus === 'drift' ? '#change-drift' : '#change-details .security-section:not(.drift-section)');
    if (!el) return;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const details = el.querySelector('details');
    if (details) details.open = true;
}

// --- Security (security_scan plugin) ---------------------------------------------

const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info', 'unknown'];

// Links in findings come from scanner reports, which a repository's own CI job
// writes: only http(s) links are followed, never javascript: or data:.
function safeUrl(url) {
    try {
        const u = new URL(String(url || ''), window.location.origin);
        return ['http:', 'https:'].includes(u.protocol) ? u.href : '#';
    } catch (e) {
        return '#';
    }
}

function severityChip(sev, n) {
    return `<span class="sev-chip sev-${esc(sev)}">${n !== undefined ? `${esc(n)} ` : ''}${esc(sev)}</span>`;
}

// The advice is shown, not enforced: an elevated level asks for more approvals.
function securityAdviceHtml(sec) {
    if (!sec || !sec.advise_against_deploy) return '';
    return `<div class="security-advice">
        <strong>Security advises against deploying this commit.</strong>
        <ul>${(sec.reasons || []).map(r => `<li>${esc(r)}</li>`).join('')}</ul>
        <span>It can still be deployed, but needs an extra approval while this holds.</span>
    </div>`;
}

function securityHtml(changeId, sec) {
    if (!sec || sec.supported === false) return '';
    const head = `<div class="security-head">
        <h3 style="margin:0;">Security</h3>
        <span class="security-level level-${esc(sec.level)}">${esc(sec.level)}</span>
        ${sec.scanned ? graceChip(sec.grace) : ''}
        ${sec.scanned ? SEVERITY_ORDER.filter(k => (sec.counts || {})[k]).map(k => severityChip(k, sec.counts[k])).join('') : ''}
        ${sec.mitigated ? `<span class="sev-chip sev-mitigated" title="Approved mitigations: listed, not counted">${esc(sec.mitigated)} mitigated</span>` : ''}
        <button class="btn-secondary btn-sm editor-only" style="margin-left:auto;" onclick="rescanChange('${escJs(changeId)}', this)">Rescan</button>
    </div>`;
    if (!sec.scanned) {
        return `<div class="security-section">${head}<p class="approval-detail">${esc((sec.reasons || [])[0] || 'No security results yet.')}
            ${sec.scanner_configured ? '' : ' No own scanner is configured; results come from CI jobs only.'}</p></div>`;
    }
    const exploited = (sec.findings || []).filter(f => f.known_exploited.length || f.exploits.length);
    const sources = (sec.scans || []).map(s => `${esc(s.tool)}${s.tool_version ? ' ' + esc(s.tool_version) : ''}
        <span style="color:var(--color-text-muted);">(${s.source === 'gitlab-ci'
            ? `CI job ${s.web_url ? `<a href="${esc(safeUrl(s.web_url))}" target="_blank" rel="noopener">${esc(s.job_name)}</a>` : esc(s.job_name)}`
            : s.source === 'scanner' ? 'own scanner' : esc(s.source)}, ${esc(s.findings)} finding(s))</span>`).join(' · ');
    const feeds = Object.entries(sec.feeds || {}).map(([k, v]) =>
        `${esc(k.toUpperCase())} ${v.refreshed_at ? utcDate(v.refreshed_at).toLocaleDateString() : 'never'}`).join(' · ');
    const rows = (sec.findings || []).map(f => `<tr class="${f.mitigated ? 'mitigated' : ''}">
        <td>${severityChip(f.severity)}<div>${dueChip(f)}</div></td>
        <td>${f.help_url ? `<a href="${esc(safeUrl(f.help_url))}" target="_blank" rel="noopener">${esc(f.title)}</a>` : esc(f.title)}
            ${f.new ? '<span class="sev-chip sev-new" title="Not on the default branch">new</span>' : ''}
            ${f.known_exploited.length ? '<span class="sev-chip sev-critical" title="CISA Known Exploited Vulnerabilities">KEV</span>' : ''}
            ${f.exploits.length ? '<span class="sev-chip sev-high" title="Public exploit in Exploit-DB">exploit</span>' : ''}
            ${f.category === 'license' ? '<span class="sev-chip sev-info" title="From the license policy (SECURITY_LICENSE_DENY / SECURITY_LICENSE_REVIEW)">license</span>' : ''}
            ${f.cves.length ? `<div class="approval-detail">${f.cves.map(esc).join(', ')}${f.epss != null ? ` · EPSS ${(f.epss * 100).toFixed(1)}%` : ''}</div>` : ''}
            ${(f.cwes || []).length ? `<div class="approval-detail">${f.cwes.map(c => `<a href="${esc(safeUrl(`https://cwe.mitre.org/data/definitions/${c.slice(4)}.html`))}" target="_blank" rel="noopener">${esc(c)}</a>`).join(', ')}</div>` : ''}
            <div style="margin-top:4px;">${mitigationCell(changeId, f, sec)}</div></td>
        <td><code>${esc(f.location || '')}</code>${f.package ? `<div class="approval-detail">${esc(f.package)} ${esc(f.installed_version || '')}${f.fixed_version ? ` → fix ${esc(f.fixed_version)}` : ''}</div>` : ''}</td>
        <td>${esc(f.tool)}</td></tr>`).join('');
    return `<div class="security-section">
        ${head}
        ${securityAdviceHtml(sec)}
        ${exploited.length ? `<div class="approval-detail rejected">Exploited or with public exploit code: ${exploited.map(f =>
            [...f.known_exploited.map(k => `<a href="${esc(safeUrl(k.url))}" target="_blank" rel="noopener">${esc(k.cve)}</a> (KEV ${esc(k.date_added || '')})`),
             ...f.exploits.map(x => `<a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener">EDB-${esc(x.id)}</a>`)].join(', ')).join('; ')}</div>` : ''}
        ${(sec.recent_threats || []).length ? `<div class="approval-detail rejected">In the last ${esc(sec.recent_days)} days: ${sec.recent_threats.map(t =>
            `<a href="${esc(safeUrl(t.url))}" target="_blank" rel="noopener">${esc(t.cve)}</a> ${esc(t.source === 'kev' ? 'added to KEV' : 'exploit published')} ${esc(t.date)}`).join('; ')}</div>` : ''}
        <div class="approval-detail">${sec.new_high_critical != null ? `${esc(sec.new_high_critical)} high/critical not on the default branch · ` : 'no default-branch baseline yet · '}sources: ${sources}</div>
        <div class="approval-detail">official sources updated: ${feeds || 'not yet'}</div>
        ${graceText(sec.grace)}
        ${(sec.by_cwe || []).length ? `<div class="approval-detail">Weaknesses: ${sec.by_cwe.map(c => `${esc(c.cwe)} ×${esc(c.findings)}`).join(', ')}</div>` : ''}
        ${sbomText(changeId, sec.sbom)}
        <details style="margin-top:6px;"${sec.pending_mitigations ? ' open' : ''}><summary style="cursor:pointer;">${esc(sec.total)} finding(s)${sec.pending_mitigations ? ` · ${esc(sec.pending_mitigations)} mitigation(s) waiting for a decision` : ''}</summary>
            <div style="overflow-x:auto;"><table class="security-table"><thead><tr><th>Severity</th><th>Finding</th><th>Where</th><th>Tool</th></tr></thead>
            <tbody>${rows}</tbody></table></div>
            ${sec.total > (sec.findings || []).length ? `<p class="approval-detail">Showing the first ${sec.findings.length}.</p>` : ''}
        </details>
    </div>`;
}

// --- Monthly cost (c3x plugin) -----------------------------------------------------

function money(value, currency) {
    const n = Number(value || 0);
    try {
        return n.toLocaleString(undefined, { style: 'currency', currency: currency || 'USD', maximumFractionDigits: 2 });
    } catch (e) {
        return `${n.toFixed(2)} ${currency || ''}`;
    }
}

function signedMoney(value, currency) {
    const n = Number(value || 0);
    return `${n > 0 ? '+' : n < 0 ? '−' : '±'}${money(Math.abs(n), currency)}`;
}

// The cost policies see (input.change.cost) and the estimate it comes from. Shown
// even when unavailable, so "no figure" is never mistaken for "no cost".
function costHtml(changeId, data) {
    if (!data) return '';
    const cost = data.cost || {};
    const est = data.estimate;
    const policy = data.policy || {};
    const above = policy.requires_extra_approver === true;
    const level = above ? 'elevated' : !cost.available ? 'unknown' : 'normal';
    const head = `<div class="security-head">
        <h3 style="margin:0;">Monthly cost</h3>
        <span class="security-level level-${level}">${cost.available ? `${esc(signedMoney(cost.diff_monthly, cost.currency))}/mo` : 'cost unavailable'}</span>
        ${policy.extra_approver_threshold != null ? `<span class="approval-detail">extra approver above ${esc(money(policy.extra_approver_threshold, cost.currency || 'USD'))}/mo</span>` : ''}
        <span class="approval-detail">${costRuleLabel(cost.policy)}</span>
        <button class="btn-secondary btn-sm editor-only" style="margin-left:auto;" onclick="estimateChangeCost('${escJs(changeId)}', this)">Estimate cost</button>
    </div>`;
    if (!cost.available) {
        return `<div class="security-section cost-section">${head}
            ${above ? `<div class="security-advice"><strong>${esc(policy.advice || 'Cost rule requires an extra approver')}.</strong></div>` : ''}
            <p class="approval-detail">${esc(cost.reason || 'No cost estimate')}. Policies see <code>cost.available = false</code>.</p></div>`;
    }
    const resources = ((est && est.summary && est.summary.top_resources) || []).filter(r => r.diff_monthly || r.monthly_cost);
    const rows = resources.map(r => `<tr><td><code>${esc(r.name)}</code>${r.change ? ` <span class="approval-detail">${esc(r.change)}</span>` : ''}</td>
        <td style="text-align:right;">${r.monthly_cost != null ? esc(money(r.monthly_cost, cost.currency)) : '–'}</td>
        <td style="text-align:right;">${r.diff_monthly != null ? esc(signedMoney(r.diff_monthly, cost.currency)) : '–'}</td></tr>`).join('');
    const s = (est && est.summary) || {};
    return `<div class="security-section cost-section">
        ${head}
        ${above ? `<div class="security-advice"><strong>${esc(policy.advice || policy.reason || 'Monthly cost above the threshold')}.</strong>
            <span>A third approver is required.</span></div>` : ''}
        <div class="approval-detail">${esc(money(cost.past_total_monthly, cost.currency))}/mo now → <strong>${esc(money(cost.total_monthly, cost.currency))}/mo</strong> after this change</div>
        ${est && est.compared_to_change_id && est.diff_vs_previous_monthly_cost != null
            ? `<div class="approval-detail">vs. last approved change ${esc(est.compared_to_change_id)}: ${esc(signedMoney(est.diff_vs_previous_monthly_cost, cost.currency))}/mo</div>` : ''}
        <div class="approval-detail">${esc((est && est.tool) || 'c3x')} ${esc((est && est.tool_version) || '?')} · ${esc(s.resources_priced ?? '?')} resource(s) priced at list rates
            · ${est && est.config_source === 'repository' ? `commit <code>${esc((est.commit_sha || '').slice(0, 8))}</code>` : 'executor configuration'}
            · ${est ? esc(utcDate(est.created_at).toLocaleString()) : ''}
            ${est ? `· <a href="/api/plugins/c3x/estimates/${encodeURIComponent(est.id)}/raw" target="_blank" rel="noopener">c3x JSON</a> <code title="SHA-256 of the evidence">${esc((est.raw_sha256 || '').slice(0, 12))}…</code>` : ''}</div>
        ${rows ? `<details style="margin-top:6px;"><summary style="cursor:pointer;">${esc(resources.length)} resource(s) with a cost</summary>
            <table class="security-table"><thead><tr><th>Resource</th><th style="text-align:right;">Monthly</th><th style="text-align:right;">Change</th></tr></thead>
            <tbody>${rows}</tbody></table></details>` : ''}
        ${(s.caveats || []).length ? `<details style="margin-top:6px;"><summary style="cursor:pointer;">⚠ ${esc(s.caveat_count)} line(s) priced on an assumption</summary>
            <ul style="margin:4px 0 4px 18px;">${s.caveats.map(c => `<li><code>${esc(c.resource)}</code> ${esc(c.line)}: <strong>${esc(c.code)}</strong> ${esc(c.detail)}</li>`).join('')}</ul></details>` : ''}
    </div>`;
}

// Which cost rule decided (plugins/c3x/rules.py): workspace, global or built-in.
function costRuleLabel(rule) {
    if (!rule) return '';
    if (rule.error) return `<span class="rejected">cost rule unknown: ${esc(rule.error)}</span>`;
    const where = rule.scope === 'workspace' ? `workspace <code>${esc(rule.workspace)}</code> rule #${esc(rule.rule_id)}`
        : rule.scope === 'global' ? `global rule #${esc(rule.rule_id)}`
        : rule.scope === 'strictest' ? `strictest of rules ${(rule.rule_id || []).map(i => i == null ? 'default' : '#' + esc(i)).join(', ')}`
        : 'built-in default rule';
    return `<a href="#" onclick="showSection && showSection('costrules'); return false;" title="Cost Rules">${where}</a>`;
}

async function estimateChangeCost(changeId, button) {
    if (button) { button.disabled = true; button.textContent = 'Estimating…'; }
    try {
        // A failure is stored with its reason and shown in the panel; no dialog.
        await fetch(`/api/plugins/c3x/changes/${encodeURIComponent(changeId)}/estimate`, { method: 'POST' });
    } finally {
        await loadChanges();
        showChangeDetails(changeId);
    }
}

// --- Grace periods and mitigations ---------------------------------------------------

function graceChip(grace) {
    if (!grace) return '';
    const title = grace.status === 'fail' ? `${grace.overdue} finding(s) past their fix deadline`
        : grace.status === 'conditional' ? `${grace.in_grace} open finding(s) within their fix deadline`
        : 'No open finding with a fix deadline';
    return `<span class="grace-status grace-${esc(grace.status)}" title="${esc(title)}">policy: ${esc(grace.status)}</span>`;
}

function graceText(grace) {
    if (!grace || !Object.keys(grace.days || {}).length) return '';
    const days = Object.entries(grace.days).map(([k, v]) => `${esc(k)} ${esc(v)}d`).join(', ');
    const state = grace.status === 'fail' ? `<span class="rejected">${esc(grace.overdue)} past their fix deadline</span>`
        : grace.status === 'conditional' ? `${esc(grace.in_grace)} open within their deadline${grace.next_due
            ? `, next due ${esc(utcDate(grace.next_due).toLocaleDateString())}` : ''}` : 'nothing open with a deadline';
    return `<div class="approval-detail">Fix deadlines (${days}, from when first seen in the repository): ${state}</div>`;
}

function sbomText(changeId, sbom) {
    if (!sbom || !sbom.components) {
        return '<div class="approval-detail">SBOM: no package inventory yet (the own scanner, Grype or a CycloneDX/SPDX report gives one)</div>';
    }
    const deny = ((sbom.license_policy || {}).deny || []).join(', ') || 'none';
    return `<div class="approval-detail">SBOM: ${esc(sbom.components)} components (${esc(sbom.licensed)} with a license) ·
        <a href="/api/plugins/security_scan/changes/${encodeURIComponent(changeId)}/sbom" download>CycloneDX</a>
        · sha256 <code title="Written into the release notes; check a download with sha256sum">${esc((sbom.sha256 || '').slice(0, 16))}…</code>
        · denied licenses: ${esc(deny)}</div>`;
}

function dueChip(f) {
    if (f.mitigated || !f.due) return '';
    const days = Math.ceil((utcDate(f.due) - new Date()) / 86400000);
    const when = utcDate(f.due).toLocaleDateString();
    return f.overdue
        ? `<span class="sev-chip sev-critical" title="Fix deadline ${esc(when)} has passed">overdue ${esc(-days)}d</span>`
        : `<span class="approval-detail" title="Fix deadline (grace period): ${esc(when)}">due in ${esc(days)}d</span>`;
}

function mitigationChip(m) {
    const cls = m.status === 'approved' ? 'mitigated' : m.status === 'proposed' ? 'proposed' : 'info';
    const until = m.expires_at && m.status === 'approved' ? ` until ${utcDate(m.expires_at).toLocaleDateString()}` : '';
    const who = `proposed by ${m.proposed_by}${m.decided_by ? `, ${m.status === 'rejected' ? 'rejected' : 'approved'} by ${m.decided_by}` : ''}`;
    return `<span class="sev-chip sev-${cls}" title="${esc(m.reason)} (${esc(who)})">${esc(m.kind_label)}: ${esc(m.status)}${esc(until)}</span>`;
}

// Buttons for what the signed-in user may do with a mitigation; the API checks again.
function mitigationButtons(m, isApprover, changeId) {
    const admin = currentUserRole === 'admin';
    const call = action => `decideMitigation(${Number(m.id)}, '${action}', '${escJs(changeId || '')}')`;
    const out = [];
    if (m.status === 'proposed' && isApprover && m.proposed_by !== currentUsername) {
        out.push(`<button class="btn-primary btn-sm" onclick="${call('approve')}">Approve</button>`);
        out.push(`<button class="btn-secondary btn-sm" onclick="${call('reject')}">Reject</button>`);
    }
    if ((m.status === 'approved' && (isApprover || admin))
        || (m.status === 'proposed' && (isApprover || admin || m.proposed_by === currentUsername))) {
        out.push(`<button class="btn-secondary btn-sm" onclick="${call('revoke')}">${m.status === 'proposed' ? 'Withdraw' : 'Revoke'}</button>`);
    }
    return out.length ? `<div class="mitigation-actions">${out.join('')}</div>` : '';
}

function mitigationCell(changeId, f, sec) {
    const m = f.mitigation;
    if (m && m.status !== 'expired') return mitigationChip(m) + mitigationButtons(m, sec.is_security_approver, changeId);
    const canPropose = ['editor', 'admin'].includes(currentUserRole);
    return (m ? mitigationChip(m) : '') + (canPropose
        ? `<div class="mitigation-actions"><button class="btn-secondary btn-sm" onclick="openMitigationModal('${escJs(changeId)}', '${escJs(f.fingerprint)}', '${escJs(f.severity)}', '${escJs(f.title)}')">Mitigate</button></div>`
        : '');
}

let securityPolicy = null;
let mitigationTarget = null;

async function openMitigationModal(changeId, fingerprint, severity, title) {
    if (!securityPolicy) {
        securityPolicy = await fetch('/api/plugins/security_scan/policy').then(r => r.ok ? r.json() : null).catch(() => null);
    }
    mitigationTarget = { changeId, fingerprint };
    document.getElementById('mitigation-finding').innerHTML = `${severityChip(severity)} ${esc(title)}`;
    document.getElementById('mitigation-kind').value = 'false_positive';
    document.getElementById('mitigation-reason').value = '';
    document.getElementById('mitigation-days').value = '';
    document.getElementById('mitigation-error').style.display = 'none';
    mitigationKindChanged();
    document.getElementById('mitigation-modal').style.display = 'flex';
    document.getElementById('mitigation-reason').focus();
}

function mitigationKindChanged() {
    const kind = document.getElementById('mitigation-kind').value;
    const max = (securityPolicy && securityPolicy.mitigation_max_days) || 365;
    const mustExpire = ((securityPolicy && securityPolicy.must_expire) || ['accepted_risk', 'compensating_control']).includes(kind);
    const days = document.getElementById('mitigation-days');
    days.max = max;
    if (mustExpire && !days.value) days.value = Math.min(90, max);
    document.getElementById('mitigation-days-hint').textContent = mustExpire
        ? `required, at most ${max}` : `optional for a false positive, at most ${max}`;
}

function closeMitigationModal() {
    document.getElementById('mitigation-modal').style.display = 'none';
    mitigationTarget = null;
}

async function submitMitigation() {
    if (!mitigationTarget) return;
    const { changeId, fingerprint } = mitigationTarget;
    const days = document.getElementById('mitigation-days').value;
    const error = document.getElementById('mitigation-error');
    const response = await fetch(`/api/plugins/security_scan/changes/${encodeURIComponent(changeId)}/mitigations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            fingerprint,
            kind: document.getElementById('mitigation-kind').value,
            reason: document.getElementById('mitigation-reason').value,
            expires_in_days: days ? Number(days) : null,
        }),
    }).catch(() => null);
    const body = response ? await response.json().catch(() => ({})) : {};
    if (!response || !response.ok) {
        error.textContent = body.detail ? (typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : 'Could not propose the mitigation';
        error.style.display = '';
        return;
    }
    closeMitigationModal();
    showChangeDetails(changeId, 'security');
}

async function decideMitigation(id, action, changeId) {
    let comment = null;
    if (action === 'approve') {
        if (!confirm('Approve this mitigation? The finding stops counting in every commit of the repository until it expires or is revoked.')) return;
    } else {
        comment = prompt(action === 'reject' ? 'Why is it rejected?' : 'Why? (optional)');
        if (comment === null) return;
    }
    const response = await fetch(`/api/plugins/security_scan/mitigations/${encodeURIComponent(id)}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ comment }),
    }).catch(() => null);
    const body = response ? await response.json().catch(() => ({})) : {};
    if (!response || !response.ok) alert(`Could not ${action} the mitigation: ${body.detail || (response && response.status) || 'network error'}`);
    if (changeId) {
        await loadChanges();
        showChangeDetails(changeId, 'security');
    } else {
        loadMitigations();
        loadSecuritySummaries();
    }
}

async function loadMitigations() {
    const container = document.getElementById('security-mitigations');
    if (!container) return;
    const status = (document.getElementById('mitigation-filter') || {}).value ?? 'open';
    const [data, team] = await Promise.all([
        fetch(`/api/plugins/security_scan/mitigations${status ? `?status=${encodeURIComponent(status)}` : ''}`).then(r => r.ok ? r.json() : null).catch(() => null),
        fetch('/api/plugins/security_scan/approvers').then(r => r.ok ? r.json() : null).catch(() => null),
    ]);
    if (!data) {
        container.innerHTML = '<p class="text-muted">The security_scan plugin is not loaded.</p>';
        return;
    }
    const isAdmin = currentUserRole === 'admin';
    const rows = data.mitigations || [];
    const approvers = (team && team.approvers) || [];
    container.innerHTML = `
        <p style="margin-top:0;">A mitigated finding stays listed but no longer counts toward a commit's level. An editor proposes it;
            a security approver other than the proposer decides. Accepted risks and compensating controls expire
            (at most ${esc(data.max_days)} days).</p>
        ${rows.length ? `<div style="overflow-x:auto;"><table class="security-table"><thead><tr>
            <th>Finding</th><th>Mitigation</th><th>Reason</th><th>Who</th><th></th></tr></thead><tbody>
            ${rows.map(m => `<tr>
                <td>${severityChip(m.severity || 'unknown')} ${esc(m.title || m.fingerprint)}
                    <div class="approval-detail">${esc(m.package || m.location || '')}${(m.cves || []).length ? ` · ${m.cves.map(esc).join(', ')}` : ''}</div>
                    <div class="approval-detail">repository ${esc(m.gitlab_project_id)}${m.change_id ? ` · from <a href="#" onclick="openChangeSecurity('${escJs(m.change_id)}'); return false;">${esc(m.change_id)}</a>` : ''}</div></td>
                <td>${mitigationChip(m)}</td>
                <td class="approval-detail" style="max-width:320px;">${esc(m.reason)}${m.decision_comment ? `<div><em>${esc(m.decision_comment)}</em></div>` : ''}</td>
                <td class="approval-detail">proposed by ${esc(m.proposed_by)} ${esc(utcDate(m.proposed_at).toLocaleDateString())}
                    ${m.decided_by ? `<br>${esc(m.status === 'rejected' ? 'rejected' : 'decided')} by ${esc(m.decided_by)}` : ''}
                    ${m.revoked_by ? `<br>revoked by ${esc(m.revoked_by)}` : ''}</td>
                <td>${mitigationButtons(m, data.is_security_approver, '')}</td>
            </tr>`).join('')}
        </tbody></table></div>` : '<p class="text-muted">None.</p>'}
        <h3 style="margin:18px 0 6px;">Security approvers</h3>
        <p class="approval-detail">Who may approve or reject mitigations${data.is_security_approver ? ' (you are one)' : ''}:
            ${approvers.length ? approvers.map(a => `<strong>${esc(a.username)}</strong>${isAdmin
                ? ` <button class="btn-secondary btn-sm" title="Remove" onclick="removeSecurityApprover('${escJs(a.username)}')">&times;</button>` : ''}`).join(', ')
            : 'nobody yet, so no mitigation can be approved.'}</p>
        ${isAdmin ? `<div style="display:flex; gap:6px; align-items:center;">
            <input id="security-approver-name" placeholder="username" style="max-width:200px;">
            <button class="btn-secondary btn-sm" onclick="addSecurityApprover()">Add security approver</button></div>` : ''}`;
}

async function addSecurityApprover() {
    const name = (document.getElementById('security-approver-name').value || '').trim();
    if (!name) return;
    const r = await fetch(`/api/plugins/security_scan/approvers/${encodeURIComponent(name)}`, { method: 'PUT' }).catch(() => null);
    if (!r || !r.ok) alert('Could not add the security approver');
    loadMitigations();
}

async function removeSecurityApprover(name) {
    if (!confirm(`Remove ${name} from the security approvers?`)) return;
    await fetch(`/api/plugins/security_scan/approvers/${encodeURIComponent(name)}`, { method: 'DELETE' }).catch(() => null);
    loadMitigations();
}

async function rescanChange(changeId, button) {
    if (button) { button.disabled = true; button.textContent = 'Scanning…'; }
    try {
        const response = await fetch(`/api/plugins/security_scan/changes/${encodeURIComponent(changeId)}/scan`, { method: 'POST' });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) alert(`Scan failed: ${body.detail || response.status}`);
    } finally {
        await loadChanges();
        showChangeDetails(changeId);
    }
}

async function loadSecuritySettings(containerId = 'security-settings-container') {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = '<p class="text-muted">Loading…</p>';
    const [recent, status] = await Promise.all([
        fetch('/api/plugins/security_scan/recent').then(r => r.ok ? r.json() : null).catch(() => null),
        fetch('/api/plugins/security_scan/status').then(r => r.ok ? r.json() : null).catch(() => null),
    ]);
    if (!recent) {
        container.innerHTML = '<p class="text-muted">The security_scan plugin is not loaded.</p>';
        return;
    }
    const isAdmin = currentUserRole === 'admin';
    const names = { kev: 'CISA KEV (exploited in the wild)', exploitdb: 'Exploit-DB (public exploits)', epss: 'FIRST EPSS (exploit probability)' };
    container.innerHTML = `
        <p style="margin-top:0;">Results for governed commits come from CI job artifacts${status && status.scanner_configured ? ' and the own scanner (Trivy)' : ''},
            and are compared with these official sources. A commit above the usual (exploited or exploitable CVEs, critical
            findings, or high/critical findings its default branch does not have) needs an extra approval.</p>
        <table class="security-table"><thead><tr><th>Source</th><th>Entries</th><th>Updated</th><th></th></tr></thead><tbody>
            ${Object.entries(names).map(([k, label]) => {
                const f = (recent.feeds || {})[k] || {};
                return `<tr><td>${esc(label)}</td><td>${esc(f.entries ?? '—')}</td>
                    <td>${f.refreshed_at ? esc(utcDate(f.refreshed_at).toLocaleString()) : 'never'}</td>
                    <td>${f.error ? `<span class="rejected">${esc(f.error)}</span>` : ''}</td></tr>`;
            }).join('')}
        </tbody></table>
        ${isAdmin ? `<button class="btn-secondary btn-sm" style="margin-top:8px;" onclick="refreshSecurityFeeds(this, '${escJs(containerId)}')">Refresh sources now</button>` : ''}
        <h3 style="margin:18px 0 6px;">Last ${esc(recent.days)} days</h3>
        <p class="approval-detail">Published: ${esc(recent.published.kev)} new KEV entries, ${esc(recent.published.exploitdb)} new Exploit-DB exploits.
            ${recent.matches.length ? '' : 'None of them matches a CVE in our results.'}</p>
        ${recent.matches.length ? `<table class="security-table"><thead><tr><th>CVE</th><th>Source</th><th>Date</th><th>Our finding</th><th>Commit</th></tr></thead><tbody>
            ${recent.matches.map(m => `<tr><td><a href="${esc(safeUrl(m.url))}" target="_blank" rel="noopener">${esc(m.cve)}</a></td>
                <td>${esc(m.source)}</td><td>${esc(m.date)}</td><td>${severityChip(m.severity)} ${esc(m.finding)} ${esc(m.package || '')}</td>
                <td><code>${esc((m.commit_sha || '').slice(0, 8))}</code> ${esc(m.ref || '')}</td></tr>`).join('')}
        </tbody></table>` : ''}
        <p class="approval-detail" style="margin-top:12px;">Last round: ${status && status.last_round
            ? esc(status.last_round.finished_at || '') + (status.last_round.errors && status.last_round.errors.length ? ` · ${status.last_round.errors.length} error(s)` : '')
            : 'not yet in this process'} · every ${esc(status ? status.interval_seconds : '?')}s</p>`;
}

async function refreshSecurityFeeds(button, containerId) {
    button.disabled = true; button.textContent = 'Refreshing…';
    await fetch('/api/plugins/security_scan/feeds/refresh', { method: 'POST' }).catch(() => {});
    loadSecuritySettings(containerId);
}

// Per-change summaries (level, counts) for the change list and the Security page.
let securitySummaries = {};
let securityOverview = null;

async function loadSecuritySummaries() {
    const data = await fetch('/api/plugins/security_scan/changes').then(r => r.ok ? r.json() : null).catch(() => null);
    securityOverview = data;
    securitySummaries = {};
    ((data && data.changes) || []).forEach(c => { securitySummaries[c.change_id] = c; });
    if (document.getElementById('changes-list')) renderChangesList();
    return data;
}

// --- Drift (tfdriftcheck plugin) ---------------------------------------------------
// Unresolved drift per repository and environment, from /api/plugins/tfdriftcheck/status.
let driftByRepoEnv = null;

async function loadDriftSummaries() {
    const data = await fetch('/api/plugins/tfdriftcheck/status').then(r => r.ok ? r.json() : null).catch(() => null);
    const card = document.getElementById('stat-card-drift');
    if (card) card.style.display = data ? '' : 'none';
    driftByRepoEnv = data ? {} : null;
    ((data && data.targets) || []).filter(t => t.state === 'drift').forEach(t => {
        const key = `${t.repository}|${(t.environment || '').toLowerCase()}`;
        (driftByRepoEnv[key] = driftByRepoEnv[key] || []).push(t);
    });
    if (loadedChangesData && document.getElementById('stat-drift')) updateStats(loadedChangesData);
    if (document.getElementById('changes-list')) renderChangesList();
    return data;
}

// 'change' for a drift change, 'workspace' for a change of a drifted workspace, else null.
function driftOf(change) {
    if (!driftByRepoEnv) return null;
    if (change.payload && change.payload.type === 'drift') return 'change';
    return driftByRepoEnv[`${change.repository}|${(change.environment || '').toLowerCase()}`] ? 'workspace' : null;
}

function driftBadge(change) {
    const kind = driftOf(change);
    if (!kind) return '';
    const targets = driftByRepoEnv[`${change.repository}|${(change.environment || '').toLowerCase()}`] || [];
    const title = kind === 'change' ? 'Drift found by the hourly check: approve to accept it'
        : `Unresolved drift in ${targets.map(t => t.name).join(', ')}: +25 risk until it is resolved or accepted`;
    return `<button type="button" class="security-badge level-elevated drift-badge" title="${esc(title)}"
        onclick="event.stopPropagation(); showChangeDetails('${escJs(change.id)}', 'drift')"><svg class="icon sm" aria-hidden="true"><use href="#i-layers"/></svg>${kind === 'change' ? 'drift' : 'workspace drifted'}</button>`;
}

// Values come as text already (JSON for maps and lists); others as JSON.
function driftValue(v) { return typeof v === 'string' ? v : JSON.stringify(v); }

function driftFindingsHtml(check) {
    if (!check) return '';
    const rows = (check.findings || []).map(f => `
        <tr><td><code>${esc(f.address)}</code></td><td>${esc((f.actions || []).join(', '))}</td>
            <td>${esc(f.summary)}${(f.changed || []).length ? `<div class="approval-detail">${f.changed.map(c =>
                `<code>${esc(c.attribute)}</code>: ${esc(driftValue(c.before))} → ${esc(driftValue(c.after))}`).join('<br>')}</div>` : ''}</td></tr>`).join('');
    const outside = (check.unmanaged || []).map(u => `<tr><td><code>${esc(u.type)}</code></td><td colspan="2"><code>${esc(u.id)}</code> exists, but no known state manages it</td></tr>`).join('');
    return `${rows ? `<table class="security-table"><thead><tr><th>Resource</th><th>Action</th><th>Outside OpenTofu</th></tr></thead><tbody>${rows}</tbody></table>` : ''}
        ${outside ? `<p class="approval-detail" style="margin-top:8px;"><strong>Out of state</strong> (inventory: ${esc((check.inventory_kinds || []).join(', '))})</p>
            <table class="security-table"><tbody>${outside}</tbody></table>` : ''}
        ${check.inventory_error ? `<p class="approval-detail rejected">Inventory failed: ${esc(check.inventory_error.slice(-300))}</p>` : ''}`;
}

function driftHtml(changeId, drift) {
    if (!drift) return '';
    if (drift.is_drift_change) {
        const check = (drift.checks || [])[0];
        const t = drift.target || {};
        const state = { drift: 'still drifted', accepted: 'accepted (this change was approved)', in_sync: 'resolved: in sync again' }[drift.state] || drift.state;
        return `<div class="security-section drift-section" id="change-drift">
            <div class="security-head"><h3 style="margin:0;">Drift</h3>
                <span class="security-badge level-${drift.state === 'drift' ? 'elevated' : 'normal'}">${esc(state)}</span>
                <span class="approval-detail">${esc(t.name || '')} · workspace <code>${esc(t.workspace || 'default')}</code> · ${esc(t.config === 'repository' ? 'commit ' + (t.commit_sha || '').slice(0, 10) : 'executor configuration')} · executor ${esc(t.executor_id || 'default')}</span></div>
            <div class="security-advice"><strong>Approving this change accepts the drift</strong> (two approvers, like any change). To undo it instead, apply the approved configuration again.
                Until then, changes to ${esc(t.repository || '')} ${esc(t.environment || '')} get +25 risk.</div>
            ${driftFindingsHtml(check)}
            <p class="approval-detail">First seen ${drift.seen && drift.seen.first ? esc(utcDate(drift.seen.first).toLocaleString()) : '–'},
                last ${drift.seen && drift.seen.last ? esc(utcDate(drift.seen.last).toLocaleString()) : '–'} (${esc((drift.seen || {}).checks || 0)} check(s)).
                <a href="#" onclick="showSection('drift'); return false;">Drift page</a></p>
        </div>`;
    }
    if (!(drift.unresolved || []).length) return '';
    return `<div class="security-section drift-section" id="change-drift">
        <div class="security-head"><h3 style="margin:0;">Drift</h3><span class="security-badge level-elevated">workspace drifted</span></div>
        <div class="security-advice"><strong>${drift.unresolved.map(t => esc(t.name)).join(', ')} drifted</strong>: this change gets +25 risk until the drift is resolved or its drift change
            (${drift.unresolved.map(t => `<a href="#" onclick="showChangeDetails('${escJs(t.change_id)}'); return false;">${esc(t.change_id)}</a>`).join(', ')}) is approved.</div>
    </div>`;
}

function securityCountsText(s) {
    const counts = s.counts || {};
    const parts = ['critical', 'high'].filter(k => counts[k]).map(k => `${counts[k]} ${k}`);
    return parts.length ? parts.join(', ') : `${s.total || 0} finding(s)`;
}

function securityBadge(changeId) {
    const s = securitySummaries[changeId];
    if (!s) return '';
    const label = !s.scanned ? 'not scanned' : s.level === 'elevated' ? securityCountsText(s) : 'ok';
    const title = (s.reasons || []).join('; ') || 'Security results';
    return `<button type="button" class="security-badge level-${esc(s.level)}" title="${esc(title)}"
        onclick="event.stopPropagation(); showChangeDetails('${escJs(changeId)}', 'security')"><svg class="icon sm" aria-hidden="true"><use href="#i-shield"/></svg>${esc(label)}</button>`;
}

// Opens the change on the Changes page, at its Security section.
function openChangeSecurity(changeId) {
    const nav = document.getElementById('nav-changes');
    document.querySelectorAll('.nav-item').forEach(item => item.classList.remove('active'));
    if (nav) nav.classList.add('active');
    showSection('changes');
    showChangeDetails(changeId, 'security');
}

async function loadSecurityOverview() {
    const container = document.getElementById('security-overview');
    if (!container) return;
    container.innerHTML = '<p class="text-muted">Loading…</p>';
    loadSecuritySettings('security-sources');
    loadMitigations();
    const data = await loadSecuritySummaries();
    if (!data) {
        container.innerHTML = '<p class="text-muted">The security_scan plugin is not loaded.</p>';
        return;
    }
    const rows = data.changes || [];
    const elevated = rows.filter(r => r.level === 'elevated');
    const unscanned = rows.filter(r => !r.scanned);
    const exploited = rows.filter(r => r.known_exploited || r.public_exploits);
    const overdue = rows.filter(r => r.grace && r.grace.status === 'fail');
    const order = { elevated: 0, unknown: 1, normal: 2 };
    rows.sort((a, b) => (order[a.level] ?? 3) - (order[b.level] ?? 3));
    container.innerHTML = `
        <div class="security-overview-stats">
            <div class="stat-card"><div class="stat-content"><span class="stat-label">Changes with results</span><span class="stat-value">${esc(rows.length - unscanned.length)} / ${esc(rows.length)}</span></div></div>
            <div class="stat-card"><div class="stat-content"><span class="stat-label">Elevated (3 approvals)</span><span class="stat-value">${esc(elevated.length)}</span></div></div>
            <div class="stat-card"><div class="stat-content"><span class="stat-label">Exploited / public exploit</span><span class="stat-value">${esc(exploited.length)}</span></div></div>
            <div class="stat-card"><div class="stat-content"><span class="stat-label">Past a fix deadline</span><span class="stat-value">${esc(overdue.length)}</span></div></div>
        </div>
        ${rows.length ? `<div style="overflow-x:auto;"><table class="security-table security-overview"><thead><tr>
            <th>Change</th><th>Commit</th><th>Level</th><th>Findings</th><th>Why</th></tr></thead><tbody>
            ${rows.map(r => `<tr class="clickable" tabindex="0" onclick="openChangeSecurity('${escJs(r.change_id)}')"
                    onkeydown="if (event.key === 'Enter') openChangeSecurity('${escJs(r.change_id)}')" title="Open the change's security results">
                <td><strong>${esc(r.ref || r.change_id)}</strong><div class="approval-detail">${esc(r.repository || '')} · ${esc(r.status)}</div></td>
                <td><code>${esc((r.commit_sha || '').slice(0, 8))}</code></td>
                <td><span class="security-level level-${esc(r.level)}">${esc(r.level)}</span>
                    ${r.scanned ? `<div style="margin-top:4px;">${graceChip(r.grace)}</div>` : ''}</td>
                <td>${r.scanned ? SEVERITY_ORDER.filter(k => (r.counts || {})[k]).map(k => severityChip(k, r.counts[k])).join(' ') || 'none' : '—'}
                    ${r.mitigated ? `<span class="sev-chip sev-mitigated">${esc(r.mitigated)} mitigated</span>` : ''}
                    ${r.pending_mitigations ? `<span class="sev-chip sev-proposed">${esc(r.pending_mitigations)} proposed</span>` : ''}</td>
                <td class="approval-detail">${(r.reasons || []).map(esc).join('<br>')}</td>
            </tr>`).join('')}
        </tbody></table></div>` : '<p class="text-muted">No changes with a GitLab project and commit yet.</p>'}`;
}

// --- Theme ---------------------------------------------------------------------------

function applyTheme(theme) {
    const dark = theme === 'dark';
    if (dark) document.documentElement.dataset.theme = 'dark';
    else delete document.documentElement.dataset.theme;
    const btn = document.getElementById('theme-toggle');
    if (btn) {
        btn.innerHTML = `<svg class="icon sm" aria-hidden="true"><use href="#i-${dark ? 'sun' : 'moon'}"/></svg> ${dark ? 'Light' : 'Dark'}`;
        btn.setAttribute('aria-pressed', dark ? 'true' : 'false');
    }
    // Pages drawn with the theme's colours (plugin diagrams) redraw on this.
    document.dispatchEvent(new CustomEvent('diffplane:theme', { detail: { theme: dark ? 'dark' : 'light' } }));
}

function toggleTheme() {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next);
    try { localStorage.setItem('diffplane-theme', next); } catch (e) {}
}

// --- Resizable sidebar ---------------------------------------------------------------

const SIDEBAR_MIN = 64, SIDEBAR_MAX = 480, SIDEBAR_DEFAULT = 260, SIDEBAR_COMPACT = 150;

function setSidebarWidth(px, save = true) {
    const w = Math.round(Math.max(SIDEBAR_MIN, Math.min(SIDEBAR_MAX, px)));
    document.documentElement.style.setProperty('--sidebar-width', `${w}px`);
    const sidebar = document.querySelector('.app-sidebar');
    if (sidebar) sidebar.classList.toggle('compact', w < SIDEBAR_COMPACT);
    const handle = document.getElementById('sidebar-resizer');
    if (handle) handle.setAttribute('aria-valuenow', String(w));
    if (save) { try { localStorage.setItem('diffplane-sidebar-width', String(w)); } catch (e) {} }
}

function setupSidebarResizer() {
    const handle = document.getElementById('sidebar-resizer');
    const sidebar = document.querySelector('.app-sidebar');
    if (!handle || !sidebar) return;
    handle.setAttribute('aria-valuemin', String(SIDEBAR_MIN));
    handle.setAttribute('aria-valuemax', String(SIDEBAR_MAX));
    setSidebarWidth(sidebar.getBoundingClientRect().width || SIDEBAR_DEFAULT, false);
    handle.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        handle.setPointerCapture(e.pointerId);
        handle.classList.add('dragging');
        document.body.classList.add('resizing-sidebar');
        const left = sidebar.getBoundingClientRect().left;
        const move = (ev) => setSidebarWidth(ev.clientX - left);
        const up = () => {
            handle.classList.remove('dragging');
            document.body.classList.remove('resizing-sidebar');
            handle.removeEventListener('pointermove', move);
            handle.removeEventListener('pointerup', up);
            handle.removeEventListener('pointercancel', up);
        };
        handle.addEventListener('pointermove', move);
        handle.addEventListener('pointerup', up);
        handle.addEventListener('pointercancel', up);
    });
    handle.addEventListener('dblclick', () => setSidebarWidth(SIDEBAR_DEFAULT));
    handle.addEventListener('keydown', (e) => {
        const now = sidebar.getBoundingClientRect().width;
        if (e.key === 'ArrowLeft') { e.preventDefault(); setSidebarWidth(now - 20); }
        if (e.key === 'ArrowRight') { e.preventDefault(); setSidebarWidth(now + 20); }
    });
}

// An approver's name; an approval given on the GitLab merge request says so, with a
// link to it (decisions: GET /api/changes/{id}/approvals, environment: a target).
function approverHtml(name, decisions, environment) {
    const d = (decisions || []).filter(x => x.approver === name && x.current && x.decision === 'approved'
        && (!environment || x.environment === environment)).pop();
    if (!d || !d.source) return esc(name);
    const mr = (d.source.match(/![0-9]+$/) || [''])[0];
    const url = ((d.comment || '').match(/\((https?:[^)\s]+)\)\s*$/) || [])[1];
    const tag = `via GitLab ${esc(mr)}`;
    return `${esc(name)} <span class="approval-source" title="${esc(d.comment || d.source)}">${url ? `<a href="${esc(url)}" target="_blank" rel="noopener">${tag}</a>` : tag}</span>`;
}

// One row per deploy target (STAGING, PRODUCTION): approved separately, deployed in order.
function targetsHtml(changeId, targets, deployments, isAuthor, decisions) {
    return `<div class="target-list">${targets.map(t => {
        const a = t.approvals;
        const deployed = deployments.filter(d => d.environment === t.environment && d.status === 'succeeded');
        const current = deployed.find(d => d.commit_sha && d.commit_sha === currentChangeCommit);
        let blocked = '';
        if (!t.approved) blocked = `needs ${a.required_approvers - a.approvals_collected} more approval(s)`;
        else if (!t.promotion_ok) blocked = `needs a green ${esc(t.requires_label)} deploy of this commit first`;
        else if (!t.can_deploy) blocked = esc(t.deny_reason);
        else if (t.error) blocked = `deploy settings invalid: ${esc(t.error)}`;
        const env = escJs(t.environment);
        return `<div class="target-row">
            <div class="target-head">
                <strong class="target-name">${esc(t.label)}</strong>
                <span class="approval-count ${t.approved ? 'met' : 'pending'}">${a.approvals_collected} of ${a.required_approvers} approvals</span>
                ${current ? '<span class="status-badge status-succeeded">deployed</span>' : ''}
            </div>
            <div class="approval-detail">approved by: ${a.approved_by.length ? a.approved_by.map(n => approverHtml(n, decisions, t.environment)).join(', ') : 'nobody yet'}
                ${a.rejected_by.length ? `<span class="rejected"> · rejected by: ${a.rejected_by.map(esc).join(', ')}</span>` : ''}
                ${t.requires ? ` · deploys after a green ${esc(t.requires_label)} deploy` : ''}</div>
            <div class="target-actions">
                ${!t.approved && !isAuthor ? `<button class="btn-primary btn-sm" onclick="setChangeDecision('${escJs(changeId)}','approve','${env}')">Approve ${esc(t.label)}</button>` : ''}
                <button class="btn-secondary btn-sm" onclick="setChangeDecision('${escJs(changeId)}','reject','${env}')">Reject ${esc(t.label)}</button>
                <button class="btn-primary btn-sm" ${blocked ? 'disabled' : ''} title="${blocked ? blocked.replace(/"/g, '&quot;') : ''}"
                        onclick="openDeploymentModal('${escJs(changeId)}','${env}')">Deploy to ${esc(t.label)}</button>
                ${deployed.length && t.can_deploy ? `<button class="btn-secondary btn-sm" onclick="rollbackChange('${escJs(changeId)}','${env}')">Roll back ${esc(t.label)}</button>` : ''}
                ${blocked ? `<span class="approval-detail">${blocked}</span>` : ''}
            </div>
        </div>`;
    }).join('')}</div>`;
}

async function setChangeDecision(changeId, decision, environment = null) {
    const verb = decision === 'approve' ? 'Approve' : 'Reject';
    if (!confirm(`${verb} change ${changeId}${environment ? ' for ' + targetLabel(environment) : ''}?`)) return;
    try {
        const commit = changeId === currentChangeId ? currentChangeCommit : null;
        const body = {};
        if (commit) body.commit_sha = commit;
        if (environment) body.environment = environment;
        const response = await fetch(`/api/changes/${encodeURIComponent(changeId)}/${decision}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            // 202: the approval was recorded but more approvers are still needed.
            // 403: the caller authored this change and may not approve it.
            // 409: the branch moved since this page loaded; the new commit is shown.
            if (response.status === 202) {
                alert(body.detail || 'Approval recorded; more approvers required.');
            } else {
                alert(`${verb} failed: ${body.detail || response.status}`);
            }
            await loadChanges();
            showChangeDetails(changeId);
            return;
        }
        await loadChanges();
        showChangeDetails(changeId);
    } catch (e) {
        alert(`${verb} failed: ${e.message}`);
    }
}

// One Roll Back per datacenter for a change deployed to several: each is rolled back
// on its own.
function rollbackButtons(changeId, deployments) {
    const dcs = [...new Set(deployments.filter(d => d.status === 'succeeded' && d.datacenter).map(d => d.datacenter))].sort();
    if (dcs.length < 2) return `<button class="btn-secondary" onclick="rollbackChange('${escJs(changeId)}')">Roll Back</button>`;
    return dcs.map(dc => `<button class="btn-secondary" onclick="rollbackChange('${escJs(changeId)}',null,'${escJs(dc)}')">Roll Back ${esc(dc)}</button>`).join('');
}

async function rollbackChange(changeId, environment = null, datacenter = null) {
    const where = (environment ? ` on ${targetLabel(environment)}` : '') + (datacenter ? ` in ${datacenter}` : '');
    if (!confirm(`Roll back the last successful deployment of ${changeId}${where}?\n\nThis runs the rollback playbook against the same target.`)) return;
    try {
        const params = new URLSearchParams();
        if (environment) params.set('environment', environment);
        if (datacenter) params.set('datacenter', datacenter);
        const qs = params.toString() ? `?${params}` : '';
        const response = await fetch(`/api/changes/${encodeURIComponent(changeId)}/rollback${qs}`, { method: 'POST' });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            alert(`Rollback failed: ${body.detail || response.status}`);
            return;
        }
        alert(`Rollback started: ${body.deployment_id || 'queued'}`);
        showChangeDetails(changeId);
    } catch (e) {
        alert(`Rollback failed: ${e.message}`);
    }
}

// Receptor Node Management functions
let editingNodeId = null;

async function loadReceptorNodes() {
    try {
        const datacenterFilter = document.getElementById('filter-datacenter')?.value || '';
        const statusFilter = document.getElementById('filter-node-status')?.value || '';
        
        let url = '/api/plugins/ansible_receptor/nodes';
        const params = new URLSearchParams();
        if (datacenterFilter) params.append('datacenter', datacenterFilter);
        if (statusFilter) params.append('status', statusFilter);
        if (params.toString()) url += `?${params}`;
        
        const response = await fetch(url, { credentials: 'include' });
        if (!response.ok) throw new Error('Failed to load nodes');
        const nodes = await response.json();
        
        displayReceptorNodes(nodes);
    } catch (error) {
        console.error('Error loading receptor nodes:', error);
    }
}

function displayReceptorNodes(nodes) {
    const container = document.getElementById('receptor-nodes-list');
    if (!container) return;
    
    if (nodes.length === 0) {
        container.innerHTML = '<div class="no-data">No receptor nodes configured</div>';
        return;
    }
    
    container.innerHTML = nodes.map(node => `
        <div class="receptor-node-item">
            <div class="node-header">
                <span class="node-id">${esc(node.node_id)}</span>
                <span class="status-badge status-${esc(node.status)}">${esc(statusText(node.status))}</span>
            </div>
            <div class="node-details">
                <div class="node-name">${esc(node.node_name)}</div>
                <div class="node-meta">
                    <span><strong>Datacenter:</strong> ${esc(node.datacenter)}</span>
                    <span><strong>Address:</strong> ${esc(node.address)}</span>
                    ${node.capabilities ? `<span><strong>Capabilities:</strong> ${esc(node.capabilities.join(', '))}</span>` : ''}
                </div>
            </div>
            <div class="node-actions">
                <button class="btn-sm" onclick="editReceptorNode('${escJs(node.node_id)}')">Edit</button>
                <button class="btn-sm btn-danger" onclick="deleteReceptorNode('${escJs(node.node_id)}')">Delete</button>
            </div>
        </div>
    `).join('');
}

async function loadDatacenters() {
    try {
        const response = await fetch('/api/plugins/ansible_receptor/datacenters', { credentials: 'include' });
        if (!response.ok) return;
        const data = await response.json();
        
        // Update datacenter filter
        const filterSelect = document.getElementById('filter-datacenter');
        if (filterSelect && data.datacenters) {
            data.datacenters.forEach(dc => {
                const option = document.createElement('option');
                option.value = dc;
                option.textContent = dc;
                filterSelect.appendChild(option);
            });
        }
        
        // Update deployment modal datacenter select
        const deploymentDcSelect = document.getElementById('deployment-datacenter');
        if (deploymentDcSelect && data.datacenters) {
            // Clear existing options except default
            deploymentDcSelect.innerHTML = '<option value="">Default</option>';
            data.datacenters.forEach(dc => {
                const option = document.createElement('option');
                option.value = dc;
                option.textContent = dc;
                deploymentDcSelect.appendChild(option);
            });
        }
    } catch (error) {
        console.error('Error loading datacenters:', error);
    }
}

async function loadNodesForDatacenter() {
    const datacenter = document.getElementById('deployment-datacenter')?.value;
    const nodeSelect = document.getElementById('deployment-target-node');
    if (!nodeSelect) return;
    
    // Reset to default
    nodeSelect.innerHTML = '<option value="">Default Node</option>';
    
    if (!datacenter) return;
    
    try {
        const response = await fetch(`/api/plugins/ansible_receptor/nodes?datacenter=${datacenter}`, { credentials: 'include' });
        if (!response.ok) return;
        const nodes = await response.json();
        
        nodes.forEach(node => {
            if (node.status === 'active') {
                const option = document.createElement('option');
                option.value = node.node_id;
                option.textContent = `${esc(node.node_name)} (${esc(node.node_id)})`;
                nodeSelect.appendChild(option);
            }
        });
    } catch (error) {
        console.error('Error loading nodes for datacenter:', error);
    }
}

function openReceptorNodeModal() {
    editingNodeId = null;
    document.getElementById('node-modal-title').textContent = 'Add Receptor Node';
    document.getElementById('node-id').value = '';
    document.getElementById('node-id').disabled = false;
    document.getElementById('node-name').value = '';
    document.getElementById('node-datacenter').value = '';
    document.getElementById('node-address').value = '';
    document.getElementById('node-capabilities').value = '';
    document.getElementById('node-metadata').value = '';
    
    const modal = document.getElementById('receptor-node-modal');
    if (modal) {
        modal.style.display = 'flex';
        // Close modal when clicking backdrop
        modal.onclick = function(e) {
            if (e.target === modal) closeReceptorNodeModal();
        };
    }
}

function closeReceptorNodeModal() {
    const modal = document.getElementById('receptor-node-modal');
    if (modal) modal.style.display = 'none';
    editingNodeId = null;
}

async function editReceptorNode(nodeId) {
    editingNodeId = nodeId;
    
    try {
        const response = await fetch(`/api/plugins/ansible_receptor/nodes/${nodeId}`, { credentials: 'include' });
        if (!response.ok) throw new Error('Failed to load node');
        const node = await response.json();
        
        document.getElementById('node-modal-title').textContent = 'Edit Receptor Node';
        document.getElementById('node-id').value = node.node_id;
        document.getElementById('node-id').disabled = true;
        document.getElementById('node-name').value = node.node_name;
        document.getElementById('node-datacenter').value = node.datacenter;
        document.getElementById('node-address').value = node.address;
        document.getElementById('node-capabilities').value = node.capabilities ? node.capabilities.join(', ') : '';
        document.getElementById('node-metadata').value = node.node_metadata ? JSON.stringify(node.node_metadata, null, 2) : '';
        
        const modal = document.getElementById('receptor-node-modal');
        if (modal) {
            modal.style.display = 'flex';
            // Close modal when clicking backdrop
            modal.onclick = function(e) {
                if (e.target === modal) closeReceptorNodeModal();
            };
        }
    } catch (error) {
        alert(`Error loading node: ${error.message}`);
    }
}

async function submitReceptorNode() {
    const nodeId = document.getElementById('node-id').value.trim();
    const nodeName = document.getElementById('node-name').value.trim();
    const datacenter = document.getElementById('node-datacenter').value.trim();
    const address = document.getElementById('node-address').value.trim();
    const capabilitiesText = document.getElementById('node-capabilities').value.trim();
    const metadataText = document.getElementById('node-metadata').value.trim();
    
    if (!nodeId || !nodeName || !datacenter || !address) {
        alert('Please fill in all required fields');
        return;
    }
    
    const capabilities = capabilitiesText ? capabilitiesText.split(',').map(c => c.trim()) : null;
    let metadata = null;
    if (metadataText) {
        try {
            metadata = JSON.parse(metadataText);
        } catch (e) {
            alert('Invalid JSON in metadata field');
            return;
        }
    }
    
    const payload = {
        node_id: nodeId,
        node_name: nodeName,
        datacenter: datacenter,
        address: address,
        capabilities: capabilities,
        node_metadata: metadata
    };
    
    try {
        const url = editingNodeId ? `/api/plugins/ansible_receptor/nodes/${editingNodeId}` : '/api/plugins/ansible_receptor/nodes';
        const method = editingNodeId ? 'PUT' : 'POST';
        
        const response = await fetch(url, {
            method: method,
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify(payload)
        });
        
        if (!response.ok) {
            const error = await response.text();
            throw new Error(error);
        }
        
        closeReceptorNodeModal();
        loadReceptorNodes();
        loadDatacenters();
        alert(editingNodeId ? 'Node updated successfully' : 'Node added successfully');
    } catch (error) {
        alert(`Error saving node: ${error.message}`);
    }
}

async function deleteReceptorNode(nodeId) {
    if (!confirm(`Are you sure you want to delete node ${nodeId}?`)) return;
    
    try {
        const response = await fetch(`/api/plugins/ansible_receptor/nodes/${nodeId}`, {
            method: 'DELETE',
            credentials: 'include'
        });
        
        if (!response.ok) {
            const error = await response.text();
            throw new Error(error);
        }
        
        loadReceptorNodes();
        loadDatacenters();
        alert('Node deleted successfully');
    } catch (error) {
        alert(`Error deleting node: ${error.message}`);
    }
}

// Terraform Executor Management functions
async function loadTerraformExecutors() {
    try {
        const response = await fetch('/api/plugins/terraform_executor/executors', { credentials: 'include' });
        if (!response.ok) throw new Error('Failed to load terraform executors');
        const executors = await response.json();
        
        displayTerraformExecutors(executors);
    } catch (error) {
        console.error('Error loading terraform executors:', error);
    }
}

function displayTerraformExecutors(executors) {
    const container = document.getElementById('terraform-executors-list');
    if (!container) return;
    
    if (executors.length === 0) {
        container.innerHTML = '<div class="no-data">No terraform executors configured</div>';
        return;
    }
    
    container.innerHTML = executors.map(executor => `
        <div class="receptor-node-item">
            <div class="node-details">
                <div class="node-header">
                    <span class="node-id">${esc(executor.executor_id)}</span>
                    <span class="status-badge status-${esc(executor.status)}">${esc(statusText(executor.status))}</span>
                </div>
                <div class="node-name">${esc(executor.executor_name)}</div>
                <div class="node-meta">
                    <span>${esc(executor.address)}</span>
                    <span>Added: ${utcDate(executor.created_at).toLocaleString()}</span>
                </div>
            </div>
            <div class="node-actions">
                <button class="btn-sm" onclick="executeTerraform('${escJs(executor.executor_id)}')">▶️ Execute</button>
                <button class="btn-sm btn-danger" onclick="deleteTerraformExecutor('${escJs(executor.executor_id)}')">Delete</button>
            </div>
        </div>
    `).join('');
}

async function loadTerraformExecutions() {
    try {
        const response = await fetch('/api/plugins/terraform_executor/executions', { credentials: 'include' });
        if (!response.ok) throw new Error('Failed to load terraform executions');
        const executions = await response.json();
        
        displayTerraformExecutions(executions);
    } catch (error) {
        console.error('Error loading terraform executions:', error);
    }
}

function displayTerraformExecutions(executions) {
    const container = document.getElementById('terraform-executions-list');
    if (!container) return;
    
    if (executions.length === 0) {
        container.innerHTML = '<div class="no-data">No terraform executions yet</div>';
        return;
    }
    
    container.innerHTML = executions.map(exec => `
        <div class="deployment-item">
            <div class="deployment-header">
                <span class="deployment-id">${esc(exec.execution_id)}</span>
                <span class="status-badge status-${esc(exec.status)}">${esc(statusText(exec.status))}</span>
            </div>
            <div class="deployment-meta">
                <span>Command: ${esc(exec.command)}</span>
                <span>Executor: ${esc(exec.executor_id)}</span>
                ${exec.workspace ? `<span>Workspace: ${esc(exec.workspace)}</span>` : ''}
                <span>${utcDate(exec.created_at).toLocaleString()}</span>
            </div>
        </div>
    `).join('');
}

async function executeTerraform(executorId) {
    const command = prompt('Enter terraform command (plan/apply/destroy):', 'plan');
    if (!command) return;
    
    if (!['plan', 'apply', 'destroy'].includes(command.toLowerCase())) {
        alert('Invalid command. Must be: plan, apply, or destroy');
        return;
    }
    
    try {
        const response = await fetch('/api/plugins/terraform_executor/execute', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            credentials: 'include',
            body: JSON.stringify({
                executor_id: executorId,
                command: command.toLowerCase(),
                variables: {}
            })
        });
        
        if (!response.ok) {
            const error = await response.text();
            throw new Error(error);
        }
        
        const execution = await response.json();
        alert(`OpenTofu ${command} execution started: ${execution.execution_id}`);
        loadTerraformExecutions();
    } catch (error) {
        alert(`Error executing terraform: ${error.message}`);
    }
}

async function deleteTerraformExecutor(executorId) {
    if (!confirm(`Are you sure you want to delete executor ${executorId}?`)) return;
    
    try {
        const response = await fetch(`/api/plugins/terraform_executor/executors/${executorId}`, {
            method: 'DELETE',
            credentials: 'include'
        });
        
        if (!response.ok) {
            const error = await response.text();
            throw new Error(error);
        }
        
        loadTerraformExecutors();
        alert('Executor deleted successfully');
    } catch (error) {
        alert(`Error deleting executor: ${error.message}`);
    }
}

// Fetch current user info
async function getCurrentUser() {
    console.log('🔍 Fetching current user from /api/user...');
    try {
        const response = await fetch('/api/user', { credentials: 'include' });
        console.log('🔍 Response status:', response.status);
        if (!response.ok) {
            console.warn('⚠️ User fetch failed with status:', response.status);
            return null;
        }
        const user = await response.json();
        console.log('✅ User fetched successfully:', user);
        currentUsername = user.username;
        return user;
    } catch (error) {
        console.error('❌ Error fetching user:', error);
        return null;
    }
}

// Section management
function showSection(sectionName) {
    // Dashboard shows changes section
    if (sectionName === 'dashboard') {
        sectionName = 'changes';
    }
    
    // Hide all sections
    const sections = ['changes-section', 'repo-config-section', 'mr-tracking-section',
                      'receptor-nodes-section', 'terraform-executor-section',
                      'ingest-section', 'facts-section', 'apis-section', 'audit-log-section', 'notifications-section',
                      'settings-section', 'security-section', 'releases-section'];
    sections.forEach(id => {
        const section = document.getElementById(id);
        if (section) section.style.display = 'none';
    });
    document.querySelectorAll('.plugin-section').forEach(section => { section.style.display = 'none'; });
    
    if (sectionName === 'repositories') {
        const repoConfig = document.getElementById('repo-config-section');
        const mrTracking = document.getElementById('mr-tracking-section');
        if (repoConfig) repoConfig.style.display = 'block';
        if (mrTracking) mrTracking.style.display = 'block';
        loadRepositoryConfigs();
        loadMRTracking();
    } else {
        // Show requested section
        const targetSection = document.getElementById(`${sectionName}-section`);
        if (targetSection) {
            targetSection.style.display = (sectionName === 'changes') ? 'grid' : 'block';
            
            // Load data for the section
            if (sectionName === 'changes') {
                loadChanges();
            } else if (sectionName === 'receptor-nodes') {
                loadDatacenters();
                loadReceptorNodes();
            } else if (sectionName === 'terraform-executor') {
                loadTerraformExecutors();
                loadTerraformExecutions();
            } else if (sectionName === 'audit-log') {
                loadAuditLog();
                loadDeploymentLedger();
            } else if (sectionName === 'ingest') {
                loadPlans();
            } else if (sectionName === 'apis') {
                loadApis();
            } else if (sectionName === 'facts') {
                if (!factsModal.changeId) loadFactsPage();
            } else if (pluginPages.has(sectionName)) {
                pluginPages.get(sectionName).show();
            } else if (sectionName === 'notifications') {
                loadNotificationsConfig();
            } else if (sectionName === 'settings') {
                loadSettings();
            } else if (sectionName === 'security') {
                loadSecurityOverview();
            } else if (sectionName === 'releases') {
                loadReleases();
            }
        }
    }
    
    // The filters and Refresh above the content belong to the change list.
    const toolbar = document.querySelector('.app-main .toolbar');
    if (toolbar) toolbar.style.display = (sectionName === 'changes') ? '' : 'none';

    // Also show/hide stats based on section
    const statsGrid = document.getElementById('stats-grid');
    if (statsGrid) {
        statsGrid.style.display = (sectionName === 'changes') ? 'grid' : 'none';
    }
    
    // Update page title
    const pageTitle = document.querySelector('.page-title');
    const pageSubtitle = document.querySelector('.page-subtitle');
    if (pageTitle) {
        const titles = {
            'changes': 'Infrastructure Changes',
            'receptor-nodes': 'Receptor Nodes',
            'terraform-executor': 'OpenTofu Executor',
            'repositories': 'Repository & Pipeline Config',
            'ingest': 'Tofu Plan Ingest',
            'audit-log': 'Audit Log',
            'notifications': 'System Notifications',
            'settings': 'Compliance & Settings',
            'security': 'Security',
            'releases': 'Signed Releases',
            'facts': 'Ansible Facts Viz'
        };
        const page = pluginPages.get(sectionName);
        pageTitle.textContent = titles[sectionName] || (page && page.title) || 'Infrastructure Overview';
    }
    if (pageSubtitle) {
        const subtitles = {
            'changes': 'Monitor and manage infrastructure changes across all environments',
            'receptor-nodes': 'Manage Ansible Receptor nodes for deployment',
            'terraform-executor': 'Manage OpenTofu executors and executions',
            'repositories': 'Configure VCS repositories and track merge request approval gates',
            'ingest': 'Submit OpenTofu (or Terraform) and Ansible plan outputs linked to a change',
            'audit-log': 'Immutable record of all user and system actions',
            'notifications': 'Configure Slack, Microsoft Teams, and Email alert notification channels',
            'settings': 'Manage OPA policies, view templates, and generate release documentation',
            'security': 'Security scan results of every change, compared with CISA KEV, Exploit-DB, EPSS and OSV',
            'releases': 'Every release notes document signed with a hardware security key, its signatures checked again',
            'facts': 'Every host\'s facts before and after each deployment, what a change will alter, and LLDP topology'
        };
        const page = pluginPages.get(sectionName);
        pageSubtitle.textContent = subtitles[sectionName] || (page && page.subtitle) || '';
    }
}

function setupRoleBasedUI(userRole) {
    currentUserRole = userRole;
    console.log('🔧 setupRoleBasedUI called with role:', userRole);
    
    // Show/hide nav items based on role
    if (userRole === 'admin') {
        const navNodes = document.getElementById('nav-nodes');
        const navTerraform = document.getElementById('nav-terraform');
        const navRepositories = document.getElementById('nav-repositories');
        const navIngest = document.getElementById('nav-ingest');
        const navNotifications = document.getElementById('nav-notifications');
        
        console.log('🔧 Admin nav items found:', { 
            navNodes: !!navNodes, 
            navTerraform: !!navTerraform,
            navRepositories: !!navRepositories,
            navIngest: !!navIngest,
            navNotifications: !!navNotifications
        });
        
        if (navNodes) navNodes.style.display = 'flex';
        if (navTerraform) navTerraform.style.display = 'flex';
        if (navRepositories) navRepositories.style.display = 'flex';
        if (navIngest) navIngest.style.display = 'flex';
        if (navNotifications) navNotifications.style.display = 'flex';
        
        console.log('✅ Admin nav items should now be visible');
    } else if (userRole === 'auditor') {
        // Auditors read everything admins read and change nothing: the admin pages
        // are shown, their buttons that change something are hidden (styles.css,
        // body.role-auditor), and the notification settings are read-only.
        ['nav-nodes', 'nav-terraform', 'nav-repositories', 'nav-notifications'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.style.display = 'flex';
        });
        document.body.classList.add('role-auditor');
        document.querySelectorAll('#notifications-section input, #notifications-section select')
            .forEach(el => { el.disabled = true; });
    } else if (userRole === 'editor') {
        const navIngest = document.getElementById('nav-ingest');
        console.log('🔧 Editor: navIngest found:', !!navIngest);
        if (navIngest) navIngest.style.display = 'flex';
    } else {
        console.log('👁️ Viewer role: no additional nav items shown');
    }

    // Actions the API refuses to viewers (e.g. the release sync, editor+).
    if (userRole !== 'admin' && userRole !== 'editor') {
        document.querySelectorAll('.editor-only').forEach(el => { el.style.display = 'none'; });
    }
}

// Initialize when DOM is ready
// Without DIFFPLANE_ENV=PRODUCTION the installation is in development mode: unsigned
// approvals and deployment orders are accepted. Say so on every page, linking to what
// is switched off, so it is never mistaken for production.
async function showEnvironmentBanner() {
    try {
        const response = await fetch('/api/health');
        const { environment } = await response.json();
        if (!environment || environment === 'production') return;
        const banner = document.createElement('div');
        banner.className = 'environment-banner';
        banner.setAttribute('role', 'status');
        const link = document.createElement('a');
        link.href = '/static/development-mode.html';
        link.textContent = 'DEVELOPMENT MODE!';
        link.title = `DIFFPLANE_ENV=${environment}: see what is not active in development mode`;
        banner.appendChild(link);
        document.body.prepend(banner);
    } catch (e) {
        console.warn('Could not read the installation environment', e);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    showEnvironmentBanner();
    performance.mark('dom-ready');
    const domReadyTime = performance.now() - PAGE_LOAD_START;
    console.log(`⏱️ [${domReadyTime.toFixed(2)}ms] 🚀 DOM Content Loaded`);
    
    // Hide loading screen immediately
    const loadingScreen = document.getElementById('loading-screen');
    if (loadingScreen) {
        loadingScreen.style.display = 'none';
        const hideLoadingTime = performance.now() - PAGE_LOAD_START;
        console.log(`⏱️ [${hideLoadingTime.toFixed(2)}ms] ✅ Loading screen hidden`);
    }
    
    // Check if we're on the main app (logged in)
    const mainApp = document.getElementById('main-app');
    const loginScreen = document.getElementById('login-screen');
    
    if (loginScreen && loginScreen.style.display !== 'none') {
        performance.mark('login-visible');
        const loginVisibleTime = performance.now() - PAGE_LOAD_START;
        console.log(`⏱️ [${loginVisibleTime.toFixed(2)}ms] 🎯 LOGIN FORM VISIBLE TO USER`);
        console.log(`%c══════════════════════════════════════════════════`, 'color: green; font-weight: bold');
        console.log(`%c LOGIN READY IN: ${loginVisibleTime.toFixed(2)}ms`, 'color: green; font-size: 16px; font-weight: bold');
        console.log(`%c══════════════════════════════════════════════════`, 'color: green; font-weight: bold');
    }
    
    debugLog('🔍 Checking main-app element', { found: !!mainApp, visible: mainApp?.style.display !== 'none' });
    if (mainApp && mainApp.style.display !== 'none') {
        debugLog('✅ Main app is visible, loading initial data...');
        // Load initial data
        loadChanges();
        watchReleaseSync();
        
        // Set up refresh button
        const refreshBtn = document.getElementById('refresh-button');
        if (refreshBtn) {
            refreshBtn.addEventListener('click', loadChanges);
        }
        
        // Set up filter listeners
        ['filter-env', 'filter-status', 'filter-risk'].forEach(id => {
            const element = document.getElementById(id);
            if (element) {
                element.addEventListener('change', filterChanges);
            }
        });
        
        // Set up receptor node listeners
        const addNodeBtn = document.getElementById('add-node-button');
        if (addNodeBtn) {
            addNodeBtn.addEventListener('click', openReceptorNodeModal);
        }
        
        ['filter-datacenter', 'filter-node-status'].forEach(id => {
            const element = document.getElementById(id);
            if (element) {
                element.addEventListener('change', loadReceptorNodes);
            }
        });
        
        // Set up navigation
        setupNavigation();
        loadPluginPages().then(updateNavSections);
        setupSidebarResizer();
        applyTheme(document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');
        
        // Setup role-based UI with actual user role
        console.log('🚀 Initializing role-based UI...');
        getCurrentUser().then(user => {
            console.log('🚀 getCurrentUser resolved with:', user);
            if (user && user.role) {
                console.log('✅ Setting up UI for role:', user.role);
                setupRoleBasedUI(user.role);
                updateNavSections();
            } else {
                // Default to viewer if no user info
                console.warn('⚠️ No user info, defaulting to viewer role');
                setupRoleBasedUI('viewer');
            }
        }).catch(error => {
            console.error('❌ Error in getCurrentUser promise:', error);
            setupRoleBasedUI('viewer');
        });
        
        // Show dashboard by default
        showSection('dashboard');
    }

// Setup navigation
// A sidebar heading is shown only when the user can see an item under it.
function updateNavSections() {
    document.querySelectorAll('.sidebar-nav .nav-section').forEach(head => {
        let el = head.nextElementSibling, visible = false;
        while (el && !el.classList.contains('nav-section')) {
            if (el.style.display !== 'none') visible = true;
            el = el.nextElementSibling;
        }
        head.style.display = visible ? '' : 'none';
    });
}

function setupNavigation() {
    const navItems = {
        'nav-dashboard': 'dashboard',
        'nav-changes': 'changes',
        'nav-nodes': 'receptor-nodes',
        'nav-terraform': 'terraform-executor',
        'nav-repositories': 'repositories',
        'nav-ingest': 'ingest',
        'nav-facts': 'facts',
        'nav-apis': 'apis',
        'nav-notifications': 'notifications',
        'nav-audit-log': 'audit-log',
        'nav-settings': 'settings',
        'nav-security': 'security',
        'nav-releases': 'releases'
    };
    
    Object.entries(navItems).forEach(([navId, section]) => {
        const navItem = document.getElementById(navId);
        if (navItem) bindNavItem(navItem, section);
    });
}
});

function bindNavItem(navItem, section) {
    navItem.addEventListener('click', (e) => {
        e.preventDefault();
        // Update active state
        document.querySelectorAll('.nav-item').forEach(item => {
            item.classList.remove('active');
        });
        navItem.classList.add('active');
        // Show section
        showSection(section);
    });
}

// --- Plugin pages ------------------------------------------------------------
// A plugin with a web/manifest.json (see plugins/base.py) adds a page: its
// markup goes into a new <section id="<id>-section">, a nav item is added
// under the manifest's group, and its scripts and styles are loaded. The
// page's script calls registerPluginPage(id, { show }) to say what to load
// when the page is opened. A disabled plugin is not listed, so its page is
// not added at all.
const pluginPages = new Map();   // section id -> { title, subtitle, show }

function registerPluginPage(id, hooks) {
    const page = pluginPages.get(id);
    if (page) Object.assign(page, hooks);
}

function loadPluginAsset(tag, attrs) {
    return new Promise((resolve, reject) => {
        const el = Object.assign(document.createElement(tag), attrs);
        el.onload = resolve;
        el.onerror = () => reject(new Error(`Could not load ${attrs.src || attrs.href}`));
        document.head.appendChild(el);
    });
}

async function loadPluginPages() {
    let listing;
    try {
        const response = await fetch('/api/plugins');
        if (!response.ok) return;
        listing = await response.json();
    } catch (e) {
        console.error('Could not list plugins:', e);
        return;
    }
    const anchor = document.getElementById('security-section');
    for (const plugin of listing.plugins || []) {
        const ui = plugin.ui;
        if (!ui || !ui.section || document.getElementById(`${ui.section}-section`)) continue;
        try {
            await Promise.all(ui.styles.map(href => loadPluginAsset('link', { rel: 'stylesheet', href })));
            const section = document.createElement('section');
            section.id = `${ui.section}-section`;
            section.className = 'plugin-section';
            section.style.display = 'none';
            if (ui.html) {
                const response = await fetch(ui.html);
                if (!response.ok) throw new Error(`Could not load ${ui.html}`);
                section.innerHTML = await response.text();
            }
            anchor.parentNode.insertBefore(section, anchor);
            pluginPages.set(ui.section, { title: ui.nav.title || ui.nav.label, subtitle: ui.nav.subtitle || '', show() {} });
            for (const src of ui.scripts) await loadPluginAsset('script', { src });
            addPluginNavItem(ui);
        } catch (e) {
            console.error(`Plugin ${plugin.name} page failed to load:`, e);
        }
    }
}

function addPluginNavItem(ui) {
    const nav = document.querySelector('.sidebar-nav');
    const item = document.createElement('a');
    item.href = '#';
    item.id = `nav-${ui.section}`;
    item.className = 'nav-item';
    item.innerHTML = `<span class="nav-icon"><svg class="icon" aria-hidden="true"><use href="#${esc(ui.nav.icon || 'i-layers')}"/></svg></span>
        <span class="nav-label">${esc(ui.nav.label || ui.section)}</span>`;
    // At the top of its group, or at the end of the menu when the group is not there.
    const group = [...nav.querySelectorAll('.nav-section')].find(h => h.textContent.trim() === ui.nav.group);
    if (group) group.after(item); else nav.appendChild(item);
    bindNavItem(item, ui.section);
}

// ============================================================
// Repository & VCS Connection Configurations
// ============================================================
let currentMRTab = 'gitlab';

function switchMRTab(tab) {
    currentMRTab = tab;
    document.getElementById('mr-tab-gitlab').className = tab === 'gitlab' ? 'btn-primary-small' : 'btn-secondary-small';
    document.getElementById('mr-tab-github').className = tab === 'github' ? 'btn-primary-small' : 'btn-secondary-small';
    loadMRTracking();
}

function openAddConnectionModal() {
    document.getElementById('connection-error').textContent = '';
    document.getElementById('connection-name').value = '';
    document.getElementById('connection-platform').value = 'gitlab';
    document.getElementById('connection-url').value = 'https://gitlab.com';
    document.getElementById('connection-token').value = '';
    document.getElementById('add-connection-modal').style.display = 'block';
}

function closeAddConnectionModal() {
    document.getElementById('add-connection-modal').style.display = 'none';
}

function updateConnectionUrlPlaceholder() {
    const platform = document.getElementById('connection-platform').value;
    document.getElementById('connection-url').value = platform === 'gitlab' ? 'https://gitlab.com' : 'https://api.github.com';
}

async function submitAddConnection() {
    const name = document.getElementById('connection-name').value.trim();
    const platform = document.getElementById('connection-platform').value;
    const url = document.getElementById('connection-url').value.trim();
    const token = document.getElementById('connection-token').value.trim();

    if (!name || !url || !token) {
        document.getElementById('connection-error').textContent = 'Please fill out all fields.';
        return;
    }

    const payload = {
        connection_name: name,
        gitlab_url: url,
        github_url: url,
        access_token: token
    };

    const endpoint = `/api/plugins/${platform === 'gitlab' ? 'gitlab_cicd' : 'github_actions'}/connections`;

    try {
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (response.ok) {
            closeAddConnectionModal();
            loadRepositoryConfigs();
        } else {
            const err = await response.json();
            document.getElementById('connection-error').textContent = err.detail || 'Failed to save connection';
        }
    } catch (e) {
        document.getElementById('connection-error').textContent = e.message;
    }
}

function openAddRepoModal() {
    document.getElementById('repo-error').textContent = '';
    document.getElementById('repo-identifier').value = '';
    document.getElementById('repo-auto-approve').value = '';
    document.getElementById('repo-require-approval').checked = true;
    document.getElementById('add-repo-modal').style.display = 'block';
    loadConnectionsForRepoSelect();
}

function closeAddRepoModal() {
    document.getElementById('add-repo-modal').style.display = 'none';
}

async function loadConnectionsForRepoSelect() {
    const platform = document.getElementById('repo-platform-select').value;
    const select = document.getElementById('repo-connection-select');
    if (!select) return;
    select.innerHTML = '<option value="">Loading...</option>';

    try {
        const response = await fetch(`/api/plugins/${platform === 'gitlab' ? 'gitlab_cicd' : 'github_actions'}/connections`);
        if (response.ok) {
            const connections = await response.json();
            if (connections.length === 0) {
                select.innerHTML = '<option value="">No connections configured</option>';
                return;
            }
            select.innerHTML = connections.map(c => `<option value="${esc(c.id)}">${esc(c.connection_name)} (${esc(c.gitlab_url || c.github_url)})</option>`).join('');
        }
    } catch (e) {
        select.innerHTML = '<option value="">Error loading connections</option>';
    }
}

async function submitAddRepo() {
    const platform = document.getElementById('repo-platform-select').value;
    const connectionId = document.getElementById('repo-connection-select').value;
    const identifier = document.getElementById('repo-identifier').value.trim();
    const autoApprove = document.getElementById('repo-auto-approve').value.trim();
    const requireApproval = document.getElementById('repo-require-approval').checked;

    if (!connectionId || !identifier) {
        document.getElementById('repo-error').textContent = 'Please fill out all fields.';
        return;
    }

    const autoApproveList = autoApprove ? autoApprove.split(',').map(p => p.trim()).filter(Boolean) : [];

    // Name, path and default branch come from the platform, not from this form.
    let payload, endpoint;
    if (platform === 'gitlab') {
        // The API resolves an ID, a group/project path or a project URL.
        payload = {
            connection_id: parseInt(connectionId),
            project: identifier,
            require_approval: requireApproval,
            auto_approve_patterns: autoApproveList
        };
        endpoint = '/api/plugins/gitlab_cicd/projects';
    } else {
        // Accept owner/repo or https://github.com/owner/repo(.git).
        const parts = identifier.replace(/^https?:\/\/[^/]+\//, '').replace(/\.git$/, '').split('/').filter(Boolean);
        if (parts.length < 2) {
            document.getElementById('repo-error').textContent = 'Enter the repository as owner/repo or its URL.';
            return;
        }
        payload = {
            connection_id: parseInt(connectionId),
            owner: parts[0],
            repo_name: parts[1],
            require_approval: requireApproval,
            auto_approve_patterns: autoApproveList
        };
        endpoint = '/api/plugins/github_actions/repositories';
    }

    try {
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (response.ok) {
            closeAddRepoModal();
            loadRepositoryConfigs();
        } else {
            const err = await response.json();
            // Validation errors (422) carry a list, which would render as [object Object].
            const detail = Array.isArray(err.detail) ? err.detail.map(d => d.msg).join('; ') : err.detail;
            document.getElementById('repo-error').textContent = detail || 'Failed to monitor repository';
            // Already monitored: the list behind the modal may predate it, so refresh it.
            if (response.status === 409) loadRepositoryConfigs();
        }
    } catch (e) {
        document.getElementById('repo-error').textContent = e.message;
    }
}

// --- Per-repository deploy settings (services/deploy_config.py) ---------------

// Fields per executor: [key, label, kind, placeholder, default]. kind: text | json | select:<a>|<b> | bool
const DEPLOY_FIELDS = {
    ansible: [
        ['playbook', 'Playbook (path in the repository) *', 'text', 'site.yml'],
        ['inventory', 'Inventory (path in the repository)', 'text', 'inventories/production/hosts.ini'],
        ['limit', 'Limit', 'text', 'webservers'],
        ['target_node_id', 'Receptor node', 'text', 'default node'],
        ['galaxy_requirements', 'Galaxy requirements file', 'text', 'requirements.yml'],
        ['extra_vars', 'Extra variables (JSON)', 'json', '{"key": "value"}'],
    ],
    task: [
        ['task', 'Task *', 'text', 'deploy-keycloak-production'],
        ['taskfile', 'Taskfile (path in the repository)', 'text', 'Taskfile.yml'],
        ['dir', 'Run in directory', 'text', '.'],
        ['vars', 'Task variables (JSON, passed as NAME=value)', 'json', '{"INVENTORY": "inventories/servers"}'],
        ['assume_yes', 'Answer Taskfile prompts with yes (the approval is the confirmation)', 'bool', '', true],
        ['target_node_id', 'Receptor node', 'text', 'default node'],
        ['galaxy_requirements', 'Galaxy requirements file', 'text', 'requirements.yml'],
    ],
    terraform: [
        ['working_dir', 'Working directory', 'text', '.'],
        ['command', 'Command', 'select:apply|plan', ''],
        ['workspace', 'Workspace', 'text', 'production'],
        ['executor_id', 'OpenTofu executor', 'text', 'default executor'],
        ['variables', 'Variables (JSON)', 'json', '{"region": "eu-west-1"}'],
    ],
    argocd: [
        ['application', 'Application *', 'text', 'my-app'],
        ['prune', 'Prune resources no longer in Git', 'bool', ''],
    ],
};

let currentDeployConfigRepo = null;

function renderDeployConfigFields(values = {}) {
    const executor = document.getElementById('deploy-config-executor').value;
    document.getElementById('deploy-config-fields').innerHTML = DEPLOY_FIELDS[executor].map(([key, label, kind, placeholder, fallback]) => {
        const id = `deploy-field-${key}`;
        const value = key in values ? values[key] : fallback;
        if (kind === 'bool') {
            return `<div class="form-group"><label style="display:flex; gap:8px; align-items:center;"><input type="checkbox" id="${id}" ${value ? 'checked' : ''}> ${esc(label)}</label></div>`;
        }
        if (kind.startsWith('select:')) {
            const options = kind.slice(7).split('|');
            return `<div class="form-group"><label for="${id}">${esc(label)}</label><select id="${id}" class="filter-select">
                <option value="">(inherit / default)</option>
                ${options.map(o => `<option value="${esc(o)}" ${value === o ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select></div>`;
        }
        if (kind === 'json') {
            const text = value && Object.keys(value).length ? JSON.stringify(value, null, 2) : '';
            return `<div class="form-group"><label for="${id}">${esc(label)}</label><textarea id="${id}" rows="3" placeholder='${esc(placeholder)}'>${esc(text)}</textarea></div>`;
        }
        return `<div class="form-group"><label for="${id}">${esc(label)}</label><input type="text" id="${id}" value="${esc(value || '')}" placeholder="${esc(placeholder)}"></div>`;
    }).join('');
}

async function openDeployConfigModal(repository) {
    currentDeployConfigRepo = repository;
    document.getElementById('deploy-config-repo').textContent = repository;
    document.getElementById('deploy-config-error').textContent = '';
    document.getElementById('deploy-config-env').value = '*';
    document.getElementById('deploy-config-executor').value = 'ansible';
    renderDeployConfigFields();
    document.getElementById('deploy-config-modal').style.display = 'flex';
    document.getElementById('deploy-perm-error').textContent = '';
    await Promise.all([loadDeployConfigs(), loadDeployPermissions()]);
}

let loadedDeployPermissions = [];

async function loadDeployPermissions() {
    const list = document.getElementById('deploy-permission-list');
    const response = await fetch(`/api/deploy-permissions?repository=${encodeURIComponent(currentDeployConfigRepo)}`);
    loadedDeployPermissions = response.ok ? await response.json() : [];
    list.innerHTML = loadedDeployPermissions.length === 0
        ? '<p style="color:var(--text-muted);">No rule: editors and admins may deploy.</p>'
        : `<table style="width:100%; border-collapse:collapse; font-size:0.85rem; margin-bottom:8px;">
            <tbody>${loadedDeployPermissions.map(p => `
                <tr style="border-bottom:1px solid var(--border);">
                    <td style="padding:6px;"><strong>${p.environment === '*' ? 'default (*)' : esc(p.environment)}</strong></td>
                    <td style="padding:6px;">${esc(p.min_role)} or higher${p.users.length ? ` · only ${p.users.map(esc).join(', ')}` : ''}</td>
                    <td style="padding:6px; text-align:right; white-space:nowrap;">
                        <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem;" onclick="editDeployPermission(${esc(p.id)})">Edit</button>
                        <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="deleteDeployPermission(${esc(p.id)})">Delete</button>
                    </td>
                </tr>`).join('')}</tbody></table>`;
}

function editDeployPermission(id) {
    const p = loadedDeployPermissions.find(x => x.id === id);
    if (!p) return;
    document.getElementById('deploy-perm-env').value = p.environment;
    document.getElementById('deploy-perm-role').value = p.min_role;
    document.getElementById('deploy-perm-users').value = p.users.join(', ');
}

async function saveDeployPermission() {
    const errorDiv = document.getElementById('deploy-perm-error');
    errorDiv.textContent = '';
    const body = {
        repository: currentDeployConfigRepo,
        environment: document.getElementById('deploy-perm-env').value.trim() || '*',
        min_role: document.getElementById('deploy-perm-role').value,
        users: document.getElementById('deploy-perm-users').value.split(',').map(u => u.trim()).filter(Boolean),
    };
    const response = await fetch('/api/deploy-permissions', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        errorDiv.textContent = Array.isArray(err.detail) ? err.detail.map(d => d.msg).join('; ') : (err.detail || `HTTP ${response.status}`);
        return;
    }
    document.getElementById('deploy-perm-env').value = '*';
    document.getElementById('deploy-perm-users').value = '';
    await loadDeployPermissions();
    if (currentSettingsTab === 'deployments') loadDeploymentSettings();
}

async function deleteDeployPermission(id) {
    if (!confirm('Delete this rule?')) return;
    await fetch(`/api/deploy-permissions/${id}`, { method: 'DELETE' });
    await loadDeployPermissions();
    if (currentSettingsTab === 'deployments') loadDeploymentSettings();
}

function closeDeployConfigModal() {
    document.getElementById('deploy-config-modal').style.display = 'none';
    currentDeployConfigRepo = null;
}

let loadedDeployConfigs = [];

async function loadDeployConfigs() {
    const list = document.getElementById('deploy-config-list');
    const response = await fetch(`/api/deploy-configs?repository=${encodeURIComponent(currentDeployConfigRepo)}`);
    loadedDeployConfigs = response.ok ? await response.json() : [];
    list.innerHTML = loadedDeployConfigs.length === 0
        ? '<p style="color:var(--text-muted);">No deploy settings: changes to this repository use the manual Ansible deploy form.</p>'
        : `<table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
            <thead><tr style="border-bottom:1px solid var(--border);">
                <th style="padding:6px; text-align:left;">Environment</th><th style="padding:6px; text-align:left;">Executor</th>
                <th style="padding:6px; text-align:left;">Settings</th><th></th></tr></thead>
            <tbody>${loadedDeployConfigs.map(c => `
                <tr style="border-bottom:1px solid var(--border); vertical-align:top;">
                    <td style="padding:6px;"><strong>${c.environment === '*' ? 'default (*)' : esc(c.environment)}</strong></td>
                    <td style="padding:6px;">${esc(c.executor)}</td>
                    <td style="padding:6px;">${describeSettings(c.settings)}</td>
                    <td style="padding:6px; text-align:right; white-space:nowrap;">
                        <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem;" onclick="editDeployConfig(${esc(c.id)})">Edit</button>
                        <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="deleteDeployConfig(${esc(c.id)})">Delete</button>
                    </td>
                </tr>`).join('')}</tbody></table>`;
}

function editDeployConfig(id) {
    const config = loadedDeployConfigs.find(c => c.id === id);
    if (!config) return;
    document.getElementById('deploy-config-env').value = config.environment;
    document.getElementById('deploy-config-executor').value = config.executor;
    renderDeployConfigFields(config.settings);
}

async function saveDeployConfig() {
    const errorDiv = document.getElementById('deploy-config-error');
    errorDiv.textContent = '';
    const executor = document.getElementById('deploy-config-executor').value;
    const environment = document.getElementById('deploy-config-env').value.trim() || '*';
    // Only filled-in fields are sent, so an environment override changes just those.
    const settings = {};
    for (const [key, label, kind, , fallback] of DEPLOY_FIELDS[executor]) {
        const el = document.getElementById(`deploy-field-${key}`);
        if (kind === 'bool') {
            // Sent when it differs from the default, so "off" can be saved too.
            if (el.checked !== Boolean(fallback)) settings[key] = el.checked;
        } else if (kind === 'json') {
            const text = el.value.trim();
            if (!text) continue;
            try {
                settings[key] = JSON.parse(text);
            } catch (e) {
                errorDiv.textContent = `${label}: not valid JSON`;
                return;
            }
        } else if (el.value.trim()) {
            settings[key] = el.value.trim();
        }
    }
    const response = await fetch('/api/deploy-configs', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repository: currentDeployConfigRepo, environment, executor, settings })
    });
    if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        errorDiv.textContent = Array.isArray(err.detail) ? err.detail.map(d => d.msg).join('; ') : (err.detail || `HTTP ${response.status}`);
        return;
    }
    renderDeployConfigFields();
    document.getElementById('deploy-config-env').value = '*';
    await loadDeployConfigs();
    if (currentSettingsTab === 'deployments') loadDeploymentSettings();
}

async function deleteDeployConfig(id) {
    if (!confirm('Delete these deploy settings?')) return;
    const response = await fetch(`/api/deploy-configs/${id}`, { method: 'DELETE' });
    if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        document.getElementById('deploy-config-error').textContent = err.detail || `HTTP ${response.status}`;
        return;
    }
    await loadDeployConfigs();
}

// --- GitLab user -> Diffplane user mapping (four-eyes on release Changes) ------

async function loadIdentityLinks() {
    const container = document.getElementById('identity-links-container');
    if (!container) return;
    const response = await fetch('/api/vcs-identities');
    const rows = response.ok ? await response.json() : [];
    container.innerHTML = `
        <p style="color:var(--text-muted); margin-top:0;">Authors of MRs merged into a release may not approve it. A GitLab username matches the Diffplane user with the same name; map it here when they differ.</p>
        ${rows.length ? `<table style="width:100%; border-collapse:collapse; font-size:0.85rem; margin-bottom:12px;">
            <thead><tr style="border-bottom:1px solid var(--border);">
                <th style="padding:6px; text-align:left;">GitLab user</th><th style="padding:6px; text-align:left;">Diffplane user</th><th></th></tr></thead>
            <tbody>${rows.map(r => `<tr style="border-bottom:1px solid var(--border);">
                <td style="padding:6px; font-family:monospace;">${esc(r.external_username)}</td>
                <td style="padding:6px; font-family:monospace;">${esc(r.diffplane_username)}</td>
                <td style="padding:6px; text-align:right;">${currentUserRole === 'admin' ? `<button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="deleteIdentityLink(${esc(r.id)})">Remove</button>` : ''}</td>
            </tr>`).join('')}</tbody></table>` : '<p style="color:var(--text-muted);">No mappings.</p>'}
        ${currentUserRole !== 'admin' ? '' : `<div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <input type="text" id="identity-gitlab" placeholder="GitLab username" style="flex:1; min-width:160px;">
            <span>→</span>
            <input type="text" id="identity-diffplane" placeholder="Diffplane username" style="flex:1; min-width:160px;">
            <button class="btn-primary-small" onclick="saveIdentityLink()">Map</button>
        </div>
        <div id="identity-error" style="color:#dc2626; font-size:0.85rem; margin-top:6px;"></div>`}`;
}

async function saveIdentityLink() {
    const external_username = document.getElementById('identity-gitlab').value.trim();
    const diffplane_username = document.getElementById('identity-diffplane').value.trim();
    const response = await fetch('/api/vcs-identities', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ platform: 'gitlab', external_username, diffplane_username })
    });
    if (!response.ok) {
        const err = await response.json().catch(() => ({}));
        document.getElementById('identity-error').textContent = Array.isArray(err.detail) ? err.detail.map(d => d.msg).join('; ') : (err.detail || `HTTP ${response.status}`);
        return;
    }
    loadIdentityLinks();
}

async function deleteIdentityLink(id) {
    if (!confirm('Remove this mapping?')) return;
    await fetch(`/api/vcs-identities/${id}`, { method: 'DELETE' });
    loadIdentityLinks();
}

async function deleteConnection(platform, id) {
    if (!confirm('Are you sure you want to delete this VCS connection? All associated monitored repositories will be orphaned.')) return;
    try {
        const response = await fetch(`/api/plugins/${platform === 'gitlab' ? 'gitlab_cicd' : 'github_actions'}/connections/${id}`, {
            method: 'DELETE'
        });
        if (response.ok) {
            loadRepositoryConfigs();
        }
    } catch (e) {
        alert('Failed to delete connection: ' + e.message);
    }
}

async function deleteRepository(platform, id) {
    if (!confirm('Are you sure you want to stop monitoring this repository?')) return;
    try {
        const endpoint = `/api/plugins/${platform === 'gitlab' ? 'gitlab_cicd/projects' : 'github_actions/repositories'}/${id}`;
        const response = await fetch(endpoint, {
            method: 'DELETE'
        });
        if (response.ok) {
            loadRepositoryConfigs();
        }
    } catch (e) {
        alert('Failed to stop monitoring: ' + e.message);
    }
}

async function loadRepositoryConfigs() {
    const connContainer = document.getElementById('connections-list-container');
    const repoContainer = document.getElementById('monitored-repos-list-container');
    if (!connContainer || !repoContainer) return;

    connContainer.innerHTML = '<p style="color:var(--text-muted)">Loading connections...</p>';
    repoContainer.innerHTML = '<p style="color:var(--text-muted)">Loading repositories...</p>';

    try {
        const [glConnRes, ghConnRes, glRepoRes, ghRepoRes] = await Promise.all([
            fetch('/api/plugins/gitlab_cicd/connections'),
            fetch('/api/plugins/github_actions/connections'),
            fetch('/api/plugins/gitlab_cicd/projects'),
            fetch('/api/plugins/github_actions/repositories')
        ]);

        const connections = [];
        const repositories = [];

        if (glConnRes.ok) {
            const data = await glConnRes.json();
            data.forEach(c => connections.push({ ...c, platform: 'gitlab' }));
        }
        if (ghConnRes.ok) {
            const data = await ghConnRes.json();
            data.forEach(c => connections.push({ ...c, platform: 'github' }));
        }
        if (glRepoRes.ok) {
            const data = await glRepoRes.json();
            data.forEach(r => repositories.push({ ...r, platform: 'gitlab' }));
        }
        if (ghRepoRes.ok) {
            const data = await ghRepoRes.json();
            data.forEach(r => repositories.push({ ...r, platform: 'github' }));
        }

        // Render Connections
        if (connections.length === 0) {
            connContainer.innerHTML = '<p style="color:var(--text-muted)">No active connections. Click "Add Connection" above to configure.</p>';
        } else {
            connContainer.innerHTML = `
                <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
                    <thead>
                        <tr style="border-bottom:1px solid var(--border);">
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Name</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Platform</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Base URL</th>
                            <th style="padding:8px; text-align:right; color:var(--text-muted);">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${connections.map(c => `
                            <tr style="border-bottom:1px solid var(--border);">
                                <td style="padding:8px;"><strong>${esc(c.connection_name)}</strong></td>
                                <td style="padding:8px;"><span style="background:var(--border); padding:2px 6px; border-radius:4px; font-size:0.75rem;">${c.platform.toUpperCase()}</span></td>
                                <td style="padding:8px; font-family:monospace; font-size:0.8rem; color:var(--text-muted);">${esc(c.gitlab_url || c.github_url)}</td>
                                <td style="padding:8px; text-align:right;">
                                    <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="deleteConnection('${escJs(c.platform)}', ${esc(c.id)})">Delete</button>
                                </td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        }

        // Render Repositories
        if (repositories.length === 0) {
            repoContainer.innerHTML = '<p style="color:var(--text-muted)">No monitored repositories. Click "Monitor Repository" above to configure.</p>';
        } else {
            repoContainer.innerHTML = `
                <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
                    <thead>
                        <tr style="border-bottom:1px solid var(--border);">
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Path/Name</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Platform</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Require Approval</th>
                            <th style="padding:8px; text-align:right; color:var(--text-muted);">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${repositories.map(r => `
                            <tr style="border-bottom:1px solid var(--border);">
                                <td style="padding:8px;"><strong>${esc(r.project_path || r.full_name)}</strong></td>
                                <td style="padding:8px;"><span style="background:var(--border); padding:2px 6px; border-radius:4px; font-size:0.75rem;">${r.platform.toUpperCase()}</span></td>
                                <td style="padding:8px; color:var(--text-muted);">${r.require_approval ? 'Yes' : 'No'}</td>
                                <td style="padding:8px; text-align:right;">
                                    ${(r.web_url || r.html_url) ? `<button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; margin-right:4px;" onclick="openDeployConfigModal('${escJs(r.web_url || r.html_url)}')">Deploy settings</button>` : ''}
                                    <button class="btn-secondary" style="padding:2px 6px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="deleteRepository('${escJs(r.platform)}', ${esc(r.id)})">Untrack</button>
                                </td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        }

    } catch (e) {
        connContainer.innerHTML = `<p style="color:#dc2626">Error: ${esc(e.message)}</p>`;
        repoContainer.innerHTML = `<p style="color:#dc2626">Error: ${esc(e.message)}</p>`;
    }
}

async function approvePipelineRun(platform, id, approve) {
    const comment = prompt(`Enter optional comment for pipeline ${approve ? 'approval' : 'rejection'}:`);
    if (comment === null) return; // User cancelled prompt

    const endpoint = `/api/plugins/${platform === 'gitlab' ? 'gitlab_cicd/pipelines' : 'github_actions/runs'}/${id}/approve`;
    try {
        const response = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ approved: approve, comment: comment })
        });
        if (response.ok) {
            loadMRTracking();
        } else {
            const err = await response.json();
            alert('Action failed: ' + (err.detail || 'Unknown error'));
        }
    } catch (e) {
        alert('Action failed: ' + e.message);
    }
}

async function loadMRTracking() {
    const container = document.getElementById('mr-tracking-list');
    if (!container) return;

    container.innerHTML = '<p style="color:var(--text-muted)">Loading pipelines...</p>';

    try {
        // GitLab: the MRs and pipelines the release sync follows.
        let url = currentMRTab === 'gitlab' ? '/api/plugins/gitlab_cicd/pipelines?tracked=true&limit=100' : '/api/plugins/github_actions/runs';
        const [response, mrResponse] = await Promise.all([
            fetch(url),
            currentMRTab === 'gitlab' ? fetch('/api/plugins/gitlab_cicd/merge-requests') : Promise.resolve(null)
        ]);
        const mergeRequests = mrResponse && mrResponse.ok ? await mrResponse.json() : [];
        if (!response.ok) {
            container.innerHTML = '<p style="color:var(--text-muted)">Tab features disabled (Check if plugin is configured).</p>';
            return;
        }

        const data = await response.json();
        const mrHtml = currentMRTab === 'gitlab' ? `
            <h3 style="margin:0 0 8px;">Merge requests into or from release branches</h3>
            ${mergeRequests.length === 0 ? '<p style="color:var(--text-muted)">No open release merge requests. Use “Sync releases” to fetch them.</p>' : `
            <table style="width:100%; border-collapse:collapse; font-size:0.85rem; margin-bottom:20px;">
                <thead>
                    <tr style="border-bottom:1px solid var(--border);">
                        <th style="padding:8px; text-align:left; color:var(--text-muted);">MR</th>
                        <th style="padding:8px; text-align:left; color:var(--text-muted);">Title</th>
                        <th style="padding:8px; text-align:left; color:var(--text-muted);">Branches</th>
                        <th style="padding:8px; text-align:left; color:var(--text-muted);">Author</th>
                        <th style="padding:8px; text-align:left; color:var(--text-muted);">Updated</th>
                    </tr>
                </thead>
                <tbody>
                    ${mergeRequests.map(mr => `
                        <tr style="border-bottom:1px solid var(--border);">
                            <td style="padding:8px;"><a href="${escUrl(mr.web_url)}" target="_blank" style="color:var(--primary); font-weight:600;">!${esc(mr.mr_iid)}</a>${mr.draft ? ' <span style="color:var(--text-muted);">draft</span>' : ''}</td>
                            <td style="padding:8px;">${esc(mr.title)}</td>
                            <td style="padding:8px; font-family:monospace; font-size:0.8rem;">${esc(mr.source_branch)} → ${esc(mr.target_branch)}</td>
                            <td style="padding:8px;">${esc(mr.author || '')}</td>
                            <td style="padding:8px; color:var(--text-muted);">${mr.updated_at_gitlab ? utcDate(mr.updated_at_gitlab).toLocaleString() : ''}</td>
                        </tr>`).join('')}
                </tbody>
            </table>`}
            <h3 style="margin:0 0 8px;">Pipelines on release branches and their MR branches</h3>` : '';
        if (data.length === 0) {
            container.innerHTML = mrHtml + `<p style="color:var(--text-muted)">No ${currentMRTab === 'gitlab' ? 'GitLab pipelines' : 'GitHub Action runs'} found.</p>`;
            return;
        }

        const statusColor = { pending: '#d97706', running: '#0891b2', success: '#16a34a', succeeded: '#16a34a', failed: '#dc2626', completed: '#16a34a' };

        if (currentMRTab === 'gitlab') {
            container.innerHTML = mrHtml + `
                <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
                    <thead>
                        <tr style="border-bottom:1px solid var(--border);">
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Pipeline ID</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Branch</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Status</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Approval Gate</th>
                            <th style="padding:8px; text-align:right; color:var(--text-muted);">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.map(p => `
                            <tr style="border-bottom:1px solid var(--border);">
                                <td style="padding:8px;">
                                    <a href="${escUrl(p.web_url)}" target="_blank" style="color:var(--primary); font-weight:600;">#${esc(p.pipeline_id)}</a>
                                </td>
                                <td style="padding:8px; font-family:monospace;">${esc(p.ref)}</td>
                                <td style="padding:8px;"><span style="color:${statusColor[p.status] || '#64748b'}; font-weight:600;">${p.status.toUpperCase()}</span></td>
                                <td style="padding:8px;">
                                    ${p.approval_required ? `
                                        <span style="font-weight:bold; color:${p.approval_status === 'approved' ? '#16a34a' : p.approval_status === 'rejected' ? '#dc2626' : '#d97706'};">
                                            ${p.approval_status.toUpperCase()}
                                        </span>
                                        ${p.approved_by ? `<span style="font-size:0.75rem; color:var(--text-muted);"> (by ${esc(p.approved_by)})</span>` : ''}
                                    ` : '<span style="color:var(--text-muted);">Not Required</span>'}
                                </td>
                                <td style="padding:8px; text-align:right;">
                                    ${(p.approval_required && p.approval_status === 'pending') ? `
                                        <button class="btn-primary" style="padding:2px 8px; font-size:0.75rem; background:#16a34a; border-color:#16a34a; margin-right:4px;" onclick="approvePipelineRun('gitlab', ${esc(p.id)}, true)">Approve</button>
                                        <button class="btn-secondary" style="padding:2px 8px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="approvePipelineRun('gitlab', ${esc(p.id)}, false)">Reject</button>
                                    ` : '—'}
                                </td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        } else {
            container.innerHTML = `
                <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
                    <thead>
                        <tr style="border-bottom:1px solid var(--border);">
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Run No / Workflow</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Branch</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Status</th>
                            <th style="padding:8px; text-align:left; color:var(--text-muted);">Approval Gate</th>
                            <th style="padding:8px; text-align:right; color:var(--text-muted);">Actions</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${data.map(r => `
                            <tr style="border-bottom:1px solid var(--border);">
                                <td style="padding:8px;">
                                    <a href="${escUrl(r.html_url)}" target="_blank" style="color:var(--primary); font-weight:600;">Run #${esc(r.run_number || r.run_id)}</a>
                                    <span style="font-size:0.75rem; color:var(--text-muted);"> (${esc(r.workflow_name)})</span>
                                </td>
                                <td style="padding:8px; font-family:monospace;">${esc(r.head_branch)}</td>
                                <td style="padding:8px;"><span style="color:${statusColor[r.conclusion || r.status] || '#64748b'}; font-weight:600;">${(r.conclusion || r.status).toUpperCase()}</span></td>
                                <td style="padding:8px;">
                                    ${r.approval_required ? `
                                        <span style="font-weight:bold; color:${r.approval_status === 'approved' ? '#16a34a' : r.approval_status === 'rejected' ? '#dc2626' : '#d97706'};">
                                            ${r.approval_status.toUpperCase()}
                                        </span>
                                        ${r.approved_by ? `<span style="font-size:0.75rem; color:var(--text-muted);"> (by ${esc(r.approved_by)})</span>` : ''}
                                    ` : '<span style="color:var(--text-muted);">Not Required</span>'}
                                </td>
                                <td style="padding:8px; text-align:right;">
                                    ${(r.approval_required && r.approval_status === 'pending') ? `
                                        <button class="btn-primary" style="padding:2px 8px; font-size:0.75rem; background:#16a34a; border-color:#16a34a; margin-right:4px;" onclick="approvePipelineRun('github', ${esc(r.id)}, true)">Approve</button>
                                        <button class="btn-secondary" style="padding:2px 8px; font-size:0.75rem; color:#dc2626; border-color:#dc2626;" onclick="approvePipelineRun('github', ${esc(r.id)}, false)">Reject</button>
                                    ` : '—'}
                                </td>
                            </tr>
                        `).join('')}
                    </tbody>
                </table>
            `;
        }

    } catch (e) {
        container.innerHTML = `<p style="color:#dc2626">Error loading tracking runs: ${esc(e.message)}</p>`;
    }
}

// ============================================================
// Notifications Config Management
// ============================================================
async function loadNotificationsConfig() {
    const saveStatus = document.getElementById('notifications-save-status');
    if (saveStatus) saveStatus.textContent = 'Loading settings...';
    try {
        const response = await fetch('/api/notifications/config');
        if (response.ok) {
            const data = await response.json();
            document.getElementById('slack-webhook-url').value = data.slack_webhook_url || '';
            document.getElementById('slack-channel').value = data.slack_channel || '';
            document.getElementById('slack-enabled').checked = data.slack_enabled;

            document.getElementById('teams-webhook-url').value = data.teams_webhook_url || '';
            document.getElementById('teams-enabled').checked = data.teams_enabled;

            document.getElementById('smtp-host').value = data.smtp_host || '';
            document.getElementById('smtp-port').value = data.smtp_port;
            document.getElementById('smtp-user').value = data.smtp_user || '';
            document.getElementById('smtp-password').value = data.smtp_password || '';
            document.getElementById('email-from').value = data.email_from || 'diffplane@example.com';
            document.getElementById('email-to').value = data.email_to || '';
            document.getElementById('smtp-use-tls').checked = data.smtp_use_tls;
            document.getElementById('email-enabled').checked = data.email_enabled;

            if (saveStatus) saveStatus.textContent = '';
        } else {
            if (saveStatus) saveStatus.textContent = 'Failed to load configuration';
        }
    } catch (e) {
        if (saveStatus) saveStatus.textContent = 'Error: ' + e.message;
    }
}

async function saveNotificationsConfig() {
    const saveStatus = document.getElementById('notifications-save-status');
    if (saveStatus) {
        saveStatus.textContent = 'Saving...';
        saveStatus.style.color = 'var(--text-muted)';
    }

    const payload = {
        slack_webhook_url: document.getElementById('slack-webhook-url').value.trim() || null,
        slack_channel: document.getElementById('slack-channel').value.trim() || null,
        slack_enabled: document.getElementById('slack-enabled').checked,
        teams_webhook_url: document.getElementById('teams-webhook-url').value.trim() || null,
        teams_enabled: document.getElementById('teams-enabled').checked,
        smtp_host: document.getElementById('smtp-host').value.trim() || null,
        smtp_port: parseInt(document.getElementById('smtp-port').value) || 587,
        smtp_user: document.getElementById('smtp-user').value.trim() || null,
        smtp_password: document.getElementById('smtp-password').value.trim() || null,
        email_from: document.getElementById('email-from').value.trim() || 'diffplane@example.com',
        email_to: document.getElementById('email-to').value.trim() || null,
        smtp_use_tls: document.getElementById('smtp-use-tls').checked,
        email_enabled: document.getElementById('email-enabled').checked
    };

    try {
        const response = await fetch('/api/notifications/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (response.ok) {
            if (saveStatus) {
                saveStatus.textContent = 'Configuration saved successfully';
                saveStatus.style.color = '#16a34a';
            }
        } else {
            const err = await response.json();
            if (saveStatus) {
                saveStatus.textContent = '' + (err.detail || 'Failed to save');
                saveStatus.style.color = '#dc2626';
            }
        }
    } catch (e) {
        if (saveStatus) {
            saveStatus.textContent = '' + e.message;
            saveStatus.style.color = '#dc2626';
        }
    }
}

// ============================================================================
// Settings & Compliance Section Logic
// ============================================================================
let currentSettingsTab = 'policies';

function loadSettings() {
    switchSettingsSubTab('policies');
}

const SETTINGS_TABS = {
    policies: () => loadPolicies(),
    templates: () => loadComplianceNotesGenerator(),
    deployments: () => loadDeploymentSettings(),
    identities: () => loadIdentityLinks(),
    security: () => loadSecuritySettings(),
    keys: () => loadSecurityKeys(),
};

function switchSettingsSubTab(tab) {
    currentSettingsTab = tab;
    Object.keys(SETTINGS_TABS).forEach(name => {
        const btn = document.getElementById(`subtab-btn-${name}`);
        const panel = document.getElementById(`settings-${name}-panel`);
        if (btn) btn.className = name === tab ? 'btn-primary' : 'btn-secondary';
        if (panel) panel.style.display = name === tab ? 'block' : 'none';
    });
    SETTINGS_TABS[tab]();
}

async function loadDeploymentSettings() {
    const container = document.getElementById('settings-deployments-list');
    if (!container) return;
    container.innerHTML = '<p class="text-muted">Loading…</p>';
    const get = url => fetch(url).then(r => r.ok ? r.json() : []).catch(() => []);
    const [projects, repos, configs, permissions] = await Promise.all([
        get('/api/plugins/gitlab_cicd/projects'), get('/api/plugins/github_actions/repositories'),
        get('/api/deploy-configs'), get('/api/deploy-permissions'),
    ]);
    const repositories = [
        ...projects.map(p => ({ url: p.web_url, name: p.project_path, platform: 'GitLab', gitlab: p })),
        ...repos.map(r => ({ url: r.html_url, name: r.full_name, platform: 'GitHub' })),
    ].filter(r => r.url);
    if (!repositories.length) {
        container.innerHTML = '<p class="text-muted">No monitored repositories. Add one under Repositories.</p>';
        return;
    }
    const isAdmin = currentUserRole === 'admin';
    const envLabel = e => e === '*' ? 'default' : esc(e);
    container.innerHTML = `
        <table style="width:100%; border-collapse:collapse; font-size:0.85rem;">
            <thead><tr style="border-bottom:1px solid var(--border);">
                <th style="padding:8px; text-align:left;">Repository</th>
                <th style="padding:8px; text-align:left;" title="Where release branches deploy, in order; each is approved separately and may wait for a green deploy in an earlier one">Environments</th>
                <th style="padding:8px; text-align:left;">Deploy runs</th>
                <th style="padding:8px; text-align:left;">Who may deploy</th>
                <th></th></tr></thead>
            <tbody>${repositories.map(repo => {
                const rc = configs.filter(c => c.repository === repo.url);
                const rp = permissions.filter(p => p.repository === repo.url);
                return `<tr style="border-bottom:1px solid var(--border); vertical-align:top;">
                    <td style="padding:8px;"><strong>${esc(repo.name)}</strong> <span style="color:var(--text-muted);">${esc(repo.platform)}</span></td>
                    <td style="padding:8px;">${releaseTargetsCell(repo, isAdmin)}</td>
                    <td style="padding:8px;">${rc.length ? rc.map(c => `<div>${envLabel(c.environment)}: <strong>${esc(c.executor)}</strong> <span style="color:var(--text-muted);">${esc(c.settings.playbook || c.settings.application || c.settings.working_dir || '')}</span></div>`).join('') : '<span style="color:var(--text-muted);">manual Ansible form</span>'}</td>
                    <td style="padding:8px;">${rp.length ? rp.map(p => `<div>${envLabel(p.environment)}: ${esc(p.min_role)}+${p.users.length ? ' · only ' + p.users.map(esc).join(', ') : ''}</div>`).join('') : '<span style="color:var(--text-muted);">editors and admins</span>'}</td>
                    <td style="padding:8px; text-align:right;">${isAdmin ? `<button class="btn-secondary" style="padding:2px 8px; font-size:0.8rem;" onclick="openDeployConfigModal('${escJs(repo.url)}')">Configure</button>` : ''}</td>
                </tr>`;
            }).join('')}</tbody>
        </table>`;
}

// Release targets of a GitLab project: its deployment environments in order, each
// optionally waiting for a green deploy in an earlier one. Admins edit them.
function releaseTargetsSummary(links) {
    return links.map(t => `<div><strong>${esc(targetLabel(t.environment))}</strong>${t.after
        ? ` <span style="color:var(--text-muted);">after green ${esc(targetLabel(t.after))}</span>` : ''}</div>`).join('');
}

function releaseTargetsCell(repo, isAdmin) {
    if (!repo.gitlab) return '<span style="color:var(--text-muted);">—</span>';
    const links = repo.gitlab.release_target_links || [];
    return `${releaseTargetsSummary(links)}${isAdmin
        ? `<button class="btn-secondary" style="padding:2px 8px; font-size:0.8rem; margin-top:4px;" onclick="openReleaseTargetsModal(${repo.gitlab.id})">Edit</button>`
        : ''}`;
}

let releaseTargetsProject = null;
let releaseTargetsDraft = [];

async function openReleaseTargetsModal(projectId) {
    const projects = await fetch('/api/plugins/gitlab_cicd/projects').then(r => r.ok ? r.json() : []).catch(() => []);
    const project = projects.find(p => p.id === projectId);
    if (!project) return;
    releaseTargetsProject = project;
    const fromGitlab = project.gitlab_approval_targets || [];
    releaseTargetsDraft = (project.release_target_links || []).map(t => ({ ...t, gitlab: fromGitlab.includes(t.environment) }));
    document.getElementById('release-targets-repo').textContent = project.project_path;
    document.getElementById('release-targets-error').textContent = '';
    renderReleaseTargets();
    document.getElementById('release-targets-modal').style.display = 'flex';
}

function closeReleaseTargetsModal() {
    document.getElementById('release-targets-modal').style.display = 'none';
    releaseTargetsProject = null;
}

function renderReleaseTargets() {
    // A link may only point at an environment listed earlier.
    releaseTargetsDraft.forEach((t, i) => {
        if (t.after && !releaseTargetsDraft.slice(0, i).some(e => e.environment === t.after)) t.after = null;
    });
    const rows = document.getElementById('release-targets-rows');
    rows.innerHTML = releaseTargetsDraft.map((t, i) => `
        <div class="release-target-row">
            <span class="release-target-index">${i + 1}</span>
            <input class="filter-select" value="${esc(t.environment)}" placeholder="e.g. staging"
                   aria-label="Environment ${i + 1}" onchange="setReleaseTarget(${i}, 'environment', this.value)">
            <select class="filter-select" aria-label="Wait for" onchange="setReleaseTarget(${i}, 'after', this.value)">
                <option value="">no wait</option>
                ${releaseTargetsDraft.slice(0, i).filter(e => e.environment).map(e =>
                    `<option value="${esc(e.environment)}" ${t.after === e.environment ? 'selected' : ''}>after green ${esc(targetLabel(e.environment))}</option>`).join('')}
            </select>
            <label class="release-target-gitlab" title="Approvals given on the release's merge request in GitLab count for ${esc(t.environment || 'this environment')}">
                <input type="checkbox" ${t.gitlab ? 'checked' : ''} onchange="releaseTargetsDraft[${i}].gitlab = this.checked"> GitLab MR approvals count
            </label>
            <button class="btn-secondary btn-sm" title="Move up" ${i === 0 ? 'disabled' : ''} onclick="moveReleaseTarget(${i}, -1)">↑</button>
            <button class="btn-secondary btn-sm" title="Move down" ${i === releaseTargetsDraft.length - 1 ? 'disabled' : ''} onclick="moveReleaseTarget(${i}, 1)">↓</button>
            <button class="btn-secondary btn-sm" title="Remove" ${releaseTargetsDraft.length === 1 ? 'disabled' : ''} onclick="removeReleaseTarget(${i})">✕</button>
        </div>`).join('');
}

function setReleaseTarget(i, field, value) {
    value = value.trim().toLowerCase();
    if (field === 'environment') {
        const old = releaseTargetsDraft[i].environment;
        releaseTargetsDraft.forEach(t => { if (t.after === old) t.after = value || null; });  // keep links on rename
    }
    releaseTargetsDraft[i][field] = value || null;
    renderReleaseTargets();
}

function addReleaseTarget() {
    const last = releaseTargetsDraft[releaseTargetsDraft.length - 1];
    releaseTargetsDraft.push({ environment: '', after: last ? last.environment : null });
    renderReleaseTargets();
}

function moveReleaseTarget(i, step) {
    const [t] = releaseTargetsDraft.splice(i, 1);
    releaseTargetsDraft.splice(i + step, 0, t);
    renderReleaseTargets();
}

function removeReleaseTarget(i) {
    const [gone] = releaseTargetsDraft.splice(i, 1);
    releaseTargetsDraft.forEach(t => { if (t.after === gone.environment) t.after = gone.after; });  // bridge the gap
    renderReleaseTargets();
}

async function saveReleaseTargets() {
    if (!releaseTargetsProject) return;
    const errorEl = document.getElementById('release-targets-error');
    const targets = releaseTargetsDraft.filter(t => t.environment);
    const response = await fetch(`/api/plugins/gitlab_cicd/projects/${releaseTargetsProject.id}/release-settings`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            release_targets: targets.map(t => ({ environment: t.environment, after: t.after })),
            gitlab_approval_targets: targets.filter(t => t.gitlab).map(t => t.environment),
        }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        errorEl.textContent = body.detail ? String(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) : `HTTP ${response.status}`;
        return;
    }
    closeReleaseTargetsModal();
    // Release Changes take the new environments on the next sync; run it now.
    await fetch('/api/plugins/gitlab_cicd/release-sync', { method: 'POST' }).catch(() => {});
    loadDeploymentSettings();
    loadChanges();
}

async function loadPolicies() {
    const container = document.getElementById('policy-list-container');
    if (!container) return;
    
    container.innerHTML = '<p class="text-muted">Loading policies...</p>';
    
    try {
        const response = await fetch('/api/policies');
        if (response.ok) {
            const policies = await response.json();
            if (policies.length === 0) {
                container.innerHTML = '<p class="text-muted">No policies found.</p>';
                return;
            }
            
            // Kept here and looked up by name: embedding the source in the onclick
            // attribute let a quote end the attribute and spill the policy (or any
            // HTML in an imported one) into the page.
            loadedPolicies = Object.fromEntries(policies.map(p => [p.name, p.content]));
            let html = '';
            policies.forEach(p => {
                const isCustom = p.name !== 'change_approval.rego' && p.name !== 'deployment_window.rego' && p.name !== 'risk_assessment.rego';
                html += `
                    <div style="display:flex; justify-content:space-between; align-items:center; background:var(--color-bg-secondary); padding:10px 15px; border-radius:var(--radius-md); border:1px solid var(--color-border);">
                        <div>
                            <span style="font-weight:bold; font-family:monospace;">${esc(p.name)}</span>
                            ${isCustom ? '<span class="badge" style="background:var(--color-primary-light); color:var(--color-primary); border-color:var(--color-primary); padding:2px 8px; font-size:0.7rem; margin-left:8px;">Custom</span>' : ''}
                        </div>
                        <div style="display:flex; gap:8px;">
                            <button class="btn-secondary" style="padding:4px 8px; font-size:0.8rem;" onclick="viewPolicy('${escJs(p.name)}')">View</button>
                            ${isCustom ? `<button class="btn-secondary" style="padding:4px 8px; font-size:0.8rem; color:var(--color-danger); border-color:var(--color-danger);" onclick="deletePolicy('${escJs(p.name)}')">Delete</button>` : ''}
                        </div>
                    </div>
                `;
            });
            container.innerHTML = html;
        } else {
            container.innerHTML = '<p style="color:var(--color-danger)">Failed to load policies</p>';
        }
    } catch (e) {
        container.innerHTML = `<p style="color:var(--color-danger)">Error: ${esc(e.message)}</p>`;
    }
}

let loadedPolicies = {};

// --- Rego policy as a graph --------------------------------------------------
//
// A deliberately small reader for the shapes policies here use: `default x = v`,
// rule blocks `name[msg] { ... }` / `name(args) { ... }` / `name = v { ... }`, and
// the Rego v1 forms `name contains msg if { ... }` and one-line `name if cond`.
// Each rule definition becomes a node listing its conditions (all must hold);
// several definitions of one rule are alternatives (any may hold). A rule used
// inside another's body is drawn as a dashed edge, labelled "not" when negated.

function stripRegoComment(line) {
    let inString = false;
    for (let i = 0; i < line.length; i++) {
        const c = line[i];
        if (c === '"' && line[i - 1] !== '\\') inString = !inString;
        if (c === '#' && !inString) return line.slice(0, i);
    }
    return line;
}

function braceDelta(line) {
    let depth = 0, inString = false;
    for (let i = 0; i < line.length; i++) {
        const c = line[i];
        if (c === '"' && line[i - 1] !== '\\') inString = !inString;
        else if (!inString && c === '{') depth++;
        else if (!inString && c === '}') depth--;
    }
    return depth;
}

function parseRego(source) {
    const lines = source.split('\n').map(stripRegoComment);
    const result = { pkg: null, defaults: {}, rules: [] };
    const head = /^([A-Za-z_]\w*)\s*(\[[^\]]*\]|\([^)]*\))?\s*(?:contains\s+(\S+)\s*)?(?:(?::=|=)\s*(.*?))?\s*(?:\bif\b\s*)?\{(.*)$/;
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (!line.trim() || /^\s/.test(line)) continue;  // only top-level statements start rules
        let m;
        if ((m = line.match(/^package\s+(\S+)/))) { result.pkg = m[1]; continue; }
        if (/^import\s/.test(line)) continue;
        if ((m = line.match(/^default\s+([A-Za-z_]\w*)\s*:?=\s*(.+)$/))) { result.defaults[m[1]] = m[2].trim(); continue; }
        if ((m = line.match(head))) {
            const body = [];
            let depth = braceDelta(line);
            const sameLine = m[5].replace(/\}\s*$/, '').trim();
            if (sameLine) body.push(...sameLine.split(';'));
            while (depth > 0 && i + 1 < lines.length) {
                i++;
                depth += braceDelta(lines[i]);
                const text = lines[i].trim();
                if (text && text !== '}') body.push(text.replace(/\}\s*$/, '').trim());
            }
            result.rules.push({ name: m[1], args: m[2] || m[3] || '', value: m[4] || '', body: body.map(b => b.trim()).filter(Boolean), line: i + 1 });
            continue;
        }
        if ((m = line.match(/^([A-Za-z_]\w*)\s*(\[[^\]]*\])?\s*(?:contains\s+\S+\s*)?\bif\b\s+(.+)$/))) {
            result.rules.push({ name: m[1], args: m[2] || '', value: '', body: [m[3].trim()], line: i + 1 });
            continue;
        }
        if ((m = line.match(/^([A-Za-z_]\w*)\s*:?=\s*(.+)$/))) {
            result.rules.push({ name: m[1], args: '', value: m[2].trim(), body: [], line: i + 1 });
        }
    }
    return result;
}

// Mermaid labels: escaped as text, quotes as entities, our own line breaks only.
function mermaidLabel(lines) {
    return lines.map(l => esc(l.length > 90 ? l.slice(0, 87) + '…' : l).replace(/"/g, '#quot;')).join('<br/>');
}

function regoToMermaid(parsed) {
    const names = [...new Set(parsed.rules.map(r => r.name).concat(Object.keys(parsed.defaults)))];
    const id = name => 'r_' + name.replace(/\W/g, '_');
    const used = new Set();
    const out = ['flowchart LR'];
    const kind = name => /^(deny|violation)/.test(name) ? 'deny'
        : /^(allow)/.test(name) ? 'allow' : /^(warn)/.test(name) ? 'warn' : 'rule';

    parsed.rules.forEach((rule, k) => {
        const msg = rule.body.map(b => b.match(/msg\s*:?=\s*(?:sprintf\()?\s*"([^"]*)"/)).find(Boolean);
        const conditions = rule.body.filter(b => !/^msg\s*:?=/.test(b));
        const label = [];
        if (msg) label.push(`→ ${msg[1]}`);
        if (rule.value && rule.value !== 'true') label.push(`= ${rule.value}`);
        label.push(...(conditions.length ? conditions.slice(0, 8) : ['(always)']));
        if (conditions.length > 8) label.push(`… ${conditions.length - 8} more`);
        out.push(`  d${k}["${mermaidLabel(label)}"]:::def`);
        out.push(`  d${k} --> ${id(rule.name)}`);
        names.forEach(other => {
            if (other === rule.name) return;
            const ref = new RegExp(`(\\bnot\\s+)?\\b${other}\\b`);
            const hit = rule.body.map(b => b.match(ref)).find(Boolean);
            if (hit) {
                used.add(other);
                out.push(`  ${id(other)} ${hit[1] ? '-. not .->' : '-.->'} d${k}`);
            }
        });
    });

    names.forEach(name => {
        const defs = parsed.rules.filter(r => r.name === name);
        const args = defs[0] && defs[0].args ? defs[0].args : '';
        const lines = [`${name}${args}`];
        if (name in parsed.defaults) lines.push(`default: ${parsed.defaults[name]}`);
        if (defs.length > 1) lines.push(`any of ${defs.length} definitions`);
        out.push(`  ${id(name)}(["${mermaidLabel(lines)}"]):::${used.has(name) && kind(name) === 'rule' ? 'helper' : kind(name)}`);
    });
    if (parsed.pkg) {
        out.push(`  pkg[["${mermaidLabel(['package ' + parsed.pkg])}"]]:::pkg`);
        names.filter(n => !used.has(n)).forEach(n => out.push(`  ${id(n)} --- pkg`));
    }
    out.push('  classDef def fill:#f8fafc,stroke:#94a3b8,color:#334155,text-align:left;');
    out.push('  classDef deny fill:#fef2f2,stroke:#dc2626,color:#7f1d1d;');
    out.push('  classDef allow fill:#f0fdf4,stroke:#16a34a,color:#14532d;');
    out.push('  classDef warn fill:#fffbeb,stroke:#d97706,color:#78350f;');
    out.push('  classDef rule fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;');
    out.push('  classDef helper fill:#f1f5f9,stroke:#64748b,color:#1e293b;');
    out.push('  classDef pkg fill:#e2e8f0,stroke:#475569,color:#0f172a;');
    return out.join('\n');
}

async function viewPolicy(name) {
    const card = document.getElementById('policy-viewer-card');
    const title = document.getElementById('policy-viewer-title');
    const graphEl = document.getElementById('policy-viewer-graph');
    const source = document.getElementById('policy-viewer-content');
    const content = loadedPolicies[name];
    if (!card || content === undefined) return;

    title.textContent = `Policy: ${name}`;
    source.textContent = content;
    document.getElementById('policy-viewer-source').open = false;
    card.style.display = 'block';

    const parsed = parseRego(content);
    if (!parsed.rules.length && !Object.keys(parsed.defaults).length) {
        graphEl.innerHTML = '<p style="color:var(--text-muted)">No rules found to draw; see the source below.</p>';
    } else if (!window.mermaid) {
        graphEl.innerHTML = '<p style="color:#dc2626">The graph library did not load; see the source below.</p>';
    } else {
        try {
            const { svg } = await window.mermaid.render(`policy-graph-${Date.now()}`, regoToMermaid(parsed));
            graphEl.innerHTML = svg;
        } catch (err) {
            console.error('Policy graph failed', err);
            graphEl.innerHTML = `<p style="color:#dc2626">Could not draw this policy (${esc(err.message || err)}); see the source below.</p>`;
        }
    }
    card.scrollIntoView({ behavior: 'smooth' });
}

function closePolicyViewer() {
    const card = document.getElementById('policy-viewer-card');
    if (card) card.style.display = 'none';
}

async function submitImportPolicy() {
    const nameInput = document.getElementById('policy-import-name');
    const contentInput = document.getElementById('policy-import-content');
    const statusEl = document.getElementById('policy-import-status');
    
    if (!nameInput || !contentInput || !statusEl) return;
    
    const name = nameInput.value.trim();
    const content = contentInput.value.trim();
    
    if (!name) {
        statusEl.textContent = 'Filename is required.';
        statusEl.style.color = 'var(--color-danger)';
        return;
    }
    
    if (!name.endsWith('.rego')) {
        statusEl.textContent = 'Filename must end with .rego';
        statusEl.style.color = 'var(--color-danger)';
        return;
    }
    
    if (!content) {
        statusEl.textContent = 'Policy content cannot be empty.';
        statusEl.style.color = 'var(--color-danger)';
        return;
    }
    
    statusEl.textContent = 'Importing...';
    statusEl.style.color = 'var(--color-text-secondary)';
    
    try {
        const response = await fetch('/api/policies/import', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, content })
        });
        
        if (response.ok) {
            statusEl.textContent = `Successfully imported ${name}!`;
            statusEl.style.color = 'var(--color-success)';
            nameInput.value = '';
            contentInput.value = '';
            loadPolicies();
        } else {
            const err = await response.json();
            statusEl.textContent = `${err.detail || 'Import failed'}`;
            statusEl.style.color = 'var(--color-danger)';
        }
    } catch (e) {
        statusEl.textContent = `Error: ${esc(e.message)}`;
        statusEl.style.color = 'var(--color-danger)';
    }
}

async function deletePolicy(filename) {
    if (!confirm(`Are you sure you want to delete policy ${filename}? This action is irreversible.`)) {
        return;
    }
    
    try {
        const response = await fetch(`/api/policies/${filename}`, {
            method: 'DELETE'
        });
        
        if (response.ok) {
            closePolicyViewer();
            loadPolicies();
        } else {
            const err = await response.json();
            alert(`Error: ${err.detail || 'Failed to delete policy'}`);
        }
    } catch (e) {
        alert(`Error: ${esc(e.message)}`);
    }
}

// Compliance formats (GET /api/compliance-templates): built-in and admins' own,
// the placeholders a template may use, and each repository's default format.
let complianceTemplates = [];
let complianceTemplateMeta = { placeholders: [], repository_defaults: {}, default: 'sox_release_notes' };
// The custom template open in the editor (null: adding a new one).
let editingComplianceTemplate = null;

async function loadComplianceNotesGenerator() {
    const select = document.getElementById('compliance-change-select');
    if (!select) return;
    const addButton = document.getElementById('btn-add-compliance-template');
    if (addButton) addButton.style.display = currentUserRole === 'admin' ? '' : 'none';

    const get = url => fetch(url).then(r => r.ok ? r.json() : null).catch(() => null);
    const [changes, templates, projects, repos] = await Promise.all([
        get('/api/changes'), get('/api/compliance-templates'),
        get('/api/plugins/gitlab_cicd/projects'), get('/api/plugins/github_actions/repositories'),
    ]);
    if (changes) {
        loadedChangesData = changes;
        const chosen = select.value;
        select.innerHTML = '<option value="">-- Choose a merge request or change --</option>' + releaseNotesOptions(loadedChangesData);
        select.value = chosen;
    }
    if (templates) {
        complianceTemplates = templates.templates;
        complianceTemplateMeta = templates;
    }
    renderComplianceTemplates();
    renderComplianceTemplateSelect();
    renderRepositoryTemplateDefaults([
        ...(projects || []).map(p => ({ url: p.web_url, name: p.project_path, platform: 'GitLab' })),
        ...(repos || []).map(r => ({ url: r.html_url, name: r.full_name, platform: 'GitHub' })),
    ].filter(r => r.url));
    applyRepositoryDefaultTemplate();
}

function complianceTemplateTitle(key) {
    return (complianceTemplates.find(t => t.key === key) || {}).title || key;
}

function renderComplianceTemplates() {
    const box = document.getElementById('compliance-template-list');
    if (!box) return;
    if (!complianceTemplates.length) {
        box.innerHTML = '<p class="text-muted">Could not load the templates.</p>';
        return;
    }
    const isAdmin = currentUserRole === 'admin';
    box.innerHTML = complianceTemplates.map(t => `
        <div class="stat-card compliance-template-card ${t.builtin ? '' : 'custom'}" data-template="${esc(t.key)}">
            <div class="ct-head">
                <span class="ct-title">${esc(t.title)}</span>
                <span class="ct-badge">${t.builtin ? 'Built-in' : 'Custom'}</span>
            </div>
            ${t.description ? `<div class="ct-desc">${esc(t.description)}</div>` : ''}
            ${t.builtin ? '' : `<div class="approval-detail">by ${esc(t.updated_by || t.created_by)}${t.updated_at ? ', ' + esc(utcDate(t.updated_at).toLocaleDateString()) : ''}</div>`}
            <details class="ct-source"><summary>Show template</summary><pre>${esc(t.content)}</pre></details>
            <div class="ct-actions">
                <button class="btn-secondary btn-sm" onclick="generateComplianceReleaseNotes('${escJs(t.key)}')">Generate</button>
                ${isAdmin && t.builtin ? `<button class="btn-secondary btn-sm" onclick="openComplianceTemplateEditor(null, '${escJs(t.key)}')" title="Start a custom template from a copy of this one">Customize</button>` : ''}
                ${isAdmin && !t.builtin ? `<button class="btn-secondary btn-sm" onclick="openComplianceTemplateEditor('${escJs(t.key)}')">Edit</button>
                    <button class="btn-secondary btn-sm btn-danger-outline" onclick="deleteComplianceTemplate('${escJs(t.key)}')">Delete</button>` : ''}
            </div>
        </div>`).join('');
    highlightComplianceTemplate();
}

function complianceTemplateOptions(selected) {
    const group = (label, list) => list.length ? `<optgroup label="${label}">${list.map(t =>
        `<option value="${esc(t.key)}" ${t.key === selected ? 'selected' : ''}>${esc(t.title)}</option>`).join('')}</optgroup>` : '';
    return group('Built-in', complianceTemplates.filter(t => t.builtin)) + group('Custom', complianceTemplates.filter(t => !t.builtin));
}

function renderComplianceTemplateSelect() {
    const select = document.getElementById('compliance-template-select');
    if (!select) return;
    const current = select.value || complianceTemplateMeta.default;
    select.innerHTML = complianceTemplateOptions(current);
    if (!select.value) select.value = complianceTemplateMeta.default;
    highlightComplianceTemplate();
}

// The repository of the change picked in the generator.
function selectedComplianceRepository() {
    const [changeId] = (document.getElementById('compliance-change-select')?.value || '').split('|');
    const change = loadedChangesData.find(c => c.id === changeId);
    return change ? change.repository : null;
}

// Picking a change selects its repository's default format.
function applyRepositoryDefaultTemplate() {
    const select = document.getElementById('compliance-template-select');
    const hint = document.getElementById('compliance-template-hint');
    if (!select) return;
    const repo = selectedComplianceRepository();
    if (!repo) {
        if (hint) hint.textContent = '';
        return;
    }
    const own = complianceTemplateMeta.repository_defaults[repo];
    const key = own && complianceTemplates.some(t => t.key === own) ? own : complianceTemplateMeta.default;
    select.value = key;
    if (hint) hint.textContent = own ? `Default for this repository: ${complianceTemplateTitle(key)}`
                                     : `No default set for this repository; using ${complianceTemplateTitle(key)}.`;
    highlightComplianceTemplate();
}

function renderRepositoryTemplateDefaults(repositories) {
    const box = document.getElementById('compliance-repo-defaults');
    if (!box) return;
    const defaults = complianceTemplateMeta.repository_defaults || {};
    // Repositories with a default that are no longer monitored are listed too, so it can be cleared.
    const known = new Set(repositories.map(r => r.url));
    const rows = [...repositories, ...Object.keys(defaults).filter(url => !known.has(url))
        .map(url => ({ url, name: url, platform: 'not monitored' }))];
    if (!rows.length) {
        box.innerHTML = '<p class="text-muted">No monitored repositories. Add one under Repositories.</p>';
        return;
    }
    const isAdmin = currentUserRole === 'admin';
    box.innerHTML = `<table class="security-table"><thead><tr><th>Repository</th><th>Default format</th><th></th></tr></thead><tbody>
        ${rows.map(r => `<tr>
            <td><strong>${esc(r.name)}</strong> <span class="approval-detail">${esc(r.platform)}</span></td>
            <td><select class="filter-select" ${isAdmin ? '' : 'disabled title="Only admins can change it"'}
                    onchange="saveRepositoryTemplateDefault('${escJs(r.url)}', this)">
                <option value="">Built-in default (${esc(complianceTemplateTitle(complianceTemplateMeta.default))})</option>
                ${complianceTemplateOptions(defaults[r.url])}
            </select></td>
            <td class="approval-detail" data-status></td>
        </tr>`).join('')}</tbody></table>`;
}

async function saveRepositoryTemplateDefault(repository, select) {
    const status = select.closest('tr').querySelector('[data-status]');
    status.textContent = 'Saving…';
    const response = await fetch('/api/compliance-templates/defaults/repository', {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repository, template: select.value || null }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        status.innerHTML = `<span class="sig-bad">${esc(body.detail || response.status)}</span>`;
        select.value = complianceTemplateMeta.repository_defaults[repository] || '';
        return;
    }
    if (select.value) complianceTemplateMeta.repository_defaults[repository] = select.value;
    else delete complianceTemplateMeta.repository_defaults[repository];
    status.textContent = 'Saved';
    applyRepositoryDefaultTemplate();
}

// key: the custom template to edit; copyFrom: a template to start a new one from.
function openComplianceTemplateEditor(key = null, copyFrom = null) {
    const source = complianceTemplates.find(t => t.key === (key || copyFrom));
    editingComplianceTemplate = key;
    document.getElementById('compliance-template-modal-title').textContent = key ? 'Edit Compliance Template' : 'Add Compliance Template';
    document.getElementById('cte-title').value = key ? source.title : (source ? `${source.title} (custom)` : '');
    document.getElementById('cte-description').value = key ? source.description || '' : (source ? `Based on ${source.title}` : '');
    document.getElementById('cte-content').value = source ? source.content : '';
    document.getElementById('cte-error').textContent = '';
    document.getElementById('cte-placeholder-list').innerHTML = complianceTemplateMeta.placeholders.map(p =>
        `<button type="button" class="cte-placeholder" onclick="insertComplianceTemplatePlaceholder('${escJs(p.name)}')">
            <code>[${esc(p.name)}]</code><span>${esc(p.description)}</span></button>`).join('');
    checkComplianceTemplateText();
    document.getElementById('compliance-template-modal').style.display = 'flex';
    document.getElementById('cte-title').focus();
}

function closeComplianceTemplateEditor() {
    document.getElementById('compliance-template-modal').style.display = 'none';
    editingComplianceTemplate = null;
}

function insertComplianceTemplatePlaceholder(name) {
    const area = document.getElementById('cte-content');
    const text = `[${name}]`;
    const start = area.selectionStart ?? area.value.length;
    area.setRangeText(text, start, area.selectionEnd ?? start, 'end');
    area.focus();
    checkComplianceTemplateText();
}

// The same check the server makes (services/compliance_templates.py check_content).
function checkComplianceTemplateText() {
    const text = document.getElementById('cte-content').value;
    const box = document.getElementById('cte-check');
    const known = new Set(complianceTemplateMeta.placeholders.map(p => p.name));
    const used = [...new Set([...text.matchAll(/\[([A-Z][A-Z0-9_]+)\]/g)].map(m => m[1]))];
    const unknown = used.filter(n => !known.has(n));
    const notes = [];
    if (unknown.length) notes.push(`<span class="sig-bad">Unknown placeholder${unknown.length > 1 ? 's' : ''}: ${unknown.map(n => `[${esc(n)}]`).join(', ')}</span>`);
    if (used.length - unknown.length) notes.push(`${used.length - unknown.length} placeholder(s) filled from records`);
    if (text.trim() && !used.includes('SIGN_OFF_ROLES')) notes.push('No [SIGN_OFF_ROLES]: the signatures still follow the document, but it will not list who must sign');
    box.innerHTML = notes.join(' · ');
    document.getElementById('cte-save').disabled = unknown.length > 0 || !text.trim();
}

async function saveComplianceTemplate() {
    const error = document.getElementById('cte-error');
    error.textContent = '';
    const data = {
        title: document.getElementById('cte-title').value.trim(),
        description: document.getElementById('cte-description').value.trim(),
        content: document.getElementById('cte-content').value,
    };
    if (!data.title) {
        error.textContent = 'The template needs a title';
        return;
    }
    const key = editingComplianceTemplate;
    const response = await fetch(key ? `/api/compliance-templates/${encodeURIComponent(key)}` : '/api/compliance-templates', {
        method: key ? 'PUT' : 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        error.textContent = Array.isArray(body.detail) ? body.detail.map(d => d.msg).join('; ') : (body.detail || `HTTP ${response.status}`);
        return;
    }
    closeComplianceTemplateEditor();
    await loadComplianceNotesGenerator();
    document.getElementById('compliance-template-select').value = body.key;
    highlightComplianceTemplate();
}

async function deleteComplianceTemplate(key) {
    if (!confirm(`Delete the template "${complianceTemplateTitle(key)}"? Documents already generated from it are kept.`)) return;
    const response = await fetch(`/api/compliance-templates/${encodeURIComponent(key)}`, { method: 'DELETE' });
    if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        alert(`Could not delete the template: ${body.detail || response.status}`);
        return;
    }
    await loadComplianceNotesGenerator();
}

// The generator's choices, one group per repository: each release branch (the
// whole release) with its open MRs under it, then the repository's other changes.
// A value is "<change id>" or "<change id>|<MR iid>".
function releaseNotesOptions(changes) {
    const byRepo = new Map();
    for (const c of changes) {
        if (!byRepo.has(changeRepo(c))) byRepo.set(changeRepo(c), []);
        byRepo.get(changeRepo(c)).push(c);
    }
    // Synced GitLab repositories (those with open MRs) first, as on the Changes page.
    const synced = repo => byRepo.get(repo).some(isReleaseChange) ? 0 : 1;
    const repos = [...byRepo.keys()].sort((a, b) => synced(a) - synced(b) || a.localeCompare(b));
    return repos.map(repo => {
        const list = byRepo.get(repo);
        const releases = list.filter(isReleaseChange).sort((a, b) => b.payload.branch.localeCompare(a.payload.branch, undefined, { numeric: true }));
        const branches = new Set(releases.map(c => c.payload.branch));
        const options = [];
        for (const c of releases) {
            const mrs = (c.payload.merge_requests || [])
                // An MR between two release branches is listed once, under its target.
                .filter(mr => mr.target_branch === c.payload.branch || !branches.has(mr.target_branch))
                .sort((a, b) => b.iid - a.iid);
            options.push(`<option value="${esc(c.id)}">${esc(c.payload.branch)} — whole release (${mrs.length} open MR${mrs.length === 1 ? '' : 's'})</option>`);
            for (const mr of mrs) {
                options.push(`<option value="${esc(c.id)}|${esc(mr.iid)}">&nbsp;&nbsp;&nbsp;!${esc(mr.iid)} ${esc(mr.title || '')} · ${esc(mr.source_branch)} → ${esc(mr.target_branch)}${mr.author ? ' · ' + esc(mr.author) : ''}</option>`);
            }
        }
        for (const c of list.filter(c => !isReleaseChange(c))) {
            options.push(`<option value="${esc(c.id)}">${esc(c.id)} (${esc(c.environment)}) - Risk: ${esc(c.risk_score)}</option>`);
        }
        return `<optgroup label="${esc(repo)}">${options.join('')}</optgroup>`;
    }).join('');
}

// The notes are generated and frozen server-side (services/release_notes.py), so
// what is signed is exactly what is stored, and its SHA-256 is fixed.
let currentReleaseNotes = null;
// Where the sign-off of currentReleaseNotes is drawn: Settings → Templates, or Signed Releases.
let currentReleaseNotesBox = 'release-notes-signoff';

// Marks the template card matching the Compliance Format select.
function highlightComplianceTemplate() {
    const template = document.getElementById('compliance-template-select')?.value;
    document.querySelectorAll('.compliance-template-card').forEach(card =>
        card.classList.toggle('selected', card.dataset.template === template));
}

// template: the format to generate in (a template card's Generate button); without
// it, the one picked in the Compliance Format select.
async function generateComplianceReleaseNotes(template) {
    const select = document.getElementById('compliance-change-select');
    const textarea = document.getElementById('compliance-notes-output');
    const formatSelect = document.getElementById('compliance-template-select');
    if (!select || !textarea) return;
    if (template && formatSelect) formatSelect.value = template;
    template = formatSelect ? formatSelect.value : (template || 'sox_release_notes');
    highlightComplianceTemplate();
    const [changeId, mrIid] = select.value.split('|');
    if (!changeId) {
        alert('Please select a merge request or change first');
        select.focus();
        return;
    }
    textarea.value = 'Compiling compliance notes (reading the commits since the latest tag from GitLab)...';
    const response = await fetch(`/api/changes/${encodeURIComponent(changeId)}/release-notes`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(mrIid ? { mr_iid: Number(mrIid), template } : { template }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
        textarea.value = `Could not generate the release notes: ${body.detail || response.status}`;
        return;
    }
    showReleaseNotes(body);
}

function showReleaseNotes(doc) {
    currentReleaseNotes = doc;
    currentReleaseNotesBox = 'release-notes-signoff';
    document.getElementById('compliance-notes-output').value = doc.content;
    const formatSelect = document.getElementById('compliance-template-select');
    if (formatSelect && doc.template && [...formatSelect.options].some(o => o.value === doc.template)) {
        formatSelect.value = doc.template;
        highlightComplianceTemplate();
    }
    document.getElementById('btn-copy-compliance-notes').removeAttribute('disabled');
    document.getElementById('btn-pdf-compliance-notes').removeAttribute('disabled');
    renderReleaseNotesSignoff();
}

function renderReleaseNotesSignoff() {
    const box = document.getElementById(currentReleaseNotesBox);
    const doc = currentReleaseNotes;
    const roleSelect = `${currentReleaseNotesBox}-role`;
    if (!box || !doc) return;
    const problem = webauthnProblem();
    // Required roles always get a row; optional ones (DevOps, CISO…) once signed.
    const rows = doc.roles.filter(r => r.required || r.signature).map(r => {
        const s = r.signature;
        const label = `<strong>${esc(r.label)}</strong>${r.required ? '' : ' <span class="approval-detail">(optional)</span>'}`;
        if (s) {
            const ok = s.verification && s.verification.valid;
            return `<tr><td>${label}</td>
                <td>${esc(s.username)}</td>
                <td>${esc(utcDate(s.signed_at).toLocaleString())}</td>
                <td>${esc(s.key_name || 'security key')}${s.maker ? ` <span class="approval-detail">(${esc(s.maker)})</span>` : ''}
                    <div class="approval-detail">${s.user_verified ? 'PIN verified' : 'touch only, no PIN'}</div></td>
                <td>${ok ? '<span class="sig-ok">✔ valid</span>' : `<span class="sig-bad" title="${esc((s.verification || {}).error || '')}">✖ invalid</span>`}</td></tr>`;
        }
        return `<tr><td>${label}</td><td colspan="3"><em>not signed</em></td><td></td></tr>`;
    }).join('');

    // The signer is whoever is logged in; they pick the role to sign as. The
    // server enforces who may sign which role (services/release_notes.py may_sign).
    const me = doc.signer || {};
    const open = doc.roles.filter(r => !r.signature);
    const options = open.map(r => `<option value="${esc(r.role)}" ${r.can_sign ? 'disabled' : ''}>${esc(r.label)}${r.required ? '' : ' (optional)'}${r.can_sign ? ` — ${esc(r.can_sign)}` : ''}</option>`).join('');
    const firstOk = open.find(r => !r.can_sign);
    const blocker = !open.length ? 'Every role has signed.'
        : !firstOk ? 'You cannot sign any of the remaining roles (see the reasons in the list).'
        : !doc.has_security_key ? 'Add a security key first (Settings → Security Keys)'
        : problem;
    const picker = `
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin:0 0 10px;">
            <span>Signing as <strong>${esc(me.name || me.username || 'unknown')}</strong>${me.name && me.name !== me.username ? ` <span class="approval-detail">(${esc(me.username)})</span>` : ''}
                <span class="approval-detail">· Diffplane role: ${esc(me.role || 'unknown')}</span></span>
            ${open.length ? `<label for="${roleSelect}" class="approval-detail" style="margin-left:8px;">Sign-off role</label>
            <select id="${roleSelect}" class="filter-select">${options}</select>
            <button class="btn-primary btn-sm" ${blocker ? 'disabled' : ''} onclick="signReleaseNotes(document.getElementById('${roleSelect}').value, this)">Sign with security key</button>` : ''}
        </div>
        ${blocker ? `<p class="approval-detail" style="margin:0 0 8px;">${esc(blocker)}</p>` : ''}`;

    const required = doc.roles.filter(r => r.required);
    const signed = required.filter(r => r.signature).length;
    box.innerHTML = `
        <h3 style="margin:0 0 6px;">Sign-off ${doc.complete ? '<span class="sig-ok">complete</span>' : `<span class="approval-detail">${signed} of ${required.length} required</span>`}</h3>
        <p class="approval-detail" style="margin:0 0 8px;">Document <code>${esc(doc.id.slice(0, 8))}</code> · SHA-256 <code title="${esc(doc.sha256)}">${esc(doc.sha256.slice(0, 16))}…</code>
            · generated by ${esc(doc.created_by)} ${esc(utcDate(doc.created_at).toLocaleString())}
            · <a href="/api/release-notes/${encodeURIComponent(doc.id)}/evidence" download="release-notes-${esc(doc.id.slice(0, 8))}-evidence.json">evidence (JSON)</a></p>
        <p class="approval-detail" style="margin:0 0 8px;">Each signer's key signs this SHA-256. If the change moves on (new approvals, deployments), generating again gives a new document to sign.</p>
        ${picker}
        <div style="overflow-x:auto;"><table class="security-table"><thead><tr><th>Role</th><th>Signer</th><th>Signed</th><th>Key</th><th></th></tr></thead>
        <tbody>${rows}</tbody></table></div>`;
    const select = document.getElementById(roleSelect);
    if (select && firstOk) select.value = firstOk.role;
}

async function signReleaseNotes(role, button) {
    const doc = currentReleaseNotes;
    if (!doc) return;
    if (button) { button.disabled = true; button.textContent = 'Touch your key…'; }
    try {
        const start = await fetch(`/api/release-notes/${encodeURIComponent(doc.id)}/sign/options`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ role }) });
        const opts = await start.json().catch(() => ({}));
        if (!start.ok) throw new Error(opts.detail || `HTTP ${start.status}`);
        const credential = await navigator.credentials.get({ publicKey: requestOptionsFromJSON(opts.options) });
        const done = await fetch(`/api/release-notes/${encodeURIComponent(doc.id)}/sign`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ request_id: opts.request_id, credential: credentialToJSON(credential) }) });
        const body = await done.json().catch(() => ({}));
        if (!done.ok) throw new Error(body.detail || `HTTP ${done.status}`);
        currentReleaseNotes = body;
        renderReleaseNotesSignoff();
        if (currentReleaseNotesBox === 'release-detail-signoff') loadReleases(body.id);
    } catch (e) {
        alert(`Signing failed: ${webauthnError(e)}`);
        renderReleaseNotesSignoff();
    }
}

function exportReleaseNotes(kind) {
    if (!currentReleaseNotes) return;
    window.location.href = `/api/release-notes/${encodeURIComponent(currentReleaseNotes.id)}/${kind}`;
}

// --- Signed releases: every release notes document and its signatures -----------------

let loadedReleases = [];

async function loadReleases(selectId = null) {
    const box = document.getElementById('releases-list');
    if (!box) return;
    const unsigned = document.getElementById('releases-unsigned');
    box.innerHTML = '<p class="text-muted">Loading…</p>';
    const url = `/api/release-notes${unsigned && unsigned.checked ? '?include_unsigned=true' : ''}`;
    const data = await fetch(url).then(r => r.ok ? r.json() : null).catch(() => null);
    if (!data) {
        box.innerHTML = '<p class="text-muted">Could not load the release notes.</p>';
        return;
    }
    loadedReleases = data;
    renderReleasesList();
    if (selectId) highlightRelease(selectId);
}

function releaseState(r) {
    if (!r.signatures.length) return { cls: 'release-state-none', text: 'Unsigned' };
    if (!r.all_valid) return { cls: 'release-state-bad', text: 'Invalid signature' };
    if (r.complete) return { cls: 'release-state-ok', text: 'Complete' };
    return { cls: 'release-state-partial', text: `${r.required_signed} of ${r.required} required` };
}

function renderReleasesList() {
    const box = document.getElementById('releases-list');
    if (!box) return;
    const term = (document.getElementById('releases-search')?.value || '').trim().toLowerCase();
    const status = document.getElementById('releases-status')?.value || '';
    const rows = loadedReleases.filter(r => {
        if (status === 'complete' && !(r.complete && r.all_valid)) return false;
        if (status === 'partial' && r.complete) return false;
        if (status === 'invalid' && r.all_valid) return false;
        if (!term) return true;
        const hay = [r.change_id, r.repository, r.environment, r.created_by, r.sha256, r.commit_sha,
                     ...r.signatures.map(s => s.username)].join(' ').toLowerCase();
        return hay.includes(term);
    });
    if (!loadedReleases.length) {
        box.innerHTML = `<p class="text-muted">No signed release notes yet. Generate them in Settings & Compliance → Templates, then sign them with a security key.</p>`;
        return;
    }
    if (!rows.length) {
        box.innerHTML = '<p class="text-muted">No release notes match the filter.</p>';
        return;
    }
    const complete = loadedReleases.filter(r => r.complete && r.all_valid).length;
    box.innerHTML = `
        <p class="approval-detail" style="margin:0 0 8px;">${rows.length} of ${loadedReleases.length} documents · ${complete} with a complete sign-off</p>
        <div style="overflow-x:auto;"><table class="security-table releases-table"><thead><tr>
            <th>Change</th><th>Environment</th><th>Document</th><th>Generated</th><th>Signed by</th><th>Sign-off</th><th></th>
        </tr></thead><tbody>${rows.map(r => {
            const st = releaseState(r);
            const signers = r.signatures.map(s => `<div>${s.valid ? '' : '<span class="sig-bad">✖</span> '}${esc(s.label)}: <strong>${esc(s.username)}</strong>
                <span class="approval-detail">${esc(utcDate(s.signed_at).toLocaleDateString())}</span></div>`).join('') || '<span class="approval-detail">nobody</span>';
            return `<tr data-release="${esc(r.id)}" onclick="openRelease('${escJs(r.id)}')" tabindex="0"
                    onkeydown="if (event.key === 'Enter') openRelease('${escJs(r.id)}')">
                <td><strong>${esc(r.change_id)}</strong>${r.repository ? `<div class="approval-detail">${esc(r.repository)}</div>` : ''}</td>
                <td>${esc(r.environment || '—')}</td>
                <td>${r.template_title ? `<div>${esc(r.template_title)}</div>` : ''}<code title="SHA-256 ${esc(r.sha256)}">${esc(r.sha256.slice(0, 12))}</code>${r.commit_sha ? `<div class="approval-detail">commit ${esc(r.commit_sha.slice(0, 8))}</div>` : ''}</td>
                <td>${esc(utcDate(r.created_at).toLocaleString())}<div class="approval-detail">${esc(r.created_by)}</div></td>
                <td>${signers}</td>
                <td><span class="release-state ${st.cls}">${esc(st.text)}</span></td>
                <td class="releases-actions">
                    <a class="btn-secondary btn-sm" href="/api/release-notes/${encodeURIComponent(r.id)}/pdf" onclick="event.stopPropagation()" title="Download the PDF"><svg class="icon sm" aria-hidden="true"><use href="#i-download"/></svg>PDF</a>
                </td></tr>`;
        }).join('')}</tbody></table></div>`;
    if (currentReleaseNotes && currentReleaseNotesBox === 'release-detail-signoff') highlightRelease(currentReleaseNotes.id);
}

function highlightRelease(id) {
    document.querySelectorAll('.releases-table tr[data-release]').forEach(tr =>
        tr.classList.toggle('selected', tr.dataset.release === id));
}

async function openRelease(id) {
    const card = document.getElementById('release-detail-card');
    const box = document.getElementById('release-detail-signoff');
    if (!card || !box) return;
    card.style.display = 'block';
    box.innerHTML = '<p class="text-muted">Loading…</p>';
    highlightRelease(id);
    const doc = await fetch(`/api/release-notes/${encodeURIComponent(id)}`).then(r => r.ok ? r.json() : null).catch(() => null);
    if (!doc) {
        box.innerHTML = '<p class="text-muted">Could not load the document.</p>';
        return;
    }
    currentReleaseNotes = doc;
    currentReleaseNotesBox = 'release-detail-signoff';
    document.getElementById('release-detail-title').textContent = `Release notes · ${doc.change_id}`;
    document.getElementById('release-detail-content').textContent = doc.content;
    renderReleaseNotesSignoff();
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function closeReleaseDetail() {
    const card = document.getElementById('release-detail-card');
    if (card) card.style.display = 'none';
    if (currentReleaseNotesBox === 'release-detail-signoff') currentReleaseNotes = null;
    highlightRelease(null);
}

function showChangeFromRelease() {
    if (!currentReleaseNotes) return;
    const nav = document.getElementById('nav-changes');
    document.querySelectorAll('.nav-item').forEach(item => item.classList.remove('active'));
    if (nav) nav.classList.add('active');
    showSection('changes');
    showChangeDetails(currentReleaseNotes.change_id);
}

// --- Hardware security keys (WebAuthn) -----------------------------------------------

function b64urlToBytes(text) {
    const b64 = text.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((text.length + 3) % 4);
    return Uint8Array.from(atob(b64), c => c.charCodeAt(0));
}

function bytesToB64url(buffer) {
    let bin = '';
    new Uint8Array(buffer).forEach(b => { bin += String.fromCharCode(b); });
    return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function creationOptionsFromJSON(o) {
    return { ...o, challenge: b64urlToBytes(o.challenge), user: { ...o.user, id: b64urlToBytes(o.user.id) },
             excludeCredentials: (o.excludeCredentials || []).map(c => ({ ...c, id: b64urlToBytes(c.id) })) };
}

function requestOptionsFromJSON(o) {
    return { ...o, challenge: b64urlToBytes(o.challenge),
             allowCredentials: (o.allowCredentials || []).map(c => ({ ...c, id: b64urlToBytes(c.id) })) };
}

function credentialToJSON(cred) {
    const r = cred.response;
    const response = { clientDataJSON: bytesToB64url(r.clientDataJSON) };
    if (r.attestationObject) {
        response.attestationObject = bytesToB64url(r.attestationObject);
        if (r.getTransports) response.transports = r.getTransports();
    } else {
        response.authenticatorData = bytesToB64url(r.authenticatorData);
        response.signature = bytesToB64url(r.signature);
        if (r.userHandle) response.userHandle = bytesToB64url(r.userHandle);
    }
    return { id: cred.id, rawId: bytesToB64url(cred.rawId), type: cred.type, response,
             authenticatorAttachment: cred.authenticatorAttachment || undefined,
             clientExtensionResults: cred.getClientExtensionResults ? cred.getClientExtensionResults() : {} };
}

// Why this browser cannot use a security key here, or null.
function webauthnProblem() {
    if (!window.isSecureContext) return `Security keys need HTTPS (or http://localhost); this page is ${location.origin}.`;
    if (!window.PublicKeyCredential || !navigator.credentials) return 'This browser does not support security keys (WebAuthn).';
    return null;
}

function webauthnError(e) {
    if (e && e.name === 'NotAllowedError') return 'cancelled, timed out, or the key is not registered for this site.';
    if (e && e.name === 'InvalidStateError') return 'this key is already registered.';
    if (e && e.name === 'SecurityError') return `the site address does not match the configured one (${location.hostname}).`;
    return (e && e.message) || String(e);
}

let loadedSecurityKeys = null;

async function loadSecurityKeys(testResult = null) {
    const box = document.getElementById('security-keys-container');
    if (!box) return;
    const data = await fetch('/api/security-keys').then(r => r.ok ? r.json() : null).catch(() => null);
    loadedSecurityKeys = data;
    if (!data) {
        box.innerHTML = '<p class="text-muted">Could not load your security keys.</p>';
        return;
    }
    const problem = webauthnProblem();
    const originOk = (data.origins || []).includes(location.origin);
    const keys = data.keys.map(k => `<tr>
        <td><strong>${esc(k.name)}</strong>${k.maker ? `<div class="approval-detail">${esc(k.maker)}</div>` : ''}</td>
        <td class="approval-detail">${k.attestation_subject ? esc(k.attestation_subject) : 'no attestation'}${k.aaguid ? `<br>AAGUID ${esc(k.aaguid)}` : ''}</td>
        <td class="approval-detail">${esc(utcDate(k.created_at).toLocaleString())}</td>
        <td class="approval-detail">${k.last_used_at ? esc(utcDate(k.last_used_at).toLocaleString()) : 'never'}</td>
        <td><button class="btn-secondary btn-sm" onclick="removeSecurityKey(${Number(k.id)}, '${escJs(k.name)}')">Remove</button></td></tr>`).join('');
    box.innerHTML = `
        <p style="margin-top:0;">A security key (YubiKey or another FIDO2 key) signs release notes in place of a handwritten signature.
            The key keeps its private key; Diffplane stores only the public key. Each use asks you to touch the key, and to enter its PIN if it has one.</p>
        ${problem ? `<div class="security-advice"><strong>${esc(problem)}</strong></div>` : ''}
        ${!problem && !originOk ? `<div class="security-advice"><strong>This address (${esc(location.origin)}) is not one Diffplane accepts keys from.</strong>
            Open Diffplane at ${(data.origins || []).map(o => `<a href="${esc(o + location.pathname + location.search + location.hash)}">${esc(o)}</a>`).join(' or ')} (you will need to log in again there),
            or set WEBAUTHN_ORIGINS and WEBAUTHN_RP_ID. ${/^\d+\.\d+\.\d+\.\d+$|^\[/.test(location.hostname) ? 'Browsers never allow security keys on an IP address, so use a host name such as localhost.' : ''}</div>` : ''}
        ${testResult ? testResult : ''}
        ${data.keys.length ? `<div style="overflow-x:auto;"><table class="security-table"><thead><tr><th>Key</th><th>Reported by the key</th><th>Added</th><th>Last used</th><th></th></tr></thead>
            <tbody>${keys}</tbody></table></div>` : '<p class="approval-detail">You have no security key yet.</p>'}
        <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-top:12px;">
            <input type="text" id="new-key-name" placeholder="Name, e.g. YubiKey 5 NFC" maxlength="80" style="padding:8px 10px; border-radius:6px; border:1px solid var(--color-border); min-width:220px;">
            <button class="btn-primary btn-sm" onclick="addSecurityKey(this)" ${problem ? 'disabled' : ''}>Add security key</button>
            <button class="btn-secondary btn-sm" onclick="testSecurityKey(this)" ${problem || !data.keys.length ? 'disabled' : ''}>Test my key</button>
        </div>`;
}

async function addSecurityKey(button) {
    const name = (document.getElementById('new-key-name').value || '').trim() || 'Security key';
    button.disabled = true; button.textContent = 'Touch your key…';
    try {
        const start = await fetch('/api/security-keys/register/options', { method: 'POST' });
        const opts = await start.json();
        if (!start.ok) throw new Error(opts.detail || `HTTP ${start.status}`);
        const credential = await navigator.credentials.create({ publicKey: creationOptionsFromJSON(opts.options) });
        const done = await fetch('/api/security-keys/register', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ request_id: opts.request_id, name, credential: credentialToJSON(credential) }) });
        const key = await done.json().catch(() => ({}));
        if (!done.ok) throw new Error(key.detail || `HTTP ${done.status}`);
        loadSecurityKeys(`<div class="key-result ok">✔ Added <strong>${esc(key.name)}</strong>${key.maker ? `, made by ${esc(key.maker)}` : ''}.</div>`);
    } catch (e) {
        loadSecurityKeys(`<div class="key-result bad">✖ Could not add the key: ${esc(webauthnError(e))}</div>`);
    }
}

// Asks the key to sign a fresh challenge: proves Diffplane can use it through the browser.
async function testSecurityKey(button) {
    button.disabled = true; button.textContent = 'Touch your key…';
    try {
        const start = await fetch('/api/security-keys/test/options', { method: 'POST' });
        const opts = await start.json();
        if (!start.ok) throw new Error(opts.detail || `HTTP ${start.status}`);
        const credential = await navigator.credentials.get({ publicKey: requestOptionsFromJSON(opts.options) });
        const done = await fetch('/api/security-keys/test', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ request_id: opts.request_id, credential: credentialToJSON(credential) }) });
        const r = await done.json().catch(() => ({}));
        if (!done.ok) throw new Error(r.detail || `HTTP ${done.status}`);
        loadSecurityKeys(`<div class="key-result ok">✔ Diffplane sees your key: <strong>${esc(r.key.name)}</strong>${r.key.maker ? ` (${esc(r.key.maker)})` : ''} signed a test challenge and the signature checks out.
            ${r.user_verified ? 'PIN verified.' : 'Touch only: the key has no PIN set, or did not ask for it.'}</div>`);
    } catch (e) {
        loadSecurityKeys(`<div class="key-result bad">✖ The key did not answer: ${esc(webauthnError(e))}</div>`);
    }
}

async function removeSecurityKey(id, name) {
    if (!confirm(`Remove the security key "${name}"? Signatures it already made stay valid.`)) return;
    const response = await fetch(`/api/security-keys/${id}`, { method: 'DELETE' });
    if (!response.ok) alert(`Could not remove it: HTTP ${response.status}`);
    loadSecurityKeys();
}

function copyGeneratedComplianceNotes() {
    const textarea = document.getElementById('compliance-notes-output');
    if (!textarea || !textarea.value || !currentReleaseNotes) return;
    
    navigator.clipboard.writeText(textarea.value);
    alert('Compliance Release Notes copied to clipboard!');
}

// Track when all resources (images, CSS, etc.) are fully loaded
window.addEventListener('load', () => {
    performance.mark('page-fully-loaded');
    const fullLoadTime = performance.now() - PAGE_LOAD_START;
    console.log(`⏱️ [${fullLoadTime.toFixed(2)}ms] 📦 All resources loaded (window.onload)`);
    
    // Create performance summary
    const perfData = performance.getEntriesByType('navigation')[0];
    if (perfData) {
        console.log(`\n📊 Performance Summary:`);
        console.log(`   DNS Lookup: ${perfData.domainLookupEnd - perfData.domainLookupStart}ms`);
        console.log(`   TCP Connection: ${perfData.connectEnd - perfData.connectStart}ms`);
        console.log(`   Request Time: ${perfData.responseStart - perfData.requestStart}ms`);
        console.log(`   Response Time: ${perfData.responseEnd - perfData.responseStart}ms`);
        console.log(`   DOM Processing: ${perfData.domComplete - perfData.domLoading}ms`);
        console.log(`   Total Page Load: ${perfData.loadEventEnd || perfData.loadEventStart}ms\n`);
    }
});


// --- Fact graphs (ansible_facts plugin) ----------------------------------------------
// Mermaid sources come from the API with every label already escaped server-side.

let factsModal = { changeId: null, deploymentId: null, view: 'applied', changeFacts: null, source: '' };

// The "Ansible Facts Viz" page. Opened from the nav it shows the Change with
// the latest check run or captured deployment; buttons elsewhere open it on theirs.
function showFactsPage(changeId, deploymentId, view, checkRunId) {
    document.querySelectorAll('.nav-item').forEach(item => item.classList.toggle('active', item.id === 'nav-facts'));
    showSection('facts');
    loadFactsPage(changeId, deploymentId, view, checkRunId);
}

async function loadFactsPage(changeId, deploymentId, view, checkRunId) {
    const [withFacts, all] = await Promise.all([
        fetch('/api/plugins/ansible_facts/changes').then(r => r.ok ? r.json() : []).catch(() => []),
        fetch('/api/changes', { credentials: 'include' }).then(r => r.ok ? r.json() : []).catch(() => []),
    ]);
    const byId = new Map((Array.isArray(all) ? all : []).map(c => [c.id, c]));
    const label = id => {
        const c = byId.get(id);
        if (!c) return id;
        const p = c.payload || {};
        return isReleaseChange(c)
            ? `${p.branch}${p.latest_tag ? ' (' + p.latest_tag.name + ')' : ''} · ${p.project_path}`
            : `${id} · ${c.repository || ''}`;
    };
    const drawn = new Set(withFacts.map(f => f.change_id));
    const sel = document.getElementById('facts-change');
    sel.innerHTML = (withFacts.length ? `<optgroup label="With check runs or captured facts">${withFacts.map(f =>
            `<option value="${esc(f.change_id)}">${esc(label(f.change_id))} — ${f.check_runs} check run(s), ${f.deployments} deployment(s)</option>`).join('')}</optgroup>` : '')
        + `<optgroup label="Nothing drawn yet">${[...byId.keys()].filter(id => !drawn.has(id)).map(id =>
            `<option value="${esc(id)}">${esc(label(id))}</option>`).join('')}</optgroup>`;
    const latest = withFacts[0];
    changeId = changeId || factsModal.changeId || (latest && latest.change_id) || sel.options[0]?.value;
    if (!changeId) {
        document.getElementById('facts-notes').textContent = 'No changes yet.';
        return;
    }
    sel.value = changeId;
    if (!view) {
        const f = withFacts.find(x => x.change_id === changeId);
        view = f && f.check_runs ? 'check' : f && f.deployments ? 'applied' : 'plan';
    }
    await openFactsView(changeId, deploymentId, view, checkRunId);
}

async function openFactsView(changeId, deploymentId, view, checkRunId) {
    factsModal = { changeId, deploymentId, view: view || factsModal.view || 'check', changeFacts: null, source: '',
                   checkRunId };
    view = factsModal.view;
    const r = await fetch(`/api/plugins/ansible_facts/changes/${encodeURIComponent(changeId)}`);
    factsModal.changeFacts = r.ok ? await r.json() : { deployments: [], environments: [] };
    const deps = factsModal.changeFacts.deployments || [];
    if (!factsModal.deploymentId && deps.length) factsModal.deploymentId = deps[0].deployment_id;
    const depSel = document.getElementById('facts-deployment');
    depSel.innerHTML = deps.map(d => `<option value="${esc(d.deployment_id)}">${esc(d.environment)} · ${esc(d.deployment_id)}${d.kind === 'rollback' ? ' (rollback)' : ''}</option>`).join('');
    depSel.value = factsModal.deploymentId || '';
    const deployed = new Set(deps.map(d => d.environment));
    const envs = factsModal.changeFacts.environments || [];
    document.getElementById('facts-environment').innerHTML = envs
        .map(e => `<option value="${esc(e)}">${esc(e)}${deployed.has(e) ? ' (deployed)' : ''}</option>`).join('');
    const notDeployed = envs.find(e => !deployed.has(e));
    if (notDeployed) document.getElementById('facts-environment').value = notDeployed;
    setFactsView(view);
}

function setFactsView(view) {
    factsModal.view = view;
    document.querySelectorAll('#facts-view .facts-tab').forEach(b => b.classList.toggle('active', b.dataset.view === view));
    document.getElementById('facts-deployment-wrap').style.display = ['plan', 'check'].includes(view) ? 'none' : '';
    document.getElementById('facts-environment-wrap').style.display = view === 'plan' ? '' : 'none';
    document.getElementById('facts-host-wrap').style.display = view === 'topology' ? '' : 'none';
    document.getElementById('facts-check-wrap').style.display = view === 'check' ? '' : 'none';
    document.getElementById('facts-check-upload').style.display = view === 'check' ? '' : 'none';
    if (view === 'check') {
        loadCheckRuns(factsModal.checkRunId).then(loadFactsGraph);
        return;
    }
    loadFactsGraph();
}

async function loadCheckRuns(selectId) {
    const r = await fetch(`/api/plugins/ansible_facts/changes/${encodeURIComponent(factsModal.changeId)}/check-runs`);
    const runs = r.ok ? await r.json() : [];
    const sel = document.getElementById('facts-check');
    sel.innerHTML = runs.map(c => `<option value="${esc(c.id)}">#${esc(c.id)} · ${esc(c.environment)} · ${esc(c.source)} · ${utcDate(c.recorded_at).toLocaleString()}</option>`).join('');
    if (selectId) sel.value = String(selectId);
}

async function uploadCheckLog() {
    const file = document.getElementById('facts-check-file').files[0];
    const environment = document.getElementById('facts-check-env').value.trim();
    const notes = document.getElementById('facts-notes');
    if (!file || !environment) { notes.textContent = 'Choose the log file and the environment it ran against.'; return; }
    const url = `/api/plugins/ansible_facts/changes/${encodeURIComponent(factsModal.changeId)}/check-runs/log`
        + `?environment=${encodeURIComponent(environment)}&source_ref=${encodeURIComponent(file.name)}`;
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: await file.text() });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { notes.textContent = `Upload failed: ${data.detail || r.statusText}`; return; }
    await loadCheckRuns(data.check_run_id);
    loadFactsGraph();
}

// The diffs behind a check run's graph, one entry per task, target and diff.
async function renderCheckResults(checkRunId) {
    const el = document.getElementById('facts-plan');
    const r = await fetch(`/api/plugins/ansible_facts/check-runs/${encodeURIComponent(checkRunId)}`);
    if (!r.ok) { el.innerHTML = ''; return; }
    const run = await r.json();
    const groups = new Map();
    for (const x of run.results || []) {
        const key = [x.task, x.target, x.status, x.diff || x.message || ''].join('\u0000');
        if (!groups.has(key)) groups.set(key, { ...x, hosts: [] });
        groups.get(key).hosts.push(x.host);
    }
    el.innerHTML = `<details open><summary>What would change (${groups.size})</summary>${[...groups.values()].map(g => `
        <details class="facts-check-item"><summary><span class="status-badge status-${g.status === 'changed' ? 'running' : 'failed'}">${esc(g.status)}</span>
            ${esc(g.role ? g.role + ' : ' : '')}${esc(g.task)} ${g.module ? `<code>${esc(g.module)}</code>` : ''} ${esc(g.target || '')}
            ${g.diff ? `<span class="text-muted">+${esc(g.plus)} −${esc(g.minus)}</span>` : ''}
            <span class="text-muted">· ${esc(g.hosts.join(', '))}</span></summary>
            <pre>${esc(g.diff || g.message || '(no diff reported by the module)')}</pre></details>`).join('')}</details>
        <p class="text-muted">Source: ${esc(run.source)} ${run.source_ref ? esc(run.source_ref) : ''} · recorded by ${esc(run.recorded_by || '')}</p>`;
}

function factsGraphUrl() {
    const dep = encodeURIComponent(document.getElementById('facts-deployment').value || '');
    const change = encodeURIComponent(factsModal.changeId);
    const host = document.getElementById('facts-host').value;
    switch (factsModal.view) {
        case 'plan':
            return `/api/plugins/ansible_facts/changes/${change}/plan?environment=${encodeURIComponent(document.getElementById('facts-environment').value || '')}`;
        case 'check':
            return `/api/plugins/ansible_facts/check-runs/${encodeURIComponent(document.getElementById('facts-check').value || '')}/graph`;
        case 'topology':
            return `/api/plugins/ansible_facts/deployments/${dep}/topology` + (host ? `?host=${encodeURIComponent(host)}` : '');
        default:
            return `/api/plugins/ansible_facts/deployments/${dep}/graph?kind=${factsModal.view}`;
    }
}

async function loadFactsGraph() {
    const graph = document.getElementById('facts-graph');
    const notes = document.getElementById('facts-notes');
    graph.innerHTML = '<div class="loading">Loading…</div>';
    notes.textContent = '';
    if (factsModal.view === 'check' && !document.getElementById('facts-check').value) {
        graph.innerHTML = '<p class="text-muted">No check runs for this change yet. Upload the log of <code>ansible-playbook --check --diff</code> above, or push it from CI.</p>';
        document.getElementById('facts-plan').innerHTML = '';
        return;
    }
    if (!['plan', 'check'].includes(factsModal.view) && !document.getElementById('facts-deployment').value) {
        graph.innerHTML = '<p class="text-muted">No deployment of this change has facts yet.</p>';
        return;
    }
    const r = await fetch(factsGraphUrl());
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
        graph.innerHTML = `<p class="text-muted">${esc(data.detail || r.statusText)}</p>`;
        return;
    }
    if (factsModal.view === 'topology') {
        const sel = document.getElementById('facts-host');
        sel.innerHTML = (data.hosts || []).map(h => `<option value="${esc(h)}">${esc(h)}</option>`).join('');
        sel.value = data.host;
    }
    notes.textContent = (data.notes || []).join(' · ');
    factsModal.source = data.mermaid || '';
    document.getElementById('facts-source').textContent = factsModal.source;
    if (factsModal.view === 'check') renderCheckResults(document.getElementById('facts-check').value);
    else renderFactsPlan();
    if (!window.mermaid) {
        graph.innerHTML = '<p style="color:#dc2626">The graph library did not load; the Mermaid source is below.</p>';
        return;
    }
    try {
        const { svg } = await window.mermaid.render(`facts-graph-${Date.now()}`, factsModal.source);
        graph.innerHTML = svg;
    } catch (err) {
        console.error('Facts graph failed', err);
        graph.innerHTML = `<p style="color:#dc2626">Could not draw this graph (${esc(err.message || err)}); the Mermaid source is below.</p>`;
    }
}

async function renderFactsPlan() {
    const el = document.getElementById('facts-plan');
    const dep = document.getElementById('facts-deployment').value;
    if (['plan', 'check'].includes(factsModal.view) || !dep) { el.innerHTML = ''; return; }
    const r = await fetch(`/api/plugins/ansible_facts/deployments/${encodeURIComponent(dep)}?limit=1`);
    if (!r.ok) { el.innerHTML = ''; return; }
    const run = await r.json();
    const plan = run.plan || {};
    const hosts = [...new Set((run.hosts || []).map(h => h.host))];
    const list = (items) => items.length ? `<ul>${items.map(i => `<li><code>${esc(i)}</code></li>`).join('')}</ul>` : '<p class="text-muted">none</p>';
    const reasons = plan.reasons || {};
    el.innerHTML = `
        <details><summary>What was captured, from the repository's code</summary>
            <p>Fact modules: ${esc((plan.fact_modules || []).join(', ') || 'none')} ·
               Commands: ${esc(Object.keys(plan.commands || {}).join(', ') || 'none')} ·
               Files: ${(plan.files || []).length}</p>
            ${list((plan.files || []).map(f => f + (reasons[f] ? '  ← ' + reasons[f][0] : '')))}
            <p>Not resolved (not captured):</p>${list(plan.unresolved || [])}
            <p>Read: ${esc((plan.scanned || []).join(', '))}</p>
        </details>
        <details><summary>Raw facts</summary>
            ${hosts.map(h => `${esc(h)}: ${['before', 'after'].map(p =>
                `<a href="/api/plugins/ansible_facts/deployments/${encodeURIComponent(dep)}/facts?host=${encodeURIComponent(h)}&phase=${p}" target="_blank" rel="noopener">${p}</a>`).join(' · ')}`).join('<br>')}
        </details>`;
}

function copyFactsSource() {
    navigator.clipboard.writeText(factsModal.source || '').catch(() => {});
}
