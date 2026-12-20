// Terraform State page of the tfstate_parser plugin, served from
// plugins/tfstate_parser/web/ and loaded by the core UI (loadPluginPages in
// web/app.js) while the plugin is enabled. It uses the core helpers esc,
// escJs and mermaidLabel, and the Mermaid library the core page loads.

registerPluginPage('tfstate', { show: () => switchTFStateTab(currentTFStateTab) });
document.addEventListener('diffplane:theme', () => tfRedrawForTheme());

// Stored timestamps are UTC without a zone suffix (core helper utcDate).
const tfsWhen = t => t ? utcDate(t).toLocaleString() : '';

let currentTFStateTab = 'history';
let activeCompareFilters = { added: true, modified: true, removed: true };
let lastComparisonData = null;
let currentViewerResources = [];

function switchTFStateTab(tab) {
    currentTFStateTab = tab;
    
    // Toggle active tab buttons and panels
    ['history', 'compare', 'viewer', 'editor'].forEach(name => {
        document.getElementById(`tfstate-tab-${name}`).className = tab === name ? 'btn-primary-small' : 'btn-secondary-small';
        document.getElementById(`tfstate-${name}-panel`).style.display = tab === name ? 'block' : 'none';
    });
    
    if (tab === 'history') {
        loadTFStates();
    } else if (tab === 'compare') {
        refreshCompareDropdowns();
    } else if (tab === 'viewer') {
        refreshViewerDropdown();
    } else if (tab === 'editor') {
        tfeRefreshSources();
    }
}

function handleStateFileUpload(event) {
    const file = event.target.files[0];
    if (!file) return;
    
    const reader = new FileReader();
    reader.onload = function(e) {
        document.getElementById('tfstate-ingest-raw').value = e.target.result;
    };
    reader.readAsText(file);
}

async function submitTFState() {
    const workspace = document.getElementById('tfstate-ingest-workspace').value.trim();
    const changeId = document.getElementById('tfstate-ingest-change-id').value.trim() || null;
    const rawJSON = document.getElementById('tfstate-ingest-raw').value.trim();
    const resultEl = document.getElementById('tfstate-ingest-result');
    
    if (!workspace || !rawJSON) {
        if (resultEl) {
            resultEl.textContent = 'Workspace and State JSON are required';
            resultEl.style.color = '#dc2626';
        }
        return;
    }
    
    let stateData;
    try {
        stateData = JSON.parse(rawJSON);
    } catch (e) {
        if (resultEl) {
            resultEl.textContent = 'Invalid JSON: ' + e.message;
            resultEl.style.color = '#dc2626';
        }
        return;
    }
    
    if (resultEl) {
        resultEl.textContent = 'Ingesting state...';
        resultEl.style.color = 'var(--text-muted)';
    }
    
    try {
        const response = await fetch('/api/plugins/tfstate_parser/ingest', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ workspace, change_id: changeId, state_data: stateData })
        });
        
        if (response.ok) {
            const data = await response.json();
            if (resultEl) {
                resultEl.textContent = `State ingested (ID: ${data.id}, Serial: ${data.serial})`;
                resultEl.style.color = '#16a34a';
            }
            document.getElementById('tfstate-ingest-raw').value = '';
            document.getElementById('tfstate-ingest-file').value = '';
            loadTFStates();
        } else {
            const err = await response.json();
            if (resultEl) {
                resultEl.textContent = '' + (err.detail || 'Ingestion failed');
                resultEl.style.color = '#dc2626';
            }
        }
    } catch (e) {
        if (resultEl) {
            resultEl.textContent = '' + e.message;
            resultEl.style.color = '#dc2626';
        }
    }
}

async function loadTFStates() {
    const filterWorkspace = document.getElementById('tfstate-filter-workspace').value.trim();
    const listContainer = document.getElementById('tfstate-history-list');
    if (!listContainer) return;
    
    listContainer.innerHTML = 'Loading states...';
    
    let url = '/api/plugins/tfstate_parser/states';
    if (filterWorkspace) {
        url += `?workspace=${encodeURIComponent(filterWorkspace)}`;
    }
    
    try {
        const response = await fetch(url);
        if (!response.ok) throw new Error('Failed to fetch states');
        const states = await response.json();
        
        if (states.length === 0) {
            listContainer.innerHTML = '<p style="color:var(--text-muted)">No state snapshots ingested yet.</p>';
            return;
        }
        
        let html = `
            <table style="width:100%; border-collapse:collapse; text-align:left;">
                <thead>
                    <tr style="border-bottom:2px solid var(--border); color:var(--text-muted); font-size:0.85rem;">
                        <th style="padding:10px 12px;">ID</th>
                        <th style="padding:10px 12px;">Workspace</th>
                        <th style="padding:10px 12px;">Serial</th>
                        <th style="padding:10px 12px;">OpenTofu Version</th>
                        <th style="padding:10px 12px;">Linked Change</th>
                        <th style="padding:10px 12px;">Ingested At</th>
                        <th style="padding:10px 12px; text-align:right;">Actions</th>
                    </tr>
                </thead>
                <tbody>
        `;
        
        states.forEach(s => {
            const created = tfsWhen(s.created_at);
            html += `
                <tr style="border-bottom:1px solid var(--border); font-size:0.9rem;">
                    <td style="padding:10px 12px; font-weight:bold;">${esc(s.id)}</td>
                    <td style="padding:10px 12px;"><span class="badge" style="background:var(--color-primary);">${esc(s.workspace)}</span></td>
                    <td style="padding:10px 12px;">#${esc(s.serial)}</td>
                    <td style="padding:10px 12px; color:var(--text-muted);">${esc(s.terraform_version || 'N/A')}</td>
                    <td style="padding:10px 12px;">${s.change_id ? `<span class="badge" style="background:var(--border);">${esc(s.change_id)}</span>` : '<span style="color:var(--text-muted)">None</span>'}</td>
                    <td style="padding:10px 12px; color:var(--text-muted);">${created}</td>
                    <td style="padding:10px 12px; text-align:right;">
                        <button class="btn-secondary-small" onclick="selectStateInViewer(${Number(s.id)})">View</button>
                        <button class="btn-secondary-small" onclick="selectStateForCompare(${Number(s.id)})">Compare</button>
                        <button class="btn-secondary-small" onclick="editStateInEditor(${Number(s.id)})">Edit</button>
                    </td>
                </tr>
            `;
        });
        
        html += '</tbody></table>';
        listContainer.innerHTML = html;
    } catch (e) {
        listContainer.innerHTML = `<p style="color:#dc2626">Error loading state history: ${esc(e.message)}</p>`;
    }
}

async function refreshCompareDropdowns() {
    try {
        const response = await fetch('/api/plugins/tfstate_parser/workspaces');
        if (!response.ok) throw new Error('Failed to fetch workspaces');
        const workspaces = await response.json();
        
        const selectA = document.getElementById('tfstate-compare-workspace-a');
        const selectB = document.getElementById('tfstate-compare-workspace-b');
        
        if (selectA && selectB) {
            selectA.innerHTML = '';
            selectB.innerHTML = '';
            
            workspaces.forEach(w => {
                const optA = document.createElement('option');
                optA.value = w;
                optA.textContent = w;
                selectA.appendChild(optA);
                
                const optB = document.createElement('option');
                optB.value = w;
                optB.textContent = w;
                selectB.appendChild(optB);
            });
            
            // Default select second workspace if available
            if (workspaces.length > 1) {
                selectB.selectedIndex = 1;
            }
        }
    } catch (e) {
        console.error('Error loading workspaces list:', e);
    }
}

function toggleCompareSelectors() {
    const typeA = document.getElementById('tfstate-compare-type-a').value;
    document.getElementById('compare-workspace-selector-a').style.display = typeA === 'workspace' ? 'block' : 'none';
    document.getElementById('compare-id-selector-a').style.display = typeA === 'state_id' ? 'block' : 'none';
    
    const typeB = document.getElementById('tfstate-compare-type-b').value;
    document.getElementById('compare-workspace-selector-b').style.display = typeB === 'workspace' ? 'block' : 'none';
    document.getElementById('compare-id-selector-b').style.display = typeB === 'state_id' ? 'block' : 'none';
}

async function compareEnvironments() {
    const typeA = document.getElementById('tfstate-compare-type-a').value;
    const typeB = document.getElementById('tfstate-compare-type-b').value;
    
    let url = '/api/plugins/tfstate_parser/compare?';
    
    if (typeA === 'workspace') {
        const wsA = document.getElementById('tfstate-compare-workspace-a').value;
        if (!wsA) return alert('Select Workspace A');
        url += `workspace_a=${encodeURIComponent(wsA)}`;
    } else {
        const idA = document.getElementById('tfstate-compare-id-a').value;
        if (!idA) return alert('Enter State ID A');
        url += `state_id_a=${idA}`;
    }
    
    url += '&';
    
    if (typeB === 'workspace') {
        const wsB = document.getElementById('tfstate-compare-workspace-b').value;
        if (!wsB) return alert('Select Workspace B');
        url += `workspace_b=${encodeURIComponent(wsB)}`;
    } else {
        const idB = document.getElementById('tfstate-compare-id-b').value;
        if (!idB) return alert('Enter State ID B');
        url += `state_id_b=${idB}`;
    }
    
    const resultsArea = document.getElementById('compare-results-area');
    const detailsContainer = document.getElementById('compare-details-list');
    
    if (resultsArea) resultsArea.style.display = 'block';
    if (detailsContainer) detailsContainer.innerHTML = 'Computing differences...';
    
    try {
        const response = await fetch(url);
        if (!response.ok) {
            const err = await response.json();
            throw new Error(err.detail || 'Comparison failed');
        }
        const data = await response.json();
        lastComparisonData = data;
        
        // Update stats cards
        document.getElementById('compare-added-count').textContent = data.comparison.added_count;
        document.getElementById('compare-modified-count').textContent = data.comparison.modified_count;
        document.getElementById('compare-removed-count').textContent = data.comparison.removed_count;
        
        renderCompareResults();
    } catch (e) {
        if (detailsContainer) {
            detailsContainer.innerHTML = `<p style="color:#dc2626">Comparison failed: ${esc(e.message)}</p>`;
        }
    }
}

