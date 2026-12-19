// Runners page of the governed_runner plugin, served from plugins/governed_runner/web/
// and loaded by the core UI (loadPluginPages in web/app.js) while the plugin is
// enabled. Uses the core helpers esc, utcDate and the globals currentUsername /
// currentUserRole. Auditors and viewers see everything here and change nothing.

registerPluginPage('runners', { show: () => loadRunners() });

const RUNNERS_API = '/api/plugins/governed_runner';
let runnersData = null;

function runnerTable(rows, cols) {
    if (!rows.length) return '<p class="text-muted">None.</p>';
    return `<table class="security-table"><thead><tr>${cols.map(c => `<th>${c[0]}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(r => `<tr>${cols.map(c => `<td>${c[1](r)}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

function runnerWhere(p) {
    const d = p.definition || {};
    if (p.kind === 'receptor') return `Receptor node <code>${esc(d.node_id)}</code>${d.datacenter ? ` (${esc(d.datacenter)})` : ''}`;
    const place = p.kind === 'ecs' ? `ECS ${esc(d.launch_type || 'FARGATE')} · cluster <code>${esc(d.cluster)}</code> · family <code>${esc(d.task_definition_family)}</code>`
        : `EKS <code>${esc(d.cluster)}</code> · <code>${esc(d.namespace)}/${esc(d.service_account)}</code>`;
    return `${place}<div class="approval-detail">${d.environment ? `<strong>${esc(d.environment)}</strong> · ` : ''}account ${esc(d.account_id)} · ${esc(d.region)} · role ${d.role_arn ? `<code>${esc(d.role_arn)}</code>` : "Diffplane's own"}</div>`;
}

function runnerImage(p) {
    const d = p.definition || {};
    if (p.kind === 'receptor') return '–';
    const env = Object.keys(d.env || {});
    return `<code>${esc(d.image)}</code><div class="approval-detail"><code>${esc(d.image_digest)}</code></div>
        <div class="approval-detail">${env.length ? `env: ${env.map(esc).join(', ')}` : 'no environment variables'}${(d.secret_refs || []).length ? ` · Kubernetes Secrets: ${d.secret_refs.map(esc).join(', ')}` : ''}</div>`;
}

function runnerDecision(p) {
    return `<span class="${p.status === 'approved' ? '' : 'rejected'}">${esc(p.status)}</span> by ${esc(p.decided_by)}${p.signed ? ' · signed' : ''}
        <div class="approval-detail">${esc(utcDate(p.decided_at).toLocaleString())}${p.comment ? ` · ${esc(p.comment)}` : ''}</div>`;
}

async function loadRunners() {
    const response = await fetch(`${RUNNERS_API}/runners`);
    if (!response.ok) {
        document.getElementById('runners-in-force').innerHTML = `<p class="rejected">Could not load runners (${response.status}).</p>`;
        return;
    }
    const data = runnersData = await response.json();
    const isAdmin = currentUserRole === 'admin';
    document.getElementById('runners-propose-card').style.display = isAdmin ? '' : 'none';
    const copy = document.getElementById('runner-copy');
    copy.innerHTML = '<option value="">a blank form</option>' + data.runners.filter(r => r.in_force)
        .map(r => `<option value="${esc(r.runner_id)}">${esc(r.runner_id)} (version #${esc(r.in_force.id)})</option>`).join('');

    const cfg = data.config || {};
    const select = document.getElementById('runner-environment');
    const chosen = select.value;
    select.innerHTML = (cfg.environments || []).map(e =>
        `<option value="${esc(e.name)}">${esc(e.name)}${e.description ? ` (${esc(e.description)})` : ''}</option>`).join('')
        || '<option value="">none in the Helm chart</option>';
    if (chosen) select.value = chosen;
    runnerEnvironmentChanged();
    let warn = !cfg.runner_url
        ? '<p class="rejected">GOVERNED_RUNNER_URL is not set: ECS and EKS runners cannot be started until it is.</p>' : '';
    if (cfg.environments_error) warn += `<p class="rejected">${esc(cfg.environments_error)}</p>`;
    else if (!(cfg.environments || []).length)
        warn += '<p class="approval-detail">No AWS environments in the Helm chart (governedRunner.environments): only Receptor runners can be added.</p>';
    document.getElementById('runners-in-force').innerHTML = warn + runnerTable(data.runners, [
        ['Runner', r => `<strong>${esc(r.runner_id)}</strong>${r.in_force ? `<div class="approval-detail">version #${esc(r.in_force.id)}</div>` : ''}`],
        ['Where', r => r.error ? `<span class="rejected">Unusable: ${esc(r.error)}</span>`
            : !r.in_force ? '<span class="approval-detail">no approved version yet</span>'
            : r.retired ? '<span class="rejected">retired</span>' : runnerWhere(r.in_force)],
        ['Image', r => r.in_force && !r.retired ? runnerImage(r.in_force) : '–'],
        ['Approved', r => r.in_force ? `${esc(r.in_force.decided_by)} (proposed by ${esc(r.in_force.proposed_by)})${r.in_force.signed ? ' · signed' : ''}
            <div class="approval-detail">${esc(utcDate(r.in_force.decided_at).toLocaleString())}</div>` : '–'],
        ['', r => isAdmin && r.in_force && !r.retired
            ? `<button class="btn-secondary btn-sm" onclick="retireRunner('${esc(r.runner_id)}', this)">Retire</button>` : ''],
    ]);

    document.getElementById('runners-pending').innerHTML = runnerTable(data.pending, [
        ['#', p => esc(p.id)],
        ['Runner', p => `<strong>${esc(p.runner_id)}</strong>${p.retire ? ' <span class="rejected">retire</span>' : ''}`],
        ['Where', runnerWhere],
        ['Image', runnerImage],
        ['Reason', p => esc(p.reason)],
        ['Proposed by', p => `${esc(p.proposed_by)}<div class="approval-detail">${esc(utcDate(p.proposed_at).toLocaleString())}</div>`],
        ['', p => !isAdmin ? '' : p.proposed_by === currentUsername
            ? '<span class="approval-detail">Waiting for another admin</span>'
            : `<button class="btn-primary btn-sm" onclick="decideRunner(${Number(p.id)}, 'approve', this)">Approve</button>
               <button class="btn-secondary btn-sm" onclick="decideRunner(${Number(p.id)}, 'reject', this)">Reject</button>`],
    ]);

    document.getElementById('runners-launches').innerHTML = runnerTable(data.launches, [
        ['Started', l => esc(utcDate(l.created_at).toLocaleString())],
        ['Deployment', l => `<code>${esc(l.deployment_id)}</code>`],
        ['Runner', l => `${esc(l.runner_id)} #${esc(l.version)}`],
        ['Status', l => `<span class="${['failed', 'timeout'].includes(l.status) ? 'rejected' : ''}">${esc(l.status)}</span>${l.exit_code !== null ? ` · exit ${esc(l.exit_code)}` : ''}
            ${l.stop_reason ? `<div class="approval-detail">${esc(l.stop_reason)}</div>` : ''}`],
        ['Task / Job', l => l.external_id ? `<code>${esc(l.external_id)}</code>` : '–'],
        ['AWS session', l => l.aws_session ? `<code>${esc(l.aws_session.assumed_role_arn || l.aws_session.session_name)}</code>` : '–'],
    ]);

    document.getElementById('runners-history').innerHTML = runnerTable(data.history, [
        ['#', p => esc(p.id)],
        ['Runner', p => `${esc(p.runner_id)}${p.retire ? ' (retire)' : ''}`],
        ['Where', runnerWhere],
        ['Image', runnerImage],
        ['Decision', runnerDecision],
        ['Proposed by', p => `${esc(p.proposed_by)}: ${esc(p.reason)}`],
    ]);
    runnerKindChanged();
}

function runnerKindChanged() {
    const kind = document.getElementById('runner-kind').value;
    document.querySelectorAll('.runner-aws').forEach(el => { el.style.display = kind === 'receptor' ? 'none' : ''; });
    document.querySelectorAll('.runner-receptor').forEach(el => { el.style.display = kind === 'receptor' ? '' : 'none'; });
    document.querySelectorAll('.runner-ecs').forEach(el => { el.style.display = kind === 'ecs' ? '' : 'none'; });
    document.querySelectorAll('.runner-eks').forEach(el => { el.style.display = kind === 'eks' ? '' : 'none'; });
}

function runnerEnvironmentChanged() {
    const name = document.getElementById('runner-environment').value;
    const e = ((runnersData && runnersData.config && runnersData.config.environments) || []).find(x => x.name === name);
    document.getElementById('runner-environment-detail').innerHTML = !e ? '–'
        : `account <code>${esc(e.account_id)}</code> · ${esc(e.region)} · role ${e.role_arn ? `<code>${esc(e.role_arn)}</code>` : "Diffplane's own"}`
          + `${e.external_id ? ` · external id <code>${esc(e.external_id)}</code>` : ''}`
          + ` · deployments to ${e.deploy_environments.length ? e.deploy_environments.map(esc).join(', ') : 'any environment'}`;
}

function runnerVal(id) { return document.getElementById(id).value.trim(); }
function runnerList(id) { return runnerVal(id).split(/[\s,]+/).filter(Boolean); }

function runnerDefinition() {
    const kind = document.getElementById('runner-kind').value;
    if (kind === 'receptor') return { kind, definition: { node_id: runnerVal('runner-node'), datacenter: runnerVal('runner-dc') || null } };
    const env = {};
    for (const line of runnerVal('runner-env').split('\n')) {
        const t = line.trim();
        if (!t || t.startsWith('#')) continue;
        const i = t.indexOf('=');
        if (i < 1) throw new Error(`"${t}" is not NAME=value`);
        env[t.slice(0, i).trim()] = t.slice(i + 1);
    }
    let command = null;
    if (runnerVal('runner-command')) {
        try { command = JSON.parse(runnerVal('runner-command')); } catch (e) { throw new Error('Command must be a JSON list'); }
    }
    // Account, region, role and external id are filled in by Diffplane from the Helm chart.
    const d = {
        environment: runnerVal('runner-environment'),
        cluster: runnerVal('runner-cluster'), image: runnerVal('runner-image'), image_digest: runnerVal('runner-digest'),
        env, command, tofu_binary: runnerVal('runner-binary'), timeout_minutes: Number(runnerVal('runner-timeout') || 60),
    };
    if (kind === 'ecs') Object.assign(d, {
        task_definition_family: runnerVal('runner-family'), container_name: runnerVal('runner-container'),
        subnets: runnerList('runner-subnets'), security_groups: runnerList('runner-sgs'),
        register_task_definition: document.getElementById('runner-register').checked,
    });
    else Object.assign(d, {
        namespace: runnerVal('runner-namespace'), service_account: runnerVal('runner-sa'),
        secret_refs: runnerList('runner-secret-refs'),
    });
    return { kind, definition: d };
}

function runnerCopyFrom() {
    const id = document.getElementById('runner-copy').value;
    const r = (runnersData && runnersData.runners || []).find(x => x.runner_id === id);
    if (!r || !r.in_force) return;
    const p = r.in_force, d = p.definition || {};
    const set = (el, v) => { document.getElementById(el).value = v === undefined || v === null ? '' : v; };
    set('runner-id', p.runner_id);
    set('runner-kind', p.kind);
    runnerKindChanged();
    if (p.kind === 'receptor') { set('runner-node', d.node_id); set('runner-dc', d.datacenter); return; }
    if (d.environment) set('runner-environment', d.environment);
    runnerEnvironmentChanged();
    set('runner-cluster', d.cluster); set('runner-image', d.image);
    set('runner-digest', d.image_digest); set('runner-binary', d.tofu_binary); set('runner-timeout', d.timeout_minutes);
    set('runner-env', Object.entries(d.env || {}).map(([k, v]) => `${k}=${v}`).join('\n'));
    set('runner-command', d.command ? JSON.stringify(d.command) : '');
    set('runner-family', d.task_definition_family); set('runner-container', d.container_name);
    set('runner-subnets', (d.subnets || []).join(', ')); set('runner-sgs', (d.security_groups || []).join(', '));
    document.getElementById('runner-register').checked = d.register_task_definition !== false;
    set('runner-namespace', d.namespace); set('runner-sa', d.service_account);
    set('runner-secret-refs', (d.secret_refs || []).join(', '));
}

async function runnerPost(path, body) {
    const response = await fetch(`${RUNNERS_API}${path}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail || response.status));
    return result;
}

async function testRunnerAccess(button) {
    const out = document.getElementById('runner-access-result');
    button.disabled = true;
    out.innerHTML = 'Assuming the role…';
    try {
        const { kind, definition } = runnerDefinition();
        const r = await runnerPost('/aws/test', { kind, definition });
        const lines = [];
        if (r.session) lines.push(`Session <code>${esc(r.session.assumed_role_arn || r.session.session_name)}</code>`);
        for (const [k, v] of Object.entries(r)) {
            if (['kind', 'session', 'ok'].includes(k)) continue;
            const text = Array.isArray(v) ? v.join(', ') : v;
            lines.push(`<span class="${k.endsWith('error') ? 'rejected' : ''}">${esc(k.replace(/_/g, ' '))}: ${esc(text)}</span>`);
        }
        out.innerHTML = `<strong class="${r.ok ? '' : 'rejected'}">${r.ok ? 'Access works' : 'Access is incomplete'}</strong><div class="approval-detail">${lines.join('<br>')}</div>`;
    } catch (e) {
        out.innerHTML = `<span class="rejected">${esc(e.message)}</span>`;
    } finally { button.disabled = false; }
}

async function resolveRunnerImage(button) {
    const out = document.getElementById('runner-image-result');
    button.disabled = true;
    out.textContent = 'Asking the registry…';
    try {
        const { kind, definition } = runnerDefinition();
        const r = await runnerPost('/images/resolve', { image: runnerVal('runner-image'), definition: { ...definition, kind } });
        document.getElementById('runner-image').value = r.image.split('@')[0];
        document.getElementById('runner-digest').value = r.image_digest;
        out.textContent = `Pinned to ${r.image_digest} (${r.source}${r.pushed_at ? `, pushed ${r.pushed_at}` : ''}).`;
    } catch (e) {
        out.innerHTML = `<span class="rejected">${esc(e.message)}</span>`;
    } finally { button.disabled = false; }
}

async function proposeRunner(button) {
    const out = document.getElementById('runner-propose-result');
    button.disabled = true;
    try {
        const { kind, definition } = runnerDefinition();
        const r = await runnerPost('/runners/proposals', {
            runner_id: runnerVal('runner-id'), kind, definition, reason: runnerVal('runner-reason'),
        });
        out.textContent = `Proposed as version #${r.id}; another admin must approve it.`;
        loadRunners();
    } catch (e) {
        out.innerHTML = `<span class="rejected">Not proposed: ${esc(e.message)}</span>`;
    } finally { button.disabled = false; }
}

async function retireRunner(runnerId, button) {
    // The reason comes from the form's Reason field (the UI uses no dialogs).
    const why = runnerVal('runner-reason');
    if (!why) {
        document.getElementById('runner-propose-result').innerHTML = '<span class="rejected">Write the reason in the Reason field first.</span>';
        return;
    }
    button.disabled = true;
    try {
        const r = await runnerPost('/runners/proposals', { runner_id: runnerId, kind: 'ecs', retire: true, reason: why });
        document.getElementById('runner-propose-result').textContent = `Retirement proposed as #${r.id}; another admin must approve it.`;
        loadRunners();
    } catch (e) {
        document.getElementById('runner-propose-result').innerHTML = `<span class="rejected">${esc(e.message)}</span>`;
    } finally { button.disabled = false; }
}

async function decideRunner(id, action, button) {
    button.disabled = true;
    try {
        await runnerPost(`/runners/proposals/${id}/${action}`, {});
        loadRunners();
    } catch (e) {
        button.closest('td').insertAdjacentHTML('beforeend', `<div class="rejected">${esc(e.message)}</div>`);
        button.disabled = false;
    }
}