function filterCompareResults(type) {
    const btn = document.getElementById(`btn-show-${type}`);
    if (btn) {
        btn.classList.toggle('active');
        activeCompareFilters[type] = btn.classList.contains('active');
        renderCompareResults();
    }
}

function renderCompareResults() {
    const detailsContainer = document.getElementById('compare-details-list');
    if (!detailsContainer || !lastComparisonData) return;
    
    const { added, modified, removed } = lastComparisonData.comparison;
    let listHTML = '';
    
    if (activeCompareFilters.added && added.length > 0) {
        added.forEach(item => {
            listHTML += `
                <div style="border-left: 4px solid #16a34a; padding: 12px; margin-bottom: 10px; background: rgba(34, 197, 94, 0.05); border-radius: 4px;">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span style="font-weight:bold; font-size:0.95rem; color:#16a34a;">+ Added</span>
                        <span style="font-family:monospace; font-size:0.8rem; background:var(--border); padding:2px 6px; border-radius:4px;">${esc(item.type)}</span>
                    </div>
                    <div style="font-family:monospace; margin-top:6px; font-size:0.85rem;">Address: ${esc(item.address)}</div>
                    <details style="margin-top:8px;">
                        <summary style="cursor:pointer; font-size:0.8rem; color:var(--text-muted);">View Resource Configuration</summary>
                        <pre style="background:var(--background); padding:10px; border-radius:4px; font-size:0.8rem; overflow-x:auto; margin-top:5px;">${esc(JSON.stringify(item.attributes, null, 2))}</pre>
                    </details>
                </div>
            `;
        });
    }
    
    if (activeCompareFilters.modified && modified.length > 0) {
        modified.forEach(item => {
            let changesHTML = '';
            Object.entries(item.changes).forEach(([key, val]) => {
                changesHTML += `
                    <div style="display:grid; grid-template-columns:1fr 1fr 1fr; gap:10px; font-size:0.8rem; border-bottom:1px dashed var(--border); padding:4px 0;">
                        <span style="font-family:monospace; font-weight:bold; color:var(--text-muted);">${esc(key)}</span>
                        <span style="color:#dc2626; text-decoration:line-through; font-family:monospace; word-break:break-all;">${val.old !== null ? esc(JSON.stringify(val.old)) : 'null'}</span>
                        <span style="color:#0891b2; font-family:monospace; word-break:break-all;">${val.new !== null ? esc(JSON.stringify(val.new)) : 'null'}</span>
                    </div>
                `;
            });
            
            listHTML += `
                <div style="border-left: 4px solid #0891b2; padding: 12px; margin-bottom: 10px; background: rgba(6, 182, 212, 0.05); border-radius: 4px;">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span style="font-weight:bold; font-size:0.95rem; color:#0891b2;">~ Modified</span>
                        <span style="font-family:monospace; font-size:0.8rem; background:var(--border); padding:2px 6px; border-radius:4px;">${esc(item.type)}</span>
                    </div>
                    <div style="font-family:monospace; margin-top:6px; font-size:0.85rem; margin-bottom:8px;">Address: ${esc(item.address)}</div>
                    <div style="background:var(--background); padding:10px; border-radius:4px; margin-top:5px;">
                        <div style="display:grid; grid-template-columns:1fr 1fr 1fr; gap:10px; font-weight:bold; font-size:0.8rem; color:var(--text-muted); margin-bottom:5px; border-bottom:1px solid var(--border); padding-bottom:4px;">
                            <span>Attribute</span>
                            <span>Old Value</span>
                            <span>New Value</span>
                        </div>
                        ${changesHTML}
                    </div>
                </div>
            `;
        });
    }
    
    if (activeCompareFilters.removed && removed.length > 0) {
        removed.forEach(item => {
            listHTML += `
                <div style="border-left: 4px solid #dc2626; padding: 12px; margin-bottom: 10px; background: rgba(239, 68, 68, 0.05); border-radius: 4px;">
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <span style="font-weight:bold; font-size:0.95rem; color:#dc2626;">- Removed</span>
                        <span style="font-family:monospace; font-size:0.8rem; background:var(--border); padding:2px 6px; border-radius:4px;">${esc(item.type)}</span>
                    </div>
                    <div style="font-family:monospace; margin-top:6px; font-size:0.85rem;">Address: ${esc(item.address)}</div>
                </div>
            `;
        });
    }
    
    if (listHTML === '') {
        listHTML = '<p style="color:var(--text-muted); padding: 15px; text-align:center;">No changes to display based on your active filters.</p>';
    }
    
    detailsContainer.innerHTML = listHTML;
}

async function refreshViewerDropdown() {
    try {
        const response = await fetch('/api/plugins/tfstate_parser/states');
        if (!response.ok) throw new Error('Failed to fetch states');
        const states = await response.json();
        
        const select = document.getElementById('tfstate-viewer-select-state');
        if (select) {
            select.innerHTML = '';
            
            states.forEach(s => {
                const opt = document.createElement('option');
                opt.value = s.id;
                opt.textContent = `[${esc(s.workspace)}] ID: ${esc(s.id)} - Serial: #${esc(s.serial)} (${utcDate(s.created_at).toLocaleDateString()})`;
                select.appendChild(opt);
            });
            
            // Load resource for the first state immediately if available
            if (states.length > 0) {
                viewStateResources();
            }
        }
    } catch (e) {
        console.error('Error refreshing viewer states list:', e);
    }
}

async function viewStateResources() {
    const select = document.getElementById('tfstate-viewer-select-state');
    if (!select || !select.value) return;
    
    const stateId = select.value;
    const area = document.getElementById('viewer-resources-area');
    const tableContainer = document.getElementById('viewer-resources-table');
    
    if (area) area.style.display = 'block';
    if (tableContainer) tableContainer.innerHTML = 'Loading state resources...';
    
    try {
        const response = await fetch(`/api/plugins/tfstate_parser/states/${stateId}/resources`);
        if (!response.ok) throw new Error('Failed to fetch resources');
        currentViewerResources = await response.json();
        tfFocus = null;
        tfSelected = null;
        
        if (currentViewerMode === 'graph') {
            renderTFStateGraph();
        } else {
            renderViewerResources();
        }
    } catch (e) {
        if (tableContainer) {
            tableContainer.innerHTML = `<p style="color:#dc2626">Error loading resources: ${esc(e.message)}</p>`;
        }
    }
}

function filterViewerResources() {
    renderViewerResources();
}

function renderViewerResources() {
    const tableContainer = document.getElementById('viewer-resources-table');
    const searchVal = document.getElementById('viewer-resource-search').value.toLowerCase();
    
    if (!tableContainer) return;
    
    const filtered = currentViewerResources.filter(r => 
        r.address.toLowerCase().includes(searchVal) || 
        r.type.toLowerCase().includes(searchVal) ||
        r.name.toLowerCase().includes(searchVal)
    );
    
    if (filtered.length === 0) {
        tableContainer.innerHTML = '<p style="color:var(--text-muted); text-align:center; padding:15px;">No matching resources found.</p>';
        return;
    }
    
    let html = `
        <table style="width:100%; border-collapse:collapse; text-align:left;">
            <thead>
                <tr style="border-bottom:2px solid var(--border); color:var(--text-muted); font-size:0.85rem;">
                    <th style="padding:10px 12px;">Type</th>
                    <th style="padding:10px 12px;">Name</th>
                    <th style="padding:10px 12px;">Module</th>
                    <th style="padding:10px 12px;">Provider</th>
                    <th style="padding:10px 12px;">Address</th>
                </tr>
            </thead>
            <tbody>
    `;
    
    filtered.forEach(r => {
        html += `
            <tr style="border-bottom:1px solid var(--border); font-size:0.9rem;">
                <td style="padding:10px 12px; font-weight:bold; font-family:monospace; color:var(--color-primary);">${esc(r.type)}</td>
                <td style="padding:10px 12px;">${esc(r.name)}</td>
                <td style="padding:10px 12px; color:var(--text-muted); font-family:monospace;">${esc(r.module || '-')}</td>
                <td style="padding:10px 12px; color:var(--text-muted); font-size:0.8rem;">${esc(r.provider || '-')}</td>
                <td style="padding:10px 12px; font-family:monospace; font-size:0.8rem;">
                    <details>
                        <summary style="cursor:pointer; color:var(--text); font-weight:bold;">${esc(r.address)}</summary>
                        <pre style="background:var(--background); padding:10px; border-radius:4px; font-size:0.75rem; overflow-x:auto; margin-top:5px; text-align:left; color:var(--text); max-width: 600px;">${esc(JSON.stringify(r.attributes, null, 2))}</pre>
                    </details>
                </td>
            </tr>
        `;
    });
    
    html += '</tbody></table>';
    tableContainer.innerHTML = html;
}

function selectStateInViewer(stateId) {
    switchTFStateTab('viewer');
    setTimeout(() => {
        const select = document.getElementById('tfstate-viewer-select-state');
        if (select) {
            select.value = stateId;
            viewStateResources();
        }
    }, 100);
}

function selectStateForCompare(stateId) {
    switchTFStateTab('compare');
    setTimeout(() => {
        const selectTypeA = document.getElementById('tfstate-compare-type-a');
        if (selectTypeA) {
            selectTypeA.value = 'state_id';
            toggleCompareSelectors();
            document.getElementById('tfstate-compare-id-a').value = stateId;
        }
    }, 100);
}

let currentViewerMode = 'list';

function switchViewerMode(mode) {
    currentViewerMode = mode;
    
    // Toggle active classes on buttons
    document.getElementById('btn-viewer-mode-list').className = mode === 'list' ? 'btn-primary-small' : 'btn-secondary-small';
    document.getElementById('btn-viewer-mode-graph').className = mode === 'graph' ? 'btn-primary-small' : 'btn-secondary-small';
    
    // Toggle containers
    document.getElementById('viewer-list-container').style.display = mode === 'list' ? 'block' : 'none';
    document.getElementById('viewer-graph-container').style.display = mode === 'graph' ? 'block' : 'none';
    
    if (mode === 'graph') {
        renderTFStateGraph();
    } else {
        renderViewerResources();
    }
}

function tfModuleOf(resource) {
    return resource.module || '(root module)';
}

// aws_instance.web[0] -> aws_instance.web, the form Terraform's dependency lists use.
function tfBaseAddress(address) {
    return String(address).replace(/\[[^\]]*\]$/, '');
}

// --- Terraform state diagrams (Mermaid) --------------------------------------------------
// Three views of one state snapshot, each drawn as a Mermaid flowchart:
//  - Architecture (after Inframap): the main resources per provider and service.
//    Glue resources (attachments, rules, associations, sub-settings such as
//    aws_s3_bucket_policy) and data sources are left out, and the resources
//    they join are linked directly. count/for_each instances are drawn once.
//  - Dependencies (after terraform graph and Blast Radius): every resource,
//    grouped by module. Selecting one shows its blast radius: everything
//    that depends on it, directly or through other resources.
//  - Changes (after Terraform Visual): what was added, changed or removed since
//    the workspace's previous snapshot, with the resources around it for context.
// Relationships come from Terraform's dependency list (DEPENDS_ON) and from
// attribute values that point at another resource's id, ARN, name or JSON
// (named after the attribute: ROLE, POLICY_ARN, VPC_ID...).

const TF_DIAGRAM_MAX_NODES = 300;
const TF_SERVICE_COLORS = ['#4C8EDA', '#DA7194', '#57C7E3', '#F79767', '#8DCC93', '#ECB5C9', '#C990C0',
    '#F16667', '#D9C8AE', '#6DCE9E', '#FFC454', '#A5ABB6', '#569480', '#7B6FD0', '#E8A33D', '#5DA5A4'];
const TF_CHANGE_COLORS = { added: '#16a34a', modified: '#d97706', removed: '#dc2626', context: '#94a3b8' };
const TF_GLUE_TYPE = /_(attachment|association|membership|member|binding|rule|permission|assignment|grant|policy_document)$/;
const TF_GLUE_PROVIDERS = new Set(['random', 'null', 'time', 'local', 'tls', 'template', 'terraform', 'external', 'archive']);

let tfGraphData = null;          // the graph currently drawn, with its Mermaid source and node ids
let tfHiddenServices = new Set();
let tfFocus = null;              // node shown with only its neighbourhood
let tfSelected = null;
let tfPan = { x: 0, y: 0, k: 1, w: 0, h: 0 };
let tfRenderSeq = 0;
const tfDiffCache = new Map();   // state id -> comparison with the previous snapshot (or null)

// aws_iam_role -> { provider: 'aws', service: 'iam' }
function tfService(type) {
    const parts = String(type || '').split('_');
    return { provider: parts[0] || '?', service: parts.length > 2 ? parts[1] : (parts[1] || parts[0] || '?') };
}

function tfServiceLabel(key) {
    const [provider, service] = key.split(':');
    const known = { iam: 'IAM', s3: 'S3', ec2: 'EC2', rds: 'RDS', kms: 'KMS', sns: 'SNS', sqs: 'SQS', ecs: 'ECS', eks: 'EKS',
        vpc: 'VPC', lb: 'Load balancing', alb: 'Load balancing', glue: 'Glue', lambda: 'Lambda', cloudwatch: 'CloudWatch',
        route53: 'Route 53', ssm: 'SSM', secretsmanager: 'Secrets Manager', athena: 'Athena', lakeformation: 'Lake Formation',
        security: 'Security groups', subnet: 'Subnets', instance: 'EC2', db: 'RDS', dynamodb: 'DynamoDB', ecr: 'ECR',
        apigatewayv2: 'API Gateway', api: 'API Gateway', cloudfront: 'CloudFront', acm: 'ACM', wafv2: 'WAF', logs: 'Logs',
        kinesis: 'Kinesis', firehose: 'Firehose', sfn: 'Step Functions', events: 'EventBridge', redshift: 'Redshift' };
    return `${provider.toUpperCase()} ${known[service] || service.charAt(0).toUpperCase() + service.slice(1)}`;
}

function tfShortName(r) {
    return r.index_key != null && r.index_key !== '' ? `${r.name}[${r.index_key}]` : r.name;
}

// module.network.module.subnets -> one subgraph per module level
function tfModuleGroups(module) {
    const parts = String(module || '').match(/module\.[^.[]+(\[[^\]]*\])?/g) || [];
    return parts.map((p, i) => ({ key: parts.slice(0, i + 1).join('.'), label: p }));
}

// Attribute values that point at other resources: id, ARN, JSON (policy
// documents), or a name where the attribute is named after the target's type
// (role = "x" -> an aws_iam_role named x).
function tfReferences(resources) {
    const byValue = new Map();
    const byName = new Map();
    const remember = (value, address) => {
        if (typeof value !== 'string' || value.length < 3 || value.length > 20000) return;
        if (!byValue.has(value)) byValue.set(value, address);
        else if (byValue.get(value) !== address) byValue.set(value, null);   // ambiguous: not a reference
    };
    resources.forEach(r => {
        const a = r.attributes || {};
        remember(a.id, r.address);
        remember(a.arn, r.address);
        if (r.mode === 'data') remember(a.json, r.address);
        if (typeof a.name === 'string') {
            const suffix = r.type.split('_').slice(-1)[0];
            const key = `${suffix}\u0000${a.name}`;
            byName.set(key, byName.has(key) && byName.get(key) !== r.address ? null : r.address);
        }
    });
    const refs = new Map();   // "from\0to" -> Set(labels)
    const add = (from, to, attr) => {
        if (!to || to === from) return;
        const k = `${from}\u0000${to}`;
        if (!refs.has(k)) refs.set(k, new Set());
        refs.get(k).add(attr.replace(/\.\d+/g, '').toUpperCase());
    };
    resources.forEach(r => {
        const walk = (value, path, depth) => {
            if (depth > 3 || value == null) return;
            if (typeof value === 'string') {
                const leaf = path.split('.').filter(p => !/^\d+$/.test(p)).pop() || path;
                if (leaf === 'id' || leaf === 'arn' || leaf === 'json') return;
                let to = byValue.get(value);
                if (!to) {
                    const base = leaf.replace(/_(ids?|arns?|names?)$/, '');
                    to = byName.get(`${base}\u0000${value}`);
                }
                if (to) add(r.address, to, path);
                return;
            }
            if (Array.isArray(value)) { value.slice(0, 50).forEach((v, i) => walk(v, `${path}.${i}`, depth + 1)); return; }
            if (typeof value === 'object') Object.entries(value).slice(0, 80).forEach(([k, v]) => walk(v, path ? `${path}.${k}` : k, depth + 1));
        };
        walk(r.attributes || {}, '', 0);
    });
    return refs;
}

// Edge store that merges repeated edges between the same two nodes.
function tfEdgeSet() {
    const edges = new Map();
    return {
        add(from, to, label, kind) {
            if (from === to) return;
            const k = kind === 'via' ? [from, to].sort().join('\u0000') + '\u0000via' : `${from}\u0000${to}`;
            const e = edges.get(k);
            if (!e) edges.set(k, { from, to, labels: new Set(label ? [label] : []), kind });
            else {
                if (label) e.labels.add(label);
                if (kind === 'ref') e.kind = 'ref';
            }
        },
        has: (from, to) => edges.has(`${from}\u0000${to}`) || edges.has(`${to}\u0000${from}`),
        list: () => [...edges.values()].map(e => {
            const labels = [...e.labels];
            return { from: e.from, to: e.to, kind: e.kind, label: labels.length > 2 ? `${labels.slice(0, 2).join(', ')} +${labels.length - 2}` : labels.join(', ') };
        }),
    };
}

// Every resource instance as a node; edges point from a resource to what it uses.
function tfResourceGraph(resources, opts) {
    const nodes = new Map();
    const byBase = new Map();
    resources.forEach(r => {
        const { provider, service } = tfService(r.type);
        nodes.set(r.address, { id: r.address, label: tfShortName(r), type: r.type, module: tfModuleOf(r), mode: r.mode,
            service: `${provider}:${service}`, group: tfModuleGroups(r.module), resource: r });
        const base = tfBaseAddress(r.address);
        if (!byBase.has(base)) byBase.set(base, []);
        byBase.get(base).push(r.address);
    });
    const edges = tfEdgeSet();
    if (opts.refs) tfReferences(resources).forEach((labels, k) => {
        const [from, to] = k.split('\u0000');
        labels.forEach(l => edges.add(from, to, l, 'ref'));
    });
    if (opts.deps) resources.forEach(r => (r.dependencies || []).forEach(dep => {
        (byBase.get(dep) || []).forEach(to => edges.add(r.address, to, null, 'dep'));
    }));
    return { nodes, edges: edges.list() };
}

function tfSubgraph(graph, keep) {
    const ids = keep instanceof Set ? keep : new Set(keep);
    const nodes = new Map([...graph.nodes].filter(([id]) => ids.has(id)));
    return { ...graph, nodes, edges: graph.edges.filter(e => nodes.has(e.from) && nodes.has(e.to)) };
}

function tfNeighbours(graph, seeds) {
    const keep = new Set(seeds);
    graph.edges.forEach(e => {
        if (seeds.has(e.from)) keep.add(e.to);
        if (seeds.has(e.to)) keep.add(e.from);
    });
    return keep;
}

// Everything that depends on id, directly or through other resources.
function tfBlastRadius(graph, id) {
    const dependents = new Map();
    graph.edges.forEach(e => {
        if (e.kind === 'via') return;
        if (!dependents.has(e.to)) dependents.set(e.to, []);
        dependents.get(e.to).push(e.from);
    });
    const seen = new Set();
    const queue = [id];
    while (queue.length) {
        (dependents.get(queue.shift()) || []).forEach(d => {
            if (d !== id && !seen.has(d)) { seen.add(d); queue.push(d); }
        });
    }
    return seen;
}

// Inframap-style overview: main resources only, grouped by provider and service.
function tfArchitectureGraph(graph) {
    const types = new Set([...graph.nodes.values()].map(n => n.type));
    const subType = new Map();
    types.forEach(t => subType.set(t, [...types].some(o => o !== t && t.startsWith(o + '_'))));
    const isGlue = n => n.mode === 'data' || TF_GLUE_PROVIDERS.has(n.type.split('_')[0]) || TF_GLUE_TYPE.test(n.type) || subType.get(n.type);

    const nodes = new Map();
    const owner = new Map();   // resource address -> drawn node id
    graph.nodes.forEach(n => {
        if (isGlue(n)) return;
        const id = tfBaseAddress(n.id);
        if (!nodes.has(id)) {
            const [provider] = n.service.split(':');
            nodes.set(id, { ...n, id, label: n.resource ? n.resource.name : n.label, instances: [],
                group: [{ key: `p:${provider}`, label: provider.toUpperCase() }, { key: `s:${n.service}`, label: tfServiceLabel(n.service) }] });
        }
        nodes.get(id).instances.push(n.id);
        owner.set(n.id, id);
    });

    const edges = tfEdgeSet();
    const touches = new Map();   // glue resource -> drawn nodes it is attached to
    graph.edges.forEach(e => {
        const a = owner.get(e.from), b = owner.get(e.to);
        if (a && b) { edges.add(a, b, e.label, e.kind); return; }
        [[e.from, b], [e.to, a]].forEach(([glue, other]) => {
            if (owner.has(glue) || !other) return;
            if (!touches.has(glue)) touches.set(glue, new Set());
            touches.get(glue).add(other);
        });
    });
    touches.forEach((set, glue) => {
        const linked = [...set].slice(0, 5);
        const label = graph.nodes.get(glue).type.split('_').slice(1).join('_');
        linked.forEach((a, i) => linked.slice(i + 1).forEach(b => { if (!edges.has(a, b)) edges.add(a, b, label, 'via'); }));
    });
    // One provider needs no box of its own around everything.
    if (new Set([...nodes.values()].map(n => n.group[0].key)).size === 1) nodes.forEach(n => { n.group = n.group.slice(1); });
    return { nodes, edges: edges.list(), folded: graph.nodes.size - owner.size };
}

// Terraform Visual-style change view: changed resources and their neighbours.
function tfChangesGraph(graph, diff) {
    const cmp = diff.comparison;
    const state = new Map();
    cmp.added.forEach(r => state.set(r.address, 'added'));
    cmp.modified.forEach(r => state.set(r.address, 'modified'));
    const changed = new Set([...state.keys()].filter(a => graph.nodes.has(a)));
    const out = tfSubgraph(graph, tfNeighbours(graph, changed));
    out.nodes.forEach((n, id) => {
        const change = state.get(id) || 'context';
        const modified = change === 'modified' ? cmp.modified.find(r => r.address === id) : null;
        out.nodes.set(id, { ...n, change, changes: modified ? modified.changes : null });
    });
    cmp.removed.forEach(r => {
        const { provider, service } = tfService(r.type);
        out.nodes.set(r.address, { id: r.address, label: tfShortName({ name: r.name, index_key: (r.address.match(/\[([^\]]*)\]$/) || [])[1] }),
            type: r.type, module: tfModuleOf(r), mode: r.mode, service: `${provider}:${service}`, group: tfModuleGroups(r.module),
            change: 'removed', resource: { ...r, provider: '', dependencies: [] } });
    });
    return out;
}

// Too many nodes for one diagram: draw each service (architecture) or each
// top-level module (other views) as a single node. Root module resources are
// grouped by service.
function tfCollapseGroups(graph, view) {
    const nodes = new Map();
    const owner = new Map();
    graph.nodes.forEach(n => {
        const path = n.group && n.group.length ? n.group : [{ key: `s:${n.service}`, label: tfServiceLabel(n.service) }];
        const depth = view === 'architecture' ? path.length : 1;
        const at = path[depth - 1];
        const id = `group:${at.key}`;
        if (!nodes.has(id)) nodes.set(id, { id, label: at.label, type: 'group', mode: 'summary', service: n.service,
            group: path.slice(0, depth - 1), members: [] });
        nodes.get(id).members.push(n.id);
        owner.set(n.id, id);
    });
    const counts = new Map();
    graph.edges.forEach(e => {
        const a = owner.get(e.from), b = owner.get(e.to);
        if (a === b) return;
        const k = `${a}\u0000${b}`;
        counts.set(k, (counts.get(k) || 0) + 1);
    });
    const edges = [...counts].map(([k, n]) => {
        const [from, to] = k.split('\u0000');
        return { from, to, kind: 'ref', label: `${n} link${n === 1 ? '' : 's'}` };
    });
    return { nodes, edges };
}

function tfColorsFor(graph, view) {
    const counts = new Map();
    const colors = new Map();
    if (view === 'changes') {
        graph.nodes.forEach(n => counts.set(n.change, (counts.get(n.change) || 0) + 1));
        Object.entries(TF_CHANGE_COLORS).forEach(([k, c]) => { if (counts.has(k)) colors.set(k, c); });
        return { counts: new Map([...colors.keys()].map(k => [k, counts.get(k)])), colors };
    }
    graph.nodes.forEach(n => counts.set(n.service, (counts.get(n.service) || 0) + 1));
    [...counts].sort((a, b) => b[1] - a[1]).forEach(([s], i) => colors.set(s, TF_SERVICE_COLORS[i % TF_SERVICE_COLORS.length]));
    return { counts, colors };
}

function tfLegendKey(n, view) {
    return view === 'changes' ? n.change : n.service;
}

function tfLegendName(key, view) {
    if (view === 'changes') return { added: 'Added', modified: 'Changed', removed: 'Removed', context: 'Unchanged, connected' }[key] || key;
    return tfServiceLabel(key);
}

function tfMermaidNode(mid, n) {
    const count = n.instances && n.instances.length > 1 ? ` ×${n.instances.length}` : '';
    const sub = n.mode === 'summary' ? `${n.members.length} resource${n.members.length === 1 ? '' : 's'}` : n.type;
    const text = `<b>${mermaidLabel([n.label])}${count}</b><br/><span class='tfg-type'>${mermaidLabel([sub])}</span>`;
    if (n.mode === 'data') return `${mid}(["${text}"])`;
    if (n.mode === 'summary') return `${mid}[["${text}"]]`;
    return `${mid}["${text}"]`;
}

function tfToMermaid(graph, direction) {
    const dark = document.documentElement.dataset.theme === 'dark';
    const init = { theme: dark ? 'dark' : 'default',
        themeVariables: dark ? { clusterBkg: '#94a3b814', clusterBorder: '#475569' } : { clusterBkg: '#f8fafc', clusterBorder: '#cbd5e1' },
        flowchart: { htmlLabels: true, curve: 'basis', nodeSpacing: 24, rankSpacing: 56, padding: 10, useMaxWidth: false } };
    const out = [`%%{init: ${JSON.stringify(init)}}%%`, `flowchart ${direction}`];
    const ids = new Map();
    [...graph.nodes.keys()].forEach((id, i) => ids.set(id, `n${i}`));

    const root = { children: new Map(), nodes: [] };
    graph.nodes.forEach(n => {
        let at = root;
        (n.group || []).forEach(g => {
            if (!at.children.has(g.key)) at.children.set(g.key, { label: g.label, children: new Map(), nodes: [] });
            at = at.children.get(g.key);
        });
        at.nodes.push(n);
    });
    let groupId = 0;
    const emit = (group, indent) => {
        group.nodes.forEach(n => out.push(indent + tfMermaidNode(ids.get(n.id), n)));
        group.children.forEach(child => {
            out.push(`${indent}subgraph g${groupId++}["${mermaidLabel([child.label])}"]`);
            emit(child, indent + '  ');
            out.push(`${indent}end`);
        });
    };
    emit(root, '  ');

    const labelled = graph.edges.length <= 150;
    graph.edges.forEach(e => {
        const arrow = e.kind === 'via' ? '---' : e.kind === 'dep' ? '-.->' : '-->';
        const label = labelled && e.label && e.label !== 'DEPENDS_ON' ? `|"${mermaidLabel([e.label.length > 40 ? e.label.slice(0, 39) + '…' : e.label])}"|` : '';
        out.push(`  ${ids.get(e.from)} ${arrow}${label} ${ids.get(e.to)}`);
    });

    const classes = new Map();
    const addClass = (cls, mid) => { if (!classes.has(cls)) classes.set(cls, []); classes.get(cls).push(mid); };
    const keys = [...graph.colors.keys()];
    graph.nodes.forEach(n => {
        const mid = ids.get(n.id);
        addClass(n.mode === 'summary' ? 'summary' : `c${keys.indexOf(tfLegendKey(n, graph.view))}`, mid);
        if (n.mode === 'data') addClass('data', mid);
        if (n.change === 'removed') addClass('gone', mid);
        if (graph.matches.has(n.id)) addClass('match', mid);
    });
    keys.forEach((k, i) => {
        const c = graph.colors.get(k);
        out.push(`  classDef c${i} fill:${c}2e,stroke:${c},stroke-width:1.5px`);
    });
    out.push('  classDef summary fill:#94a3b829,stroke:#64748b,stroke-width:1.5px');
    out.push('  classDef data stroke-dasharray:4 3');
    out.push('  classDef gone stroke-dasharray:5 3,opacity:0.8');
    out.push('  classDef match stroke:#ea580c,stroke-width:3px');
    classes.forEach((mids, cls) => {
        for (let i = 0; i < mids.length; i += 200) out.push(`  class ${mids.slice(i, i + 200).join(',')} ${cls}`);
    });
    return { source: out.join('\n'), ids };
}

async function tfLoadDiff(stateId) {
    if (tfDiffCache.has(stateId)) return tfDiffCache.get(stateId);
    const current = await fetch(`/api/plugins/tfstate_parser/states/${stateId}`).then(r => {
        if (!r.ok) throw new Error('Could not load the snapshot');
        return r.json();
    });
    const states = await fetch(`/api/plugins/tfstate_parser/states?workspace=${encodeURIComponent(current.workspace)}`).then(r => {
        if (!r.ok) throw new Error('Could not list the workspace history');
        return r.json();
    });
    const previous = states
        .filter(s => s.id !== current.id && (new Date(s.created_at) < new Date(current.created_at) || (s.created_at === current.created_at && s.id < current.id)))
        .sort((a, b) => new Date(b.created_at) - new Date(a.created_at))[0];
    let diff = null;
    if (previous) {
        const r = await fetch(`/api/plugins/tfstate_parser/compare?state_id_a=${previous.id}&state_id_b=${current.id}`);
        if (!r.ok) throw new Error('Could not compare with the previous snapshot');
        diff = await r.json();
    }
    tfDiffCache.set(stateId, diff);
    return diff;
}

function tfGraphMessage(html) {
    const canvas = document.getElementById('tfgraph-canvas');
    if (canvas) canvas.innerHTML = `<p class="graph-empty">${html}</p>`;
    tfGraphData = null;
    tfRenderLegend();
}

async function renderTFStateGraph() {
    const canvas = document.getElementById('tfgraph-canvas');
    const info = document.getElementById('tfstate-graph-info');
    if (!canvas) return;
    const seq = ++tfRenderSeq;
    info.textContent = '';
    if (!window.mermaid) return tfGraphMessage('The diagram library (Mermaid) did not load.');
    if (!currentViewerResources.length) return tfGraphMessage('No resources to visualize.');

    const view = document.getElementById('tfstate-graph-view').value;
    const direction = document.getElementById('tfstate-graph-direction').value;
    const showData = document.getElementById('tfgraph-data').checked;
    const opts = { refs: document.getElementById('tfgraph-rel-refs').checked, deps: document.getElementById('tfgraph-rel-deps').checked };
    const term = document.getElementById('tfstate-graph-filter').value.trim().toLowerCase();
    const total = currentViewerResources.length;
    const notes = [];

    let graph = tfResourceGraph(currentViewerResources, opts);
    if (view === 'changes') {
        const stateId = document.getElementById('tfstate-viewer-select-state').value;
        let diff;
        try {
            canvas.innerHTML = '<p class="graph-empty">Comparing with the previous snapshot…</p>';
            diff = await tfLoadDiff(stateId);
        } catch (e) {
            if (seq === tfRenderSeq) tfGraphMessage(esc(e.message));
            return;
        }
        if (seq !== tfRenderSeq) return;
        if (!diff) return tfGraphMessage('This is the first snapshot of its workspace, so there is nothing to compare it with.');
        const c = diff.comparison;
        notes.push(`+${c.added_count} added, ~${c.modified_count} changed, −${c.removed_count} removed since serial #${diff.source_state.serial} (state ${diff.source_state.id})`);
        if (!c.added_count && !c.modified_count && !c.removed_count) {
            info.textContent = notes.join(' · ');
            return tfGraphMessage('No resource changed since the previous snapshot.');
        }
        graph = tfChangesGraph(graph, diff);
    }
    if (!showData) graph = tfSubgraph(graph, [...graph.nodes.values()].filter(n => n.mode !== 'data').map(n => n.id));
    if (view === 'architecture') {
        graph = tfArchitectureGraph(graph);
        notes.push(`${graph.nodes.size} main resources of ${total}`);
        if (graph.folded) notes.push(`${graph.folded} glue resource${graph.folded === 1 ? '' : 's'} (attachments, rules, data sources) drawn as links`);
    }

    let matches = new Set();
    if (term) {
        matches = new Set([...graph.nodes.values()].filter(n => n.id.toLowerCase().includes(term)
            || String(n.type).toLowerCase().includes(term) || String(n.module || '').toLowerCase().includes(term)).map(n => n.id));
        graph = tfSubgraph(graph, tfNeighbours(graph, matches));
        notes.push(`${matches.size} matching “${term}”, with their neighbours`);
    }
    if (tfFocus && !graph.nodes.has(tfFocus)) tfFocus = null;
    if (tfFocus) {
        graph = tfSubgraph(graph, tfNeighbours(graph, new Set([tfFocus])));
        notes.push(`neighbourhood of ${tfFocus}`);
    }

    const { counts, colors } = tfColorsFor(graph, view);
    graph = tfSubgraph(graph, [...graph.nodes.values()].filter(n => !tfHiddenServices.has(tfLegendKey(n, view))).map(n => n.id));
    if (view === 'dependencies') {
        const refs = graph.edges.filter(e => e.kind === 'ref').length;
        notes.unshift(`${graph.nodes.size} of ${total} resources · ${refs} references, ${graph.edges.length - refs} dependencies`);
    }
    if (graph.nodes.size > TF_DIAGRAM_MAX_NODES) {
        notes.push(`${graph.nodes.size} are too many to draw one by one, so each group is one box; search or pick a service to see them`);
        graph = tfCollapseGroups(graph, view);
    }
    if (!graph.nodes.size) {
        info.textContent = notes.join(' · ');
        return tfGraphMessage('Nothing to draw with the current filters.');
    }

    graph = { ...graph, view, counts, colors, matches };
    const { source, ids } = tfToMermaid(graph, direction);
    let svg;
    try {
        ({ svg } = await window.mermaid.render(`tfgraph-svg-${seq}`, source));
    } catch (err) {
        console.error('Terraform diagram failed', err);
        if (seq === tfRenderSeq) tfGraphMessage(`Could not draw this diagram (${esc(err.message || err)}).`);
        return;
    }
    if (seq !== tfRenderSeq) return;
    tfGraphData = { ...graph, source, ids, byMermaidId: new Map([...ids].map(([id, mid]) => [mid, id])) };
    info.textContent = notes.join(' · ');
    canvas.innerHTML = `<div class="tfg-stage">${svg}</div>`;
    tfWireDiagram(canvas);
    tfGraphFit();
    if (tfSelected && tfGraphData.nodes.has(tfSelected)) tfSelectNode(tfSelected);
    else { tfSelected = null; tfRenderLegend(); }
}

// Link the drawn SVG back to the graph, and set up pan, zoom and selection once.
function tfWireDiagram(canvas) {
    const svg = canvas.querySelector('svg');
    const vb = svg.viewBox.baseVal;
    tfPan.w = vb && vb.width ? vb.width : svg.getBBox().width;
    tfPan.h = vb && vb.height ? vb.height : svg.getBBox().height;
    svg.setAttribute('width', tfPan.w);
    svg.setAttribute('height', tfPan.h);
    svg.style.maxWidth = 'none';
    svg.querySelectorAll('g.node').forEach(el => {
        const m = el.id.match(/-(n\d+)-\d+$/);
        const id = m && tfGraphData.byMermaidId.get(m[1]);
        if (id) el.dataset.tfid = id;
    });
    svg.querySelectorAll('.flowchart-link').forEach(el => {
        const from = [...el.classList].find(c => c.startsWith('LS-'));
        const to = [...el.classList].find(c => c.startsWith('LE-'));
        if (from && to) {
            el.dataset.from = tfGraphData.byMermaidId.get(from.slice(3)) || '';
            el.dataset.to = tfGraphData.byMermaidId.get(to.slice(3)) || '';
        }
    });
    if (canvas.dataset.wired) return;
    canvas.dataset.wired = '1';
    canvas.addEventListener('wheel', e => {
        if (!tfGraphData) return;
        e.preventDefault();
        const r = canvas.getBoundingClientRect();
        tfZoomAt(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    let drag = null;
    canvas.addEventListener('pointerdown', e => {
        if (!tfGraphData || e.button !== 0) return;
        drag = { x: e.clientX, y: e.clientY, px: tfPan.x, py: tfPan.y, moved: false, target: e.target };
        canvas.setPointerCapture(e.pointerId);
    });
    canvas.addEventListener('pointermove', e => {
        if (!drag) return;
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        if (!drag.moved && Math.hypot(dx, dy) < 4) return;
        drag.moved = true;
        canvas.classList.add('dragging');
        tfPan.x = drag.px + dx;
        tfPan.y = drag.py + dy;
        tfApplyPan();
    });
    canvas.addEventListener('pointerup', () => {
        if (!drag) return;
        const { moved, target } = drag;
        drag = null;
        canvas.classList.remove('dragging');
        if (moved) return;
        const node = target.closest && target.closest('g.node[data-tfid]');
        if (node) tfSelectNode(node.dataset.tfid); else tfClearSelection();
    });
    canvas.addEventListener('dblclick', e => {
        const node = e.target.closest && e.target.closest('g.node[data-tfid]');
        if (node && tfGraphData && tfGraphData.nodes.get(node.dataset.tfid).mode !== 'summary') tfFocusOn(node.dataset.tfid);
    });
}

function tfApplyPan() {
    const stage = document.querySelector('#tfgraph-canvas .tfg-stage');
    if (stage) stage.style.transform = `translate(${tfPan.x}px, ${tfPan.y}px) scale(${tfPan.k})`;
}

function tfZoomAt(factor, cx, cy) {
    const k = Math.min(4, Math.max(0.05, tfPan.k * factor));
    tfPan.x = cx - (cx - tfPan.x) * (k / tfPan.k);
    tfPan.y = cy - (cy - tfPan.y) * (k / tfPan.k);
    tfPan.k = k;
    tfApplyPan();
}

function tfGraphZoom(factor) {
    const canvas = document.getElementById('tfgraph-canvas');
    if (canvas && tfGraphData) tfZoomAt(factor, canvas.clientWidth / 2, canvas.clientHeight / 2);
}

function tfGraphFit() {
    const canvas = document.getElementById('tfgraph-canvas');
    if (!canvas || !tfGraphData || !tfPan.w) return;
    const pad = 24;
    tfPan.k = Math.min(1.5, (canvas.clientWidth - pad * 2) / tfPan.w, (canvas.clientHeight - pad * 2) / tfPan.h);
    tfPan.x = (canvas.clientWidth - tfPan.w * tfPan.k) / 2;
    tfPan.y = Math.max(pad, (canvas.clientHeight - tfPan.h * tfPan.k) / 2);
    tfApplyPan();
}

function tfRenderLegend() {
    const panel = document.getElementById('tfgraph-panel');
    if (!panel) return;
    if (!tfGraphData) { panel.innerHTML = ''; return; }
    const view = tfGraphData.view;
    const rows = [...tfGraphData.counts].sort((a, b) => view === 'changes' ? 0 : b[1] - a[1]).map(([key, n]) => {
        const off = tfHiddenServices.has(key);
        const name = tfLegendName(key, view);
        return `<button type="button" class="legend-item${off ? ' off' : ''}" onclick="tfToggleService('${escJs(key)}')" title="${off ? 'Show' : 'Hide'} ${esc(name)}">
            <span class="legend-dot" style="background:${esc(tfGraphData.colors.get(key) || '#A5ABB6')}"></span>
            <span class="legend-name">${esc(name)}</span><span class="legend-count">${n}</span></button>`;
    }).join('');
    const about = {
        architecture: 'The main resources per provider and service. Attachments, rules, sub-settings and data sources are not drawn; the resources they join are linked by a plain line named after them.',
        dependencies: 'Every resource, grouped by module. Click one to see its blast radius: what depends on it and would be affected by changing it.',
        changes: 'Resources added, changed or removed since the previous snapshot of this workspace, with the unchanged resources connected to them.',
    }[view];
    panel.innerHTML = `
        <div class="graph-panel-section"><p class="graph-about">${esc(about)}</p></div>
        <div class="graph-panel-section">
            <div class="graph-panel-title">${view === 'changes' ? 'Change' : 'Services'}</div>
            <div class="legend">${rows}</div>
        </div>
        <div class="graph-panel-section">
            <div class="graph-panel-title">Relationships</div>
            <div class="legend-rel"><span class="rel-line ref"></span> Reference (attribute points at a resource)</div>
            <div class="legend-rel"><span class="rel-line dep"></span> DEPENDS_ON (OpenTofu dependency)</div>
            ${view === 'architecture' ? '<div class="legend-rel"><span class="rel-line via"></span> Joined by an attachment or rule</div>' : ''}
            <div class="legend-rel"><span class="legend-dot hollow"></span> Data source</div>
        </div>
        <p class="graph-hint">Click a resource for its properties and blast radius; double-click to draw only its neighbourhood. Scroll to zoom, drag to move.</p>`;
}

function tfToggleService(key) {
    if (tfHiddenServices.has(key)) tfHiddenServices.delete(key); else tfHiddenServices.add(key);
    renderTFStateGraph();
}

function tfClearSelection() {
    tfSelected = null;
    const svg = document.querySelector('#tfgraph-canvas svg');
    if (svg) {
        svg.classList.remove('tfg-dimmed');
        svg.querySelectorAll('.tfg-sel, .tfg-blast, .tfg-near, .tfg-on').forEach(el => el.classList.remove('tfg-sel', 'tfg-blast', 'tfg-near', 'tfg-on'));
    }
    tfRenderLegend();
}

function tfSelectNode(id) {
    if (!tfGraphData || !tfGraphData.nodes.has(id)) return;
    tfSelected = id;
    const blast = tfBlastRadius(tfGraphData, id);
    const near = tfNeighbours(tfGraphData, new Set([id]));
    const svg = document.querySelector('#tfgraph-canvas svg');
    if (svg) {
        svg.classList.add('tfg-dimmed');
        svg.querySelectorAll('g.node[data-tfid]').forEach(el => {
            const nid = el.dataset.tfid;
            el.classList.toggle('tfg-sel', nid === id);
            el.classList.toggle('tfg-blast', blast.has(nid));
            el.classList.toggle('tfg-near', near.has(nid));
        });
        svg.querySelectorAll('.flowchart-link').forEach(el => {
            const { from, to } = el.dataset;
            el.classList.toggle('tfg-on', from === id || to === id || (blast.has(from) && (blast.has(to) || to === id)));
        });
    }
    tfShowDetails(id, blast);
}

function tfFocusOn(id) {
    tfFocus = id;
    tfSelected = id;
    renderTFStateGraph();
}

function tfClearFocus() {
    tfFocus = null;
    renderTFStateGraph();
}

function tfValue(v) {
    if (v == null) return '<span class="approval-detail">null</span>';
    const text = typeof v === 'string' ? v : JSON.stringify(v);
    return esc(text.length > 300 ? text.slice(0, 300) + '…' : text);
}

function tfNodeLink(id) {
    return `<a href="#" onclick="tfSelectNode('${escJs(id)}'); return false;">${esc(id)}</a>`;
}

function tfShowDetails(id, blast) {
    const panel = document.getElementById('tfgraph-panel');
    const node = tfGraphData && tfGraphData.nodes.get(id);
    if (!panel || !node) return;
    const rel = dir => tfGraphData.edges.filter(e => (dir === 'out' ? e.from : e.to) === id).map(e => {
        const other = dir === 'out' ? e.to : e.from;
        const name = e.kind === 'dep' ? 'DEPENDS_ON' : e.label || 'LINK';
        return `<li><span class="rel-name">${esc(name)}</span> ${e.kind === 'via' ? '—' : dir === 'out' ? '→' : '←'} ${tfNodeLink(other)}</li>`;
    });
    const out = rel('out'), inc = rel('in');
    const r = node.resource;
    const attrs = r ? Object.entries(r.attributes || {}).slice(0, 60) : [];
    const color = node.mode === 'summary' ? '#94a3b8' : tfGraphData.colors.get(tfLegendKey(node, tfGraphData.view)) || '#A5ABB6';
    const list = (items, limit = 40) => items.length
        ? `<ul class="rel-list">${items.slice(0, limit).join('')}</ul>${items.length > limit ? `<p class="approval-detail">${items.length - limit} more</p>` : ''}`
        : '<p class="approval-detail">None</p>';
    const section = (title, body) => `<div class="graph-panel-section"><div class="graph-panel-title">${title}</div>${body}</div>`;
    const changes = node.changes ? Object.entries(node.changes) : [];
    const summary = node.mode === 'summary';

    panel.innerHTML = `
        <div class="graph-panel-section">
            <button type="button" class="graph-back" onclick="tfClearSelection()">← Legend</button>
            <div class="node-kind"><span class="legend-dot" style="background:${esc(color)}"></span>${esc(summary ? 'Group' : node.type)}</div>
            <div class="node-title">${esc(node.label)}</div>
            ${summary ? '' : `<div class="approval-detail" style="word-break:break-all;">${esc(node.id)}</div>`}
            ${node.change && node.change !== 'context' ? `<span class="tfg-change ${esc(node.change)}">${esc(tfLegendName(node.change, 'changes'))}</span>` : ''}
            ${summary ? '' : `<div class="graph-actions">
                ${tfFocus === id ? '<button class="btn-secondary btn-sm" onclick="tfClearFocus()">Show all</button>'
                    : `<button class="btn-secondary btn-sm" onclick="tfFocusOn('${escJs(id)}')">Only this and its neighbours</button>`}
            </div>`}
        </div>
        ${summary ? section(`Resources (${node.members.length})`, list(node.members.map(m => `<li>${esc(m)}</li>`), 60)) : ''}
        ${summary ? '' : section(`Blast radius (${blast.size})`, blast.size
            ? `<p class="approval-detail">Depends on this, directly or through other resources:</p>${list([...blast].map(b => `<li>${tfNodeLink(b)}</li>`))}`
            : '<p class="approval-detail">Nothing drawn here depends on this resource.</p>')}
        ${changes.length ? section(`Changed attributes (${changes.length})`, `<table class="prop-table"><tbody>
            ${changes.slice(0, 40).map(([k, v]) => `<tr><th>${esc(k)}</th><td><del>${tfValue(v.old)}</del><br><ins>${tfValue(v.new)}</ins></td></tr>`).join('')}
            </tbody></table>`) : ''}
        ${node.instances && node.instances.length > 1 ? section(`Instances (${node.instances.length})`, list(node.instances.map(i => `<li>${esc(i)}</li>`))) : ''}
        ${section(`Uses (${out.length})`, list(out))}
        ${section(`Used by (${inc.length})`, list(inc))}
        ${r ? section('Properties', `<table class="prop-table"><tbody>
                <tr><th>module</th><td>${esc(tfModuleOf(r))}</td></tr>
                <tr><th>mode</th><td>${esc(r.mode)}</td></tr>
                ${r.provider ? `<tr><th>provider</th><td>${esc(String(r.provider).replace(/^provider\["?|"?\]$/g, ''))}</td></tr>` : ''}
                ${attrs.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${tfValue(v)}</td></tr>`).join('')}
            </tbody></table>
            ${Object.keys(r.attributes || {}).length > attrs.length ? `<p class="approval-detail">${Object.keys(r.attributes).length - attrs.length} more attributes</p>` : ''}`) : ''}`;
}

function tfDownload(name, type, text) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type }));
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function tfExportName(ext) {
    const select = document.getElementById('tfstate-viewer-select-state');
    const view = document.getElementById('tfstate-graph-view').value;
    return `terraform-${view}-${(select && select.value) || 'state'}.${ext}`;
}

function tfGraphExport() {
    const svg = document.querySelector('#tfgraph-canvas svg');
    if (!svg) return;
    const copy = svg.cloneNode(true);
    copy.classList.remove('tfg-dimmed');
    copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    copy.style.background = tfCss('--color-surface') || '#ffffff';
    tfDownload(tfExportName('svg'), 'image/svg+xml', new XMLSerializer().serializeToString(copy));
}

// The Mermaid source, to paste into a merge request, wiki or README.
async function tfGraphCopySource(button) {
    if (!tfGraphData) return;
    const text = tfGraphData.source.replace(/^%%\{init:.*\}%%\n/, '');
    try {
        await navigator.clipboard.writeText('```mermaid\n' + text + '\n```\n');
        const label = button.innerHTML;
        button.textContent = 'Copied';
        setTimeout(() => { button.innerHTML = label; }, 1500);
    } catch (e) {
        tfDownload(tfExportName('mmd'), 'text/plain', text);
    }
}

function tfCss(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// Mermaid bakes the theme into the SVG, so the diagram is drawn again when it changes.
function tfRedrawForTheme() {
    const container = document.getElementById('viewer-graph-container');
    if (container && container.style.display === 'block' && tfGraphData) renderTFStateGraph();
}

let tfGraphFilterTimer = null;
function onTFGraphFilter() {
    clearTimeout(tfGraphFilterTimer);
    tfGraphFilterTimer = setTimeout(renderTFStateGraph, 350);
}

function onTFGraphView() {
    tfFocus = null;
    tfSelected = null;
    tfHiddenServices = new Set();
    renderTFStateGraph();
}

// --- State editor ----------------------------------------------------------------------
// The JSON of a snapshot or a state file, edited as text or with the operations
// of terraform state rm / mv / taint, validated by the plugin (POST /validate)
// and saved as a new snapshot (POST /ingest, refused while it has errors).

const TFE_API = '/api/plugins/tfstate_parser';
let tfeBase = null;           // { id, workspace, change_id, text } the edit started from
let tfeLastResult = null;     // last validation result, with the text it was for
let tfeValidateTimer = null;
let tfeValidateSeq = 0;

async function tfeRefreshSources() {
    const select = document.getElementById('tfe-source');
    if (!select) return;
    try {
        const response = await fetch(`${TFE_API}/states`);
        if (!response.ok) throw new Error('Failed to fetch states');
        const states = await response.json();
        const current = tfeBase ? String(tfeBase.id) : '';
        select.innerHTML = '<option value="">— a file or pasted state —</option>' + states.map(s =>
            `<option value="${esc(s.id)}">[${esc(s.workspace)}] ID ${esc(s.id)} · serial #${esc(s.serial)} (${esc(tfsWhen(s.created_at))})</option>`).join('');
        select.value = current;
    } catch (e) {
        document.getElementById('tfe-status').textContent = `Could not list snapshots: ${e.message}`;
    }
    tfeUpdateSaveButton();
}

function editStateInEditor(stateId) {
    switchTFStateTab('editor');
    tfeLoadSnapshot(stateId);
}

function tfeDirty() {
    const text = document.getElementById('tfe-text').value;
    return tfeBase ? text !== tfeBase.text : text.trim() !== '';
}

function tfeConfirmDiscard() {
    return !tfeDirty() || confirm('Discard the edits made so far?');
}

async function tfeLoadSource() {
    const select = document.getElementById('tfe-source');
    const id = select.value;
    if (!tfeConfirmDiscard()) { select.value = tfeBase ? String(tfeBase.id) : ''; return; }
    if (id) await tfeLoadSnapshot(id);
    else tfeSetText('', null);
}

async function tfeLoadSnapshot(stateId) {
    const status = document.getElementById('tfe-status');
    status.textContent = 'Loading…';
    try {
        const [meta, raw] = await Promise.all([
            fetch(`${TFE_API}/states/${stateId}`).then(r => { if (!r.ok) throw new Error('Snapshot not found'); return r.json(); }),
            fetch(`${TFE_API}/states/${stateId}/raw`).then(r => { if (!r.ok) throw new Error('Could not load the state JSON'); return r.json(); }),
        ]);
        const text = JSON.stringify(raw, null, 2);
        tfeSetText(text, { id: meta.id, workspace: meta.workspace, change_id: meta.change_id, serial: meta.serial, text });
        document.getElementById('tfe-workspace').value = meta.workspace || '';
        document.getElementById('tfe-change-id').value = meta.change_id || '';
        const select = document.getElementById('tfe-source');
        if (![...select.options].some(o => o.value === String(meta.id))) await tfeRefreshSources();
        select.value = String(meta.id);
        status.textContent = `Snapshot ${meta.id} of ${meta.workspace}, serial #${meta.serial}`;
    } catch (e) {
        status.textContent = e.message;
    }
}

function tfeOpenFile(event) {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file || !tfeConfirmDiscard()) return;
    const reader = new FileReader();
    reader.onload = e => {
        tfeSetText(String(e.target.result), null);
        document.getElementById('tfe-source').value = '';
        document.getElementById('tfe-status').textContent = `Opened ${file.name}`;
    };
    reader.readAsText(file);
}

function tfeSetText(text, base) {
    tfeBase = base;
    tfeLastResult = null;
    document.getElementById('tfe-text').value = text;
    document.getElementById('tfe-save-result').textContent = '';
    tfeChanged();
}

function tfeChanged() {
    tfeSyncGutter(true);
    clearTimeout(tfeValidateTimer);
    // Parsing a large state on every keystroke would make typing lag.
    tfeValidateTimer = setTimeout(() => { tfeRenderResources(); tfeValidate(false); }, 600);
}

function tfeSyncGutter(renumber) {
    const text = document.getElementById('tfe-text');
    const gutter = document.getElementById('tfe-gutter');
    if (renumber) {
        const lines = text.value.split('\n').length;
        if (gutter.dataset.lines !== String(lines)) {
            gutter.textContent = Array.from({ length: lines }, (_, i) => i + 1).join('\n');
            gutter.dataset.lines = String(lines);
        }
    }
    gutter.scrollTop = text.scrollTop;
}

// The parsed state, or { error, offset } for text that is not JSON.
function tfeParse(text) {
    try {
        return { state: JSON.parse(text) };
    } catch (e) {
        const m = String(e.message).match(/position (\d+)/) || null;
        const lc = String(e.message).match(/line (\d+) column (\d+)/);
        let offset = m ? Number(m[1]) : null;
        if (offset == null && lc) {
            const lines = text.split('\n');
            offset = lines.slice(0, Number(lc[1]) - 1).reduce((n, l) => n + l.length + 1, 0) + Number(lc[2]) - 1;
        }
        return { error: e.message, offset };
    }
}

// Offsets in the text of every value, by JSON pointer, to show a finding's place.
function tfeJsonOffsets(text) {
    const offsets = new Map();
    let i = 0;
    const ws = () => { while (i < text.length && /\s/.test(text[i])) i++; };
    const str = () => {
        const start = i++;
        while (i < text.length && text[i] !== '"') i += text[i] === '\\' ? 2 : 1;
        i++;
        return JSON.parse(text.slice(start, i));
    };
    const value = (ptr, at) => {
        ws();
        offsets.set(ptr, at == null ? i : at);
        const c = text[i];
        if (c === '{' || c === '[') {
            const close = c === '{' ? '}' : ']';
            i++;
            ws();
            if (text[i] === close) { i++; return; }
            for (let k = 0; i < text.length; k++) {
                ws();
                if (c === '{') {
                    const keyAt = i;
                    const key = str();
                    ws();
                    i++;   // ':'
                    value(`${ptr}/${key.replace(/~/g, '~0').replace(/\//g, '~1')}`, keyAt);
                } else {
                    value(`${ptr}/${k}`);
                }
                ws();
                if (text[i++] !== ',') return;
            }
        } else if (c === '"') {
            str();
        } else {
            while (i < text.length && !/[,\]}\s]/.test(text[i])) i++;
        }
    };
    value('');
    return offsets;
}

function tfeLineOf(text, offset) {
    return text.slice(0, offset).split('\n').length;
}

function tfeJumpTo(offset) {
    const area = document.getElementById('tfe-text');
    const text = area.value;
    const end = text.indexOf('\n', offset);
    area.focus();
    area.setSelectionRange(offset, end < 0 ? text.length : end);
    const lineHeight = parseFloat(getComputedStyle(area).lineHeight) || 18;
    area.scrollTop = Math.max(0, (tfeLineOf(text, offset) - 4) * lineHeight);
    tfeSyncGutter();
}

async function tfeValidate(explicit) {
    clearTimeout(tfeValidateTimer);
    const text = document.getElementById('tfe-text').value;
    const summary = document.getElementById('tfe-summary');
    const list = document.getElementById('tfe-findings');
    const seq = ++tfeValidateSeq;
    if (!text.trim()) {
        tfeLastResult = null;
        summary.textContent = 'Not validated yet.';
        list.innerHTML = '';
        document.getElementById('tfe-diff').textContent = 'No snapshot to compare with.';
        tfeUpdateSaveButton();
        return null;
    }
    const parsed = tfeParse(text);
    if (parsed.error) {
        tfeLastResult = { text, result: { valid: false, counts: { error: 1, warning: 0, info: 0 }, findings: [] } };
        const line = parsed.offset != null ? tfeLineOf(text, parsed.offset) : null;
        summary.innerHTML = '<span class="tfe-badge error">Not JSON</span>';
        list.innerHTML = `<li class="tfe-finding error"${parsed.offset != null ? ` onclick="tfeJumpTo(${parsed.offset})"` : ''}>
            <span class="tfe-sev">error</span>${line ? `<span class="tfe-where">line ${line}</span>` : ''}<div>${esc(parsed.error)}</div></li>`;
        document.getElementById('tfe-diff').textContent = 'Fix the JSON to compare.';
        tfeUpdateSaveButton();
        return tfeLastResult.result;
    }
    if (explicit) summary.textContent = 'Validating…';
    let result;
    try {
        const response = await fetch(`${TFE_API}/validate`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                state_data: parsed.state,
                workspace: document.getElementById('tfe-workspace').value.trim() || null,
                base_state_id: tfeBase ? tfeBase.id : null,
            }),
        });
        if (!response.ok) throw new Error(`Validation failed (${response.status})`);
        result = await response.json();
    } catch (e) {
        if (seq === tfeValidateSeq) summary.textContent = e.message;
        return null;
    }
    if (seq !== tfeValidateSeq) return result;
    tfeLastResult = { text, result };
    tfeRenderFindings(text, result);
    tfeRenderDiff(result.diff);
    tfeUpdateSaveButton();
    return result;
}

function tfeRenderFindings(text, result) {
    const c = result.counts;
    const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
    document.getElementById('tfe-summary').innerHTML = (result.valid
        ? '<span class="tfe-badge ok">Valid</span>' : '<span class="tfe-badge error">Invalid</span>')
        + ` ${esc(plural(c.error, 'error'))}, ${esc(plural(c.warning, 'warning'))}, ${esc(plural(c.info, 'note'))} · ${esc(plural(result.instances, 'instance'))}`;
    const offsets = result.findings.length ? tfeJsonOffsets(text) : new Map();
    document.getElementById('tfe-findings').innerHTML = result.findings.map(f => {
        // The nearest enclosing value that is in the text, for findings about a missing key.
        let ptr = f.path;
        while (ptr && !offsets.has(ptr)) ptr = ptr.slice(0, ptr.lastIndexOf('/'));
        const offset = offsets.has(ptr) ? offsets.get(ptr) : null;
        return `<li class="tfe-finding ${esc(f.severity)}"${offset != null ? ` onclick="tfeJumpTo(${offset})" title="Show in the editor"` : ''}>
            <span class="tfe-sev">${esc(f.severity === 'info' ? 'note' : f.severity)}</span>${offset != null ? `<span class="tfe-where">line ${tfeLineOf(text, offset)}</span>` : ''}
            ${f.address ? `<code class="tfe-addr">${esc(f.address)}</code>` : ''}<div>${esc(f.message)}</div></li>`;
    }).join('');
}

function tfeRenderDiff(diff) {
    const el = document.getElementById('tfe-diff');
    if (!tfeBase || !diff) { el.textContent = tfeBase ? 'Not compared yet.' : 'No snapshot to compare with.'; return; }
    const total = diff.added.length + diff.removed.length + diff.modified.length;
    if (!total) { el.textContent = `No resource differs from snapshot ${tfeBase.id}.`; return; }
    const rows = (items, cls, sign) => items.map(a => `<li class="tfe-diff-${cls}"><span>${sign}</span> ${esc(a)}</li>`).join('');
    el.innerHTML = `<p style="margin:0 0 4px;">+${diff.added.length} added, −${diff.removed.length} removed, ~${diff.modified.length} changed since snapshot ${esc(tfeBase.id)}</p>
        <ul class="tfe-diff">${rows(diff.added, 'added', '+')}${rows(diff.removed, 'removed', '−')}
        ${diff.modified.map(m => `<li class="tfe-diff-modified"><details><summary><span>~</span> ${esc(m.address)}</summary>
            <table class="prop-table"><tbody>${Object.entries(m.changes).slice(0, 30).map(([k, v]) =>
                `<tr><th>${esc(k)}</th><td><del>${tfValue(v.old)}</del><br><ins>${tfValue(v.new)}</ins></td></tr>`).join('')}</tbody></table>
        </details></li>`).join('')}</ul>`;
}

function tfeUpdateSaveButton() {
    const button = document.getElementById('tfe-save-button');
    if (!button) return;
    const role = typeof currentUserRole === 'string' ? currentUserRole : 'viewer';
    const mayWrite = role === 'editor' || role === 'admin';
    const text = document.getElementById('tfe-text').value;
    const fresh = tfeLastResult && tfeLastResult.text === text;
    button.disabled = !mayWrite || !text.trim() || (fresh && !tfeLastResult.result.valid);
    button.title = !mayWrite ? 'Saving needs the editor role'
        : fresh && !tfeLastResult.result.valid ? 'Fix the errors first' : 'Store this state as a new snapshot of the workspace';
}

// --- Operations on the JSON, after the terraform state subcommands ---

function tfeAddress(res, key) {
    const prefix = res.module ? `${res.module}.` : '';
    const mode = res.mode === 'data' ? 'data.' : '';
    const base = `${prefix}${mode}${res.type}.${res.name}`;
    if (key === undefined || key === null) return base;
    return typeof key === 'string' ? `${base}["${key}"]` : `${base}[${key}]`;
}

// Apply fn to the parsed state and write it back, formatted.
function tfeEdit(fn) {
    const area = document.getElementById('tfe-text');
    const parsed = tfeParse(area.value);
    if (parsed.error) { alert('Fix the JSON first: ' + parsed.error); return; }
    if (fn(parsed.state) === false) return;
    const scroll = area.scrollTop;
    area.value = JSON.stringify(parsed.state, null, 2);
    area.scrollTop = scroll;
    tfeChanged();
}

function tfeFormat() {
    tfeEdit(() => {});
}

function tfeBumpSerial() {
    tfeEdit(state => { state.serial = (Number.isInteger(state.serial) ? state.serial : 0) + 1; });
}

function tfeDiscard() {
    if (!tfeDirty() || !confirm('Discard the edits made so far?')) return;
    tfeSetText(tfeBase ? tfeBase.text : '', tfeBase);
}

function tfeRenderResources() {
    const list = document.getElementById('tfe-resources');
    const count = document.getElementById('tfe-resource-count');
    if (!list) return;
    const parsed = tfeParse(document.getElementById('tfe-text').value);
    const resources = parsed.state && Array.isArray(parsed.state.resources) ? parsed.state.resources : null;
    if (!resources) { list.innerHTML = ''; count.textContent = ''; return; }
    const term = document.getElementById('tfe-resource-filter').value.trim().toLowerCase();
    const rows = [];
    resources.forEach((res, i) => {
        if (!res || typeof res !== 'object') return;
        const instances = Array.isArray(res.instances) ? res.instances : [];
        const base = tfeAddress(res);
        const keyed = instances.length > 1 || instances.some(inst => inst && inst.index_key != null);
        const entries = keyed ? instances.map((inst, j) => ({ j, address: tfeAddress(res, inst && inst.index_key), inst })) : [{ j: 0, address: base, inst: instances[0] }];
        entries.forEach(({ j, address, inst }) => {
            if (term && !address.toLowerCase().includes(term)) return;
            const tainted = inst && inst.status === 'tainted';
            rows.push(`<li>
                <code class="tfe-addr" title="${esc(address)}">${esc(address)}</code>${tainted ? '<span class="tfe-badge warning">tainted</span>' : ''}
                <span class="tfe-ops">
                    ${inst ? `<button class="btn-secondary-small" onclick="tfeTaint(${i}, ${j})" title="terraform ${tainted ? 'untaint' : 'taint'}">${tainted ? 'Untaint' : 'Taint'}</button>` : ''}
                    ${j === 0 ? `<button class="btn-secondary-small" onclick="tfeMove(${i})" title="terraform state mv">Rename</button>` : ''}
                    <button class="btn-secondary-small" onclick="tfeRemove(${i}, ${keyed ? j : -1})" title="terraform state rm">Remove</button>
                </span></li>`);
        });
    });
    count.textContent = `(${rows.length})`;
    list.innerHTML = rows.slice(0, 500).join('') + (rows.length > 500 ? `<li class="approval-detail">${rows.length - 500} more; filter to find them</li>` : '');
}

function tfeTaint(i, j) {
    tfeEdit(state => {
        const inst = state.resources[i].instances[j];
        if (inst.status === 'tainted') delete inst.status; else inst.status = 'tainted';
    });
}

// j < 0 removes the whole resource; otherwise one instance, and the resource with its last one.
function tfeRemove(i, j) {
    tfeEdit(state => {
        const res = state.resources[i];
        const address = j < 0 ? tfeAddress(res) : tfeAddress(res, res.instances[j].index_key);
        if (!confirm(`Remove ${address} from the state? OpenTofu stops managing it; the real resource is not destroyed.`)) return false;
        if (j >= 0 && res.instances.length > 1) res.instances.splice(j, 1);
        else state.resources.splice(i, 1);
    });
}

// Rename a resource (all its instances), as terraform state mv does, and point
// dependencies on the old address at the new one.
function tfeMove(i) {
    tfeEdit(state => {
        const res = state.resources[i];
        const from = tfeAddress(res);
        const to = prompt(`Move ${from} to (same type, e.g. module.app.${res.mode === 'data' ? 'data.' : ''}${res.type}.new_name):`, from);
        if (!to || to === from) return false;
        const m = to.match(/^((?:module\.[A-Za-z_][\w-]*(?:\[[^\]]+\])?\.)*)(data\.)?([A-Za-z_][\w-]*)\.([A-Za-z_][\w-]*)$/);
        if (!m) { alert(`${to} is not a resource address such as module.app.${res.type}.name.`); return false; }
        if (m[3] !== res.type || Boolean(m[2]) !== (res.mode === 'data')) { alert(`A move keeps the resource type: the new address must be a ${res.mode === 'data' ? 'data.' : ''}${res.type}.`); return false; }
        if (state.resources.some((r, k) => k !== i && tfeAddress(r) === to)) { alert(`${to} is already in the state.`); return false; }
        const module = m[1] ? m[1].slice(0, -1) : null;
        if (module) res.module = module; else delete res.module;
        res.name = m[4];
        state.resources.forEach(r => (r.instances || []).forEach(inst => {
            if (Array.isArray(inst.dependencies)) inst.dependencies = inst.dependencies.map(d => (d === from ? to : d));
        }));
    });
}

function tfeDownload() {
    const text = document.getElementById('tfe-text').value;
    if (!text.trim()) return;
    const name = (document.getElementById('tfe-workspace').value.trim() || 'terraform').replace(/[^\w.-]+/g, '_');
    tfDownload(`${name}.tfstate`, 'application/json', text.endsWith('\n') ? text : text + '\n');
}

async function tfeSave() {
    const out = document.getElementById('tfe-save-result');
    const workspace = document.getElementById('tfe-workspace').value.trim();
    if (!workspace) { out.textContent = 'Enter the workspace to store the state in.'; return; }
    const result = await tfeValidate(true);
    if (!result) return;
    if (!result.valid) { out.textContent = 'Fix the errors before saving.'; return; }
    if (result.counts.warning && !confirm(`The state has ${result.counts.warning} warning(s). Save it anyway?`)) return;
    out.textContent = 'Saving…';
    try {
        const response = await fetch(`${TFE_API}/ingest`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                workspace,
                change_id: document.getElementById('tfe-change-id').value.trim() || null,
                state_data: JSON.parse(document.getElementById('tfe-text').value),
                require_valid: true,
                edited_from_state_id: tfeBase ? tfeBase.id : null,
            }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            const detail = body.detail;
            throw new Error(typeof detail === 'string' ? detail : (detail && detail.message) || `Save failed (${response.status})`);
        }
        tfDiffCache.clear();
        await tfeRefreshSources();
        await tfeLoadSnapshot(body.id);
        out.textContent = `Saved as snapshot ${body.id} (serial #${body.serial}).`;
    } catch (e) {
        out.textContent = e.message;
    }
}
