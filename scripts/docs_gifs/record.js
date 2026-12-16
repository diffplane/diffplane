// Record the animated GIFs of docs/UI_WALKTHROUGHS.md from the seeded docs stack.
//
//   node scripts/docs_gifs/record.js <clip> [<clip> ...]     one or more clips
//   node scripts/docs_gifs/record.js all                     every clip, in order
//   node scripts/docs_gifs/record.js list                    the clip names
//
// Env: BASE (default http://localhost:8080), OUT (default docs/images/gifs).
//
// Frames come from the Chrome screencast (one per repaint, with timestamps), so motion
// keeps its real timing; ffmpeg turns them into a GIF. A cursor is drawn (headless
// Chrome has none) with a ripple on each click, and a caption bar says what each step
// shows. Adapted from the website's tools/record/record.js.
const { chromium } = require('@playwright/test');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const BASE = process.env.BASE || 'http://localhost:8080';
const ROOT = path.resolve(__dirname, '../..');
const OUT = path.resolve(ROOT, process.env.OUT || 'docs/images/gifs');
const W = 1440, H = 900;
const GIF_WIDTH = 1100, GIF_FPS = 10;
// Clips also encoded as MP4 into docs/images/videos (embedded with <video> in the docs).
const VIDEO_CLIPS = ['tofu-cost-estimation', 'drift-check', 'tfstate-ledger'];
const VIDEO_OUT = path.resolve(ROOT, process.env.VIDEO_OUT || 'docs/images/videos');

// Cursor, click ripple and caption bar. The DEVELOPMENT MODE! banner stays visible:
// the clips are recorded on a development stack and should say so.
const OVERLAY = `
(() => {
  const install = () => {
    if (document.getElementById('__rec_cursor')) return;
    const st = document.createElement('style');
    st.textContent = \`
      #__rec_cursor{position:fixed;left:0;top:0;width:22px;height:22px;z-index:2147483647;pointer-events:none;
        transform:translate(-3px,-2px);filter:drop-shadow(0 2px 3px rgba(0,0,0,.35))}
      .__rec_ripple{position:fixed;z-index:2147483646;pointer-events:none;width:36px;height:36px;margin:-18px 0 0 -18px;
        border-radius:50%;background:rgba(79,70,229,.35);border:2px solid rgba(79,70,229,.8);animation:__rr .55s ease-out forwards}
      @keyframes __rr{from{transform:scale(.3);opacity:1}to{transform:scale(1.5);opacity:0}}
      #__rec_caption{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:2147483645;pointer-events:none;
        max-width:1100px;padding:10px 20px;border-radius:10px;background:rgba(17,24,39,.92);color:#fff;
        font:600 19px/1.35 system-ui,-apple-system,"Segoe UI",sans-serif;text-align:center;box-shadow:0 6px 24px rgba(0,0,0,.3);
        transition:opacity .25s}
      #__rec_caption:empty{opacity:0}\`;
    document.head.appendChild(st);
    const c = document.createElement('div');
    c.id = '__rec_cursor';
    c.innerHTML = '<svg width="22" height="22" viewBox="0 0 22 22"><path d="M3 2l14 9.5-6.2 1.3L8 19z" fill="#111827" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.body.appendChild(c);
    const cap = document.createElement('div');
    cap.id = '__rec_caption';
    cap.textContent = window.__recCaption || '';
    document.body.appendChild(cap);
    const pos = window.__recPos || { x: ${W / 2}, y: ${H / 2} };
    c.style.left = pos.x + 'px'; c.style.top = pos.y + 'px';
    document.addEventListener('mousemove', e => { window.__recPos = { x: e.clientX, y: e.clientY };
      c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
    document.addEventListener('mousedown', e => { const r = document.createElement('div'); r.className = '__rec_ripple';
      r.style.left = e.clientX + 'px'; r.style.top = e.clientY + 'px'; document.body.appendChild(r);
      setTimeout(() => r.remove(), 600); }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install); else install();
})();`;

async function setup(clip) {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1, colorScheme: 'light' });
  await context.addInitScript(OVERLAY);
  await context.addInitScript(() => { try { localStorage.setItem('theme', 'light'); } catch (e) {} });
  const page = await context.newPage();
  // confirm() and alert() are accepted; prompt() gets its default answer.
  page.on('dialog', d => (d.type() === 'prompt' ? d.accept(d.defaultValue()) : d.accept()).catch(() => {}));
  const frames = [];
  const dir = path.join(__dirname, `.frames-${clip}`);
  fs.rmSync(dir, { recursive: true, force: true }); fs.mkdirSync(dir, { recursive: true });
  const cdp = await context.newCDPSession(page);
  let recording = false;
  cdp.on('Page.screencastFrame', async f => {
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
    if (!recording) return;
    const file = path.join(dir, `${String(frames.length).padStart(5, '0')}.jpg`);
    fs.writeFileSync(file, Buffer.from(f.data, 'base64'));
    frames.push({ file, t: f.metadata.timestamp });
  });
  let mouse = { x: W / 2, y: H / 2 };
  const R = {
    page, browser, context, cdp, dir,
    async start() {
      await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 92, maxWidth: W, maxHeight: H, everyNthFrame: 1 });
      recording = true;
    },
    async stop() {
      await page.waitForTimeout(1200);           // hold the last frame
      recording = false;
      await cdp.send('Page.stopScreencast').catch(() => {});
      await browser.close();
      return frames;
    },
    wait: ms => page.waitForTimeout(ms),
    async caption(text, hold = 0) {
      await page.evaluate(t => { window.__recCaption = t || '';
        const c = document.getElementById('__rec_caption'); if (c) c.textContent = t || ''; }, text);
      if (hold) await page.waitForTimeout(hold);
    },
    async moveTo(target, opts = {}) {
      const loc = typeof target === 'string' ? page.locator(target).first() : target;
      await loc.waitFor({ state: 'visible', timeout: opts.timeout ?? 15000 });
      await loc.scrollIntoViewIfNeeded();
      const b = await loc.boundingBox();
      const x = b.x + (opts.dx ?? b.width / 2), y = b.y + (opts.dy ?? b.height / 2);
      const steps = Math.max(10, Math.round(Math.hypot(x - mouse.x, y - mouse.y) / 22));
      for (let i = 1; i <= steps; i++) {
        const k = i / steps, e = k < .5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2;
        await page.mouse.move(mouse.x + (x - mouse.x) * e, mouse.y + (y - mouse.y) * e);
        await page.waitForTimeout(12);
      }
      mouse = { x, y };
      return loc;
    },
    async click(target, opts = {}) {
      await R.moveTo(target, opts);
      await page.waitForTimeout(opts.pause ?? 200);
      await page.mouse.down(); await page.waitForTimeout(70); await page.mouse.up();
      await page.waitForTimeout(opts.after ?? 700);
    },
    async type(target, text, delay = 40) {
      await R.click(target, { after: 120 });
      await page.keyboard.press('Control+A');
      await page.keyboard.type(text, { delay });
    },
    async select(target, value, after = 700) {
      await R.click(target, { after: 150 });
      await (typeof target === 'string' ? page.locator(target).first() : target).selectOption(value);
      await page.waitForTimeout(after);
    },
    async scroll(dy, steps = 20) {
      for (let i = 0; i < steps; i++) { await page.mouse.wheel(0, dy / steps); await page.waitForTimeout(16); }
      await page.waitForTimeout(400);
    },
    // Smoothly bring an element to the top of the viewport.
    async reveal(target, block = 'start') {
      await page.locator(target).first().evaluate((el, b) => el.scrollIntoView({ behavior: 'smooth', block: b }), block);
      await page.waitForTimeout(900);
    },
    async nav(id, after = 1300) { await R.click(`#nav-${id}`, { after }); },
    async closeModal() {
      const close = page.locator('.modal:visible .modal-close').first();
      if (await close.count()) await R.click(close, { after: 500 });
    },
  };
  return R;
}

async function login(R, user = 'admin', pass = 'adminpass', { show = false } = {}) {
  const { page } = R;
  await page.goto(BASE + '/');
  await page.waitForSelector('#login-screen', { state: 'visible' });
  if (show) {
    await R.start();
    await R.wait(400);
    await R.type('#username', user);
    await R.type('#password', pass, 30);
    await R.click('#login-form button[type="submit"]', { after: 300 });
  } else {
    await page.fill('#username', user); await page.fill('#password', pass);
    await page.click('#login-form button[type="submit"]');
  }
  await page.waitForSelector('#main-app', { state: 'visible' });
  await R.wait(1000);
  if (!show) { await R.start(); await R.wait(300); }
}

async function openChange(R, repo, changeId) {
  await R.nav('dashboard', 900);
  const group = R.page.locator(`summary:has-text("${repo}"), .repo-group-header:has-text("${repo}")`).first();
  await R.click((await group.count()) ? group : R.page.getByText(repo, { exact: false }).first(), { after: 600 });
  await R.click(R.page.locator(`.change-item:has-text("${changeId}")`).first(), { after: 1400 });
}

// Wait for the deployment log modal to show a final status.
async function waitDeployment(R, timeout = 180000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    const text = await R.page.locator('#deployment-logs-modal').innerText().catch(() => '');
    if (/\b(succeeded|failed|timeout)\b/i.test(text)) return text;
    await R.wait(1000);
  }
  throw new Error('deployment did not finish');
}

const PLAN_WAF = `OpenTofu used the selected providers to generate the following execution plan.
Resource actions are indicated with the following symbols:
  + create
  ~ update in-place
  - destroy

OpenTofu will perform the following actions:

  # aws_wafv2_web_acl.edge will be updated in-place
  ~ resource "aws_wafv2_web_acl" "edge" {
        id   = "3f1c2b7e-9d4a-4e1b-8c2f-5a6b7c8d9e0f"
        name = "edge-acl"
      ~ rule {
          ~ priority = 10 -> 5
            name     = "rate-limit"
        }
    }

  # aws_route53_record.api_v1 will be destroyed
  - resource "aws_route53_record" "api_v1" {
      - name    = "api-v1.acme.example"
      - type    = "CNAME"
    }

  # aws_route53_record.api_v2 will be created
  + resource "aws_route53_record" "api_v2" {
      + name    = "api.acme.example"
      + type    = "A"
    }

Plan: 1 to add, 1 to change, 1 to destroy.
`;

const CLIPS = {
  // ---------------------------------------------------------------- Cost (c3x plugin)
  // Needs a change priced above the threshold (CHG-COST-A, +$584/mo), one planned in the
  // payments-production workspace under an approved $25 rule (CHG-RULE-PRODUCTION), and admin2.
  // Both are priced from real OpenTofu plans through the terraform executor.
  async 'tofu-cost-estimation'(R) {
    const { page } = R;
    await login(R);
    await R.caption('c3x prices the OpenTofu plan of every change: open-source, no API key');
    await openChange(R, 'demo/payments-infra', 'CHG-COST-A');
    await R.reveal('#change-details .cost-section', 'start');
    await R.wait(1800);
    await R.caption('+$584/month is above the $500 threshold: OPA asks for a third approver and adds risk');
    await R.moveTo(page.locator('#change-details .cost-section .security-advice').first()); await R.wait(2400);
    await R.caption('Each resource with its monthly cost, from the plan');
    await R.click(page.locator('#change-details .cost-section summary:has-text("resource")').first(), { after: 2600 });
    await R.closeModal();

    await R.caption('Cost Rules: the threshold per OpenTofu workspace (tfstate), changed at runtime');
    await R.nav('costrules', 2600);
    await R.caption('An admin proposes a rule for the staging workspace');
    await R.type('#costrules-workspace', 'staging');
    await R.type('#costrules-threshold', '250', 80);
    await R.click('#costrules-unknown', { after: 300 });
    await R.type('#costrules-reason', 'Staging budget: rises above $250/mo need a third approver', 18);
    await R.click('#costrules-propose-card button:has-text("Propose")', { after: 1400 });
    await R.caption('Four-eyes: it is not in force until another admin approves it');
    await R.reveal('#costrules-pending', 'center'); await R.wait(2600);

    await R.caption('A second admin approves: signed, audited and in force at once');
    await page.goto(BASE + '/logout');
    await page.waitForSelector('#login-screen', { state: 'visible' });
    await page.fill('#username', 'admin2'); await page.fill('#password', 'admin2pass');
    await page.click('#login-form button[type="submit"]');
    await page.waitForSelector('#main-app', { state: 'visible' });
    await R.nav('costrules', 1800);
    await R.click(page.locator('#costrules-pending button:has-text("Approve")').first(), { after: 2000 });
    await R.reveal('#costrules-in-force', 'center'); await R.wait(2400);

    await R.caption('A change planned in payments-production: $30/month, but that workspace\'s rule says above $25');
    await R.nav('dashboard', 900);
    const item = page.locator('.change-item:has-text("CHG-RULE-PRODUCTION")').first();
    if (!(await item.isVisible())) await R.click(page.locator('summary:has-text("demo/payments-infra")').first(), { after: 600 });
    await R.click(item, { after: 1400 });
    await R.reveal('#change-details .cost-section', 'start');
    await R.wait(3200);
  },

  // ---------------------------------------------------------------- Drift (tfdriftcheck)
  // Needs a workspace that drifted: a resource changed outside OpenTofu and one created
  // outside every state, found by a check (DRIFT-1-1), and a change of the same
  // repository and environment (CHG-PAY-2).
  async 'drift-check'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Every hour, each OpenTofu workspace is checked for drift: the dashboard counts it');
    await R.moveTo('#stat-card-drift'); await R.wait(1600);
    await R.click('#stat-card-drift', { after: 1800 });
    await R.caption('A change to a drifted workspace gets +25 risk until the drift is resolved or accepted');
    const item = id => page.locator(`.change-item:has-text("${id}")`).first();
    if (!(await item('CHG-PAY-2').isVisible())) await R.click(page.locator('summary:has-text("demo/payments-infra")').first(), { after: 700 });
    await R.click(item('CHG-PAY-2'), { after: 1600 });
    await R.reveal('#change-drift', 'center'); await R.wait(2800);
    await R.caption('The drift itself is a change: what changed outside OpenTofu, and what no state manages');
    await R.click(item('DRIFT-1-1'), { after: 1600 });
    await R.reveal('#change-drift', 'start'); await R.wait(3600);
    await R.caption('Approving it (two approvers) accepts the drift; applying the approved configuration undoes it');
    await R.reveal('#change-details .change-governance', 'start'); await R.wait(2600);

    await R.caption('Drift: every workspace, its last check and the time drift takes to resolve');
    await R.nav('drift', 2600);
    await R.caption('tofu plan -refresh-only -detailed-exitcode, plus an inventory of resources outside every state');
    await R.click(page.locator('#drift-targets button:has-text("Details")').first(), { after: 1800 });
    await R.reveal('#drift-detail-card', 'start'); await R.wait(3000);
    await R.caption('Admins choose what the inventory lists and what it ignores; every check is kept as evidence');
    await R.scroll(420); await R.wait(2800);
  },

  // ---------------------------------------------------------------- Ansible executor
  async 'ansible-receptor-nodes'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Receptor Nodes: the execution mesh that runs Ansible, one node per datacenter');
    await R.nav('nodes', 1800);
    await R.caption('Filter the nodes by datacenter or status');
    await R.select('#filter-datacenter', 'dc1', 1400);
    await R.select('#filter-datacenter', '', 1000);
    await R.caption('Add Node registers a new execution node');
    await R.click('#add-node-button', { after: 800 });
    await R.type('#node-id', 'exec-03.dc1');
    await R.type('#node-name', 'Execution node 3, dc1');
    await R.type('#node-datacenter', 'dc1');
    await R.type('#node-address', 'exec-03.dc1.example.com:7323');
    await R.type('#node-capabilities', 'ansible, ansible-runner', 30);
    await R.caption('Metadata is free-form JSON, e.g. the rack or zone', 0);
    await R.click('#node-metadata', { after: 100 });
    await page.keyboard.type('{"zone": "dc1-a", "rack": "r12"}', { delay: 25 });
    await R.wait(600);
    await R.click('#receptor-node-modal button:has-text("Save Node")', { after: 1500 });
    await R.caption('The node is listed; Edit changes its details, Delete removes it');
    await R.moveTo(page.locator('.receptor-node-item:has-text("exec-03.dc1")').first());
    await R.wait(1200);
    await R.click(page.locator('.receptor-node-item:has-text("exec-03.dc1") button:has-text("Edit")').first(), { after: 1500 });
    await R.click('#receptor-node-modal button:has-text("Cancel")', { after: 700 });
    await R.caption('Deploy settings choose the node per datacenter (target_node_id)', 2200);
  },

  async 'ansible-deploy-settings'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Repositories: each monitored repository has its deploy settings');
    await R.nav('repositories', 1800);
    const row = page.locator('tr:has-text("acme/payments-infra")').first();
    await R.moveTo(row); await R.wait(600);
    await R.click(row.locator('button:has-text("Deploy settings")'), { after: 1500 });
    await R.caption('payments-infra runs site.yml with Ansible; dc1 and dc2 each use their own node and inventory', 2600);
    await R.click(page.locator('#deploy-config-list button:has-text("Edit")').first(), { after: 1200 });
    await R.caption('Edit: executor, playbook, inventory, extra vars, facts capture, datacenters');
    await R.reveal('#deploy-config-fields', 'start');
    await R.scroll(500); await R.wait(1600);
    await R.caption('Who may deploy, per environment: a minimum role and, optionally, named users');
    await R.reveal('#deploy-permission-list', 'center');
    await R.wait(2200);
    await R.type('#deploy-perm-env', 'staging');
    await R.select('#deploy-perm-role', 'editor', 400);
    await R.click('button:has-text("Save who may deploy")', { after: 1500 });
    await R.caption('Saved: editors may deploy to staging; production stays limited to gitlab-ci and admin', 2200);
    await R.click('#deploy-config-modal button:has-text("Close")', { after: 600 });
    await R.caption('Settings & Compliance → Deployments shows the same settings for every repository');
    await R.nav('settings', 900);
    await R.click('#subtab-btn-deployments', { after: 2500 });
  },

  async 'ansible-deploy'(R) {
    const { page } = R;
    await login(R);
    await R.caption('An approved change: 2 of 2 approvals for the commit, security check passed');
    await openChange(R, 'fake-gitlab:8080/acme/payments-infra', 'CHG-2001');
    await R.moveTo('#change-details .approval-count'); await R.wait(1200);
    await R.caption('Deploy shows the deploy plan: executor, commit and the settings that will run');
    await R.click('#change-details button:has-text("Deploy Change")', { after: 1800 });
    // A commit is deployed once per datacenter: DC=dc2 records the clip again after dc1.
    const dc = process.env.DC || 'dc1', other = dc === 'dc1' ? 'dc2' : 'dc1';
    await R.caption(`Each datacenter runs its own settings: ${other} uses receptor-${other} and its inventory`);
    await R.select('#deployment-plan-datacenter', other, 1600);
    await R.select('#deployment-plan-datacenter', dc, 1200);
    await R.caption(`Deploy to ${dc}: Diffplane signs the order and sends the approved commit to receptor-${dc}`);
    await R.click('#deployment-modal button:has-text("Deploy")', { after: 800 });
    await R.caption('The log follows the run: facts are captured before and after the playbook');
    await waitDeployment(R);
    await R.wait(800);
    await page.locator('#deployment-logs-modal pre, #deployment-logs-modal .logs').first()
      .evaluate(el => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })).catch(() => {});
    await R.caption(`Succeeded: release.json written on host-${dc} by the ${dc} node`, 2400);
    await R.click('#deployment-logs-modal button:has-text("Close")', { after: 1000 });
    await R.click(page.locator('.change-item:has-text("CHG-2001")').first(), { after: 1500 });
    await R.caption('The deployment is recorded on the change, per datacenter');
    await R.reveal('#change-details .deployments, #change-details [id^="deployments"], #change-details .deployment-item', 'center').catch(() => {});
    await R.wait(2400);
  },

  async 'ansible-facts-viz'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Ansible Facts Viz: what each deployment changed on every host');
    await R.nav('facts', 1200);
    await R.select('#facts-change', 'CHG-2001', 1500);
    await R.caption('Applied: facts before and after the deployment, per host');
    await R.click('.facts-tab[data-view="applied"]', { after: 2600 });
    await R.caption('Revert: what rolling the deployment back would change');
    await R.click('.facts-tab[data-view="revert"]', { after: 2600 });
    await R.caption('To apply: what the change would still alter in an environment it has not reached');
    await R.click('.facts-tab[data-view="plan"]', { after: 2600 });
    await R.caption('Check run: an ansible-playbook --check --diff log, drawn per task and host');
    await R.click('.facts-tab[data-view="check"]', { after: 1800 });
    await R.caption('Add a check run: upload the CI log and name the environment');
    await page.setInputFiles('#facts-check-file', path.join(__dirname, '.check-dc1.log'));
    await R.moveTo('#facts-check-file'); await R.wait(600);
    await R.type('#facts-check-env', 'dc1', 80);
    await R.click('#facts-check-upload button:has-text("Upload")', { after: 2500 });
    await R.caption('The diff behind each change is one click away');
    const changed = page.locator('#facts-plan details summary, #facts-plan summary').nth(1);
    if (await changed.count()) await R.click(changed, { after: 2200 });
    await R.caption('LLDP topology: how hosts are cabled, from lldpcli facts');
    await R.click('.facts-tab[data-view="topology"]', { after: 2400 });
    await R.caption('Every graph is Mermaid: copy the source into your own docs');
    await R.click('.facts-tab[data-view="applied"]', { after: 1200 });
    await R.click('#facts-view summary:has-text("Mermaid source")', { after: 2400 });
  },

  // ------------------------------------------------------------- OpenTofu executor
  async 'tofu-executors'(R) {
    const { page } = R;
    await login(R);
    await R.caption('OpenTofu Executor: the registered executors, one per datacenter');
    await R.nav('terraform', 2000);
    await R.moveTo(page.locator('#terraform-executors-list .receptor-node-item').first()); await R.wait(1200);
    await R.caption('Execute runs plan, apply or destroy on one executor');
    await R.click(page.locator('#terraform-executors-list .receptor-node-item:has-text("tf-dc1") button:has-text("Execute")').first(), { after: 1500 });
    await page.evaluate(() => loadTerraformExecutions()); await R.wait(800);
    await R.caption('Executions lists every run with its command, executor and status');
    await R.reveal('#terraform-executions-list', 'center');
    await R.wait(2600);
  },

  async 'tofu-deploy'(R) {
    const { page } = R;
    await login(R);
    await R.caption('network-infra deploys with OpenTofu: the approved commit runs on the datacenter\'s executor');
    await openChange(R, 'fake-gitlab:8080/acme/network-infra', 'CHG-2002');
    await R.click('#change-details button:has-text("Deploy Change")', { after: 1800 });
    await R.caption('Plan: OpenTofu, apply in ".", vlan 120; dc1 runs on tf-dc1 with dc1\'s credential', 2200);
    await R.click('#deployment-modal button:has-text("Deploy")', { after: 800 });
    await R.caption('tofu init and apply on tf-dc1');
    await waitDeployment(R);
    await page.locator('#deployment-logs-modal pre, #deployment-logs-modal .logs').first()
      .evaluate(el => el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })).catch(() => {});
    await R.wait(2200);
    await R.click('#deployment-logs-modal button:has-text("Close")', { after: 1200 });
    await R.caption('dc2 has no OpenTofu deployment window (OPA policy): the deploy is refused');
    await R.click('#change-details button:has-text("Deploy")', { after: 1500 });
    await R.select('#deployment-plan-datacenter', 'dc2', 1000);
    await R.click('#deployment-modal button:has-text("Deploy")', { after: 1500 });
    await R.moveTo('#deployment-error'); await R.wait(3200);
    await R.click('#deployment-modal button:has-text("Cancel")', { after: 600 });
  },

  async 'tofu-plan-ingest'(R) {
    const { page } = R;
    fs.writeFileSync(path.join(R.dir, 'edge-waf.plan.txt'), PLAN_WAF);
    await login(R, 'editor', 'editorpass');
    await R.caption('Tofu Plan Ingest: attach an OpenTofu plan to a change so it is scored');
    await R.nav('ingest', 1000);
    await R.type('#ingest-change-id', 'CHG-1044', 60);
    await page.keyboard.press('Escape');
    await R.select('#ingest-plan-type', 'opentofu', 400);
    await R.caption('Upload the tofu plan output (or paste it): the resource counts are read from it');
    await R.moveTo('#ingest-plan-file');
    await page.setInputFiles('#ingest-plan-file', path.join(R.dir, 'edge-waf.plan.txt'));
    await R.wait(1600);
    await R.reveal('#ingest-resources-added', 'center');
    await R.wait(1200);
    await R.click('button:has-text("Submit Plan")', { after: 1800 });
    await R.caption('Ingested: the plan is stored with the change, with who submitted it');
    await R.moveTo('#ingest-result'); await R.wait(1400);
    await R.reveal('#plans-list', 'start');
    await R.moveTo(page.locator('#plans-list tr:has-text("CHG-1044")').first()); await R.wait(1600);
    await R.caption('Filter the ingested plans by change');
    await R.type('#plans-filter-change-id', 'CHG-1044', 60);
    await R.click('#ingest-section button:has-text("Refresh")', { after: 2400 });
  },

  // ------------------------------------------------------------------ Tofu State Viz
  async 'tfstate-ingest-history'(R) {
    const { page } = R;
    const st = JSON.parse(fs.readFileSync(path.join(__dirname, 'states', 'staging-next.tfstate'), 'utf8'));
    fs.writeFileSync(path.join(R.dir, 'terraform.tfstate'), JSON.stringify(st, null, 2));
    await login(R);
    await R.caption('Tofu State Viz: record OpenTofu state snapshots per workspace');
    await R.nav('tfstate', 1500);
    await R.type('#tfstate-ingest-workspace', 'staging', 60);
    await R.type('#tfstate-ingest-change-id', 'CHG-1041', 50);
    await R.caption('Upload terraform.tfstate (or paste the JSON), optionally linked to a change');
    await R.moveTo('#tfstate-ingest-file');
    await page.setInputFiles('#tfstate-ingest-file', path.join(R.dir, 'terraform.tfstate'));
    await R.wait(1400);
    await R.click('#tfstate-history-panel button:has-text("Ingest State"), button:has-text("Ingest State")', { after: 2000 });
    await R.moveTo('#tfstate-ingest-result'); await R.wait(1400);
    await R.caption('History: every snapshot with its serial, OpenTofu version and change');
    await R.moveTo(page.locator('#tfstate-history-list tr').nth(1)); await R.wait(1400);
    await R.type('#tfstate-filter-workspace', 'staging', 70);
    await R.wait(1800);
  },

  async 'tfstate-viewer'(R) {
    const { page } = R;
    await login(R);
    await R.caption('State Resource Viewer: every resource in a snapshot');
    await R.nav('tfstate', 1200);
    await R.click('#tfstate-tab-viewer', { after: 1200 });
    const first = await page.locator('#tfstate-viewer-select-state option').nth(1).getAttribute('value');
    await R.select('#tfstate-viewer-select-state', first, 1800);
    await R.scroll(400); await R.wait(1400); await R.scroll(-400);
    await R.caption('Graph view: resources and their dependencies');
    await R.click('button:has-text("Graph")', { after: 1000 });
    await R.reveal('#tfstate-graph-filter', 'start'); await R.wait(1200);
    await R.caption('Filter, change the direction, zoom and fit');
    await R.type('#tfstate-graph-filter', 'aws_db', 90); await R.wait(1500);
    await R.type('#tfstate-graph-filter', '', 0); await page.keyboard.press('Backspace'); await R.wait(800);
    await R.select('#tfstate-graph-direction', await page.locator('#tfstate-graph-direction option').nth(1).getAttribute('value'), 1500);
    await R.click('button[onclick="tfGraphZoom(1.3)"]', { after: 600 });
    await R.click('button[onclick="tfGraphZoom(1.3)"]', { after: 900 });
    await R.click('button[onclick="tfGraphFit()"]', { after: 1200 });
    await R.caption('Export the graph as an image, or copy its Mermaid source');
    await R.moveTo('button[onclick="tfGraphExport()"]'); await R.wait(1500);
  },

  async 'tfstate-compare'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Compare Environments: production against staging, resource by resource');
    await R.nav('tfstate', 1200);
    await R.click('#tfstate-tab-compare', { after: 1000 });
    await R.select('#tfstate-compare-workspace-a', 'production', 600);
    await R.select('#tfstate-compare-workspace-b', 'staging', 600);
    await R.click('button:has-text("Compare States")', { after: 2000 });
    await R.scroll(330); await R.wait(1600);
    await R.caption('Only in staging, only in production, or different: filter by kind');
    await R.click('button[onclick="filterCompareResults(\'added\')"]', { after: 1500 });
    await R.click('button[onclick="filterCompareResults(\'modified\')"]', { after: 1800 });
    await R.click('button[onclick="filterCompareResults(\'removed\')"]', { after: 1500 });
  },

  async 'tfstate-editor'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Edit & Validate: open a snapshot as JSON, edit, validate and save');
    await R.nav('tfstate', 1200);
    await R.click(page.locator('#tfstate-history-list tr:has-text("staging") button:has-text("Edit")').first(), { after: 1800 });
    await R.caption('Validate checks the structure: version, lineage, serial, resources');
    await R.click('button[onclick="tfeValidate(true)"]', { after: 2000 });
    const ed = page.locator('#tfstate-editor-panel textarea').first();
    await R.caption('A change: raise the alarm threshold from 80 to 90');
    await ed.evaluate(el => { const i = el.value.indexOf('"threshold"'); el.focus(); el.setSelectionRange(i, i + 16);
      const lh = parseFloat(getComputedStyle(el).lineHeight) || 18; el.scrollTop = el.value.slice(0, i).split('\n').length * lh - 120; });
    await R.moveTo(ed); await R.wait(900);
    await ed.evaluate(el => { el.setRangeText('"threshold": 90', el.selectionStart, el.selectionEnd, 'end'); el.dispatchEvent(new Event('input', { bubbles: true })); });
    await R.wait(1200);
    await R.caption('Bump the serial, format, validate again');
    await R.click('button[onclick="tfeBumpSerial()"]', { after: 1000 });
    await R.click('button[onclick="tfeFormat()"]', { after: 900 });
    await R.click('button[onclick="tfeValidate(true)"]', { after: 1600 });
    await R.caption('Save records a new snapshot; Download gives you the edited file');
    await R.click('button[onclick="tfeSave()"]', { after: 2200 });
    await R.moveTo('button[onclick="tfeDownload()"]'); await R.wait(1400);
  },

  // ------------------------------------------------------------- Compliance tools
  async 'compliance-approvals'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Four eyes: a production change needs approvals from people other than its author');
    await openChange(R, 'acme/platform/payments-infra', 'CHG-1042');
    await R.moveTo('#change-details .approval-count'); await R.wait(1800);
    await R.caption('The risk score lists every scoring term and why it scored');
    await R.click('#change-details .change-risk', { after: 2800 });
    await page.keyboard.press('Escape'); await R.closeModal();
    await R.caption('Approving counts only for the reviewed commit');
    await R.click('#change-details button:has-text("Approve")', { after: 1800 });
    await R.moveTo('#change-details .approval-count'); await R.wait(1800);
    await R.caption('The author\'s own approval was refused, and recorded in the audit log');
    await R.nav('audit-log', 1200);
    await R.select('#audit-filter-status', 'denied', 300);
    await R.click('#audit-log-section button:has-text("Refresh")', { after: 1500 });
    await R.click(page.locator('#audit-log-list tr:has-text("denied")').first(), { after: 2600 });
  },

  async 'compliance-opa-policies'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Settings & Compliance → OPA Policies: the Rego policies Diffplane enforces');
    await R.nav('settings', 1500);
    await R.caption('View draws a policy: each box is a rule, every listed condition must hold');
    await R.click(page.locator('#policy-list-container > *:has-text("change_approval.rego") button:has-text("View")').first(), { after: 1800 });
    await R.reveal('#policy-viewer-card', 'start'); await R.wait(1800);
    await R.scroll(500); await R.wait(1400);
    await R.caption('deployment_window.rego: when each datacenter and executor may deploy');
    await R.reveal('#policy-list-container', 'center');
    await R.click(page.locator('#policy-list-container > *:has-text("deployment_window.rego") button:has-text("View")').first(), { after: 1800 });
    await R.reveal('#policy-viewer-card', 'start'); await R.wait(1600);
    await R.click('#policy-viewer-source summary', { after: 900 });
    await R.scroll(600); await R.wait(1800);
    await R.caption('Import a policy: name it, paste the Rego, Import');
    await R.reveal('#policy-import-name', 'center');
    await R.type('#policy-import-name', 'change_freeze.rego', 50);
    await R.click('#policy-import-content', { after: 100 });
    await page.keyboard.type('package diffplane.freeze\n\ndeny contains msg if {\n  input.environment == "production"\n  input.day == "Friday"\n  msg := "no production changes on Fridays"\n}\n', { delay: 12 });
    await R.click('button:has-text("Import Policy")', { after: 1500 });
    await R.caption('Refused here: policies change through reviewed commits to policies/ (POLICY_IMPORT_ENABLED=false)');
    await R.moveTo('#policy-import-status'); await R.wait(3200);
  },

  async 'compliance-security-scan'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Security: scan results of every change, checked against CISA KEV, Exploit-DB, EPSS and OSV');
    await R.nav('security', 2200);
    await R.moveTo(page.locator('#security-overview tr:has-text("CHG-1043")').first(), { dx: 700 }); await R.wait(1800);
    await R.caption('On the change: each finding, and why the change needs a third approver');
    await openChange(R, 'acme/platform/kubernetes', 'CHG-1043');
    await R.reveal('#change-details .security-section, #change-details .security-card', 'start').catch(() => {});
    const det = page.locator('#change-details summary:has-text("finding")').first();
    if (await det.count()) await R.click(det, { after: 1500 });
    await R.caption('Mitigate a finding: false positive, accepted risk or compensating control, with an expiry');
    await R.click(page.locator('#change-details button:has-text("Mitigate")').last(), { after: 1200 });
    await R.select('#mitigation-kind', 'compensating_control', 600);
    await R.click('#mitigation-reason', { after: 100 });
    await page.keyboard.type('The ingress only listens inside the VPN; WAF rule 942 blocks the payload.', { delay: 18 });
    await R.type('#mitigation-days', '30', 80);
    await R.click('#mitigation-submit', { after: 1800 });
    await R.caption('A security approver decides on the proposal; it shows under Mitigations');
    await R.nav('security', 1500);
    await R.reveal('#security-mitigations', 'center'); await R.wait(2200);
    await R.caption('Official sources and recent threats that match your results');
    await R.reveal('#security-sources', 'start'); await R.wait(2600);
  },

  async 'compliance-release-templates'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Compliance Release Templates: the formats release notes are written in');
    await R.nav('settings', 1000);
    await R.click('#subtab-btn-templates', { after: 1800 });
    await R.caption('Add your own: Markdown with placeholders Diffplane fills from its records');
    await R.click('#btn-add-compliance-template', { after: 1200 });
    await R.type('#cte-title', 'Change Advisory Board Record', 35);
    await R.type('#cte-description', 'Weekly CAB minutes', 35);
    await R.click('#cte-content', { after: 100 });
    // Text is typed; [NAME] parts are inserted by clicking the placeholder list.
    const parts = ['# Change Advisory Board record\n\n- **Change**: ', ['CHANGE_ID'], '\n- **System**: ', ['SYSTEM'],
      '\n- **Risk**: ', ['RISK_LEVEL'], '\n- **Approvals**: ', ['PEER_REVIEW'], '\n- **Security**: ', ['SECURITY'], '\n'];
    for (const part of parts) {
      if (typeof part === 'string') { await page.keyboard.type(part, { delay: 22 }); continue; }
      await R.click(page.locator('#cte-placeholder-list').getByText(`[${part[0]}]`, { exact: true }), { after: 350 });
      await page.locator('#cte-content').evaluate(el => { el.focus(); el.setSelectionRange(el.value.length, el.value.length); });
    }
    await R.moveTo('#cte-check'); await R.wait(1200);
    await R.click('#cte-save', { after: 1600 });
    await R.caption('Default Format per Repository: payments-infra now writes its notes as a CAB record');
    await R.reveal('#compliance-repo-defaults', 'center'); await R.wait(800);
    const def = page.locator('#compliance-repo-defaults tr:has-text("payments-infra") select').first();
    const cab = await def.locator('option:has-text("Change Advisory Board")').first().getAttribute('value');
    await R.select(def, cab, 1800);
    await R.caption('Pick a change: its repository\'s format is preselected. Generate fills in the records');
    await R.reveal('#compliance-change-select', 'center');
    await R.select('#compliance-change-select', await page.locator('#compliance-change-select option:has-text("CHG-2001")').first().getAttribute('value'), 1400);
    await R.click('#settings-templates-panel button[onclick="generateComplianceReleaseNotes()"]', { after: 1800 });
    await R.reveal('#compliance-notes-output', 'center'); await R.wait(3000);
  },

  async 'compliance-signed-releases'(R) {
    const { page, cdp } = R;
    // A virtual FIDO2 key: what a YubiKey does, without the hardware.
    await cdp.send('WebAuthn.enable');
    await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', transport: 'usb',
      hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
    await login(R);
    await R.caption('Settings & Compliance → Security Keys: register your hardware key (YubiKey, ...)');
    await R.nav('settings', 900);
    await R.click('#subtab-btn-keys', { after: 1500 });
    await R.type('#new-key-name', 'YubiKey 5 NFC', 50);
    await R.click('button:has-text("Add security key")', { after: 2200 });
    await R.caption('Test my key: a signature checked against the registered key');
    await R.click('button:has-text("Test my key")', { after: 2200 });
    await R.caption('Release notes: generate them for a change, then sign them with the key');
    await R.click('#subtab-btn-templates', { after: 1500 });
    await R.select('#compliance-change-select', await page.locator('#compliance-change-select option:has-text("CHG-2002")').first().getAttribute('value'), 800);
    await R.click('#settings-templates-panel button[onclick="generateComplianceReleaseNotes()"]', { after: 2200 });
    await R.reveal('#release-notes-signoff', 'center'); await R.wait(1400);
    await R.click(page.locator('#release-notes-signoff button:has-text("Sign with security key")').first(), { after: 2500 });
    await R.caption('Signed Releases: every release notes document with its signatures');
    await R.nav('releases', 1800);
    await R.click(page.locator('#releases-list tr:has-text("CHG-2002"), #releases-list .release-item:has-text("CHG-2002")').first(), { after: 2000 });
    await R.reveal('#release-detail-card', 'start'); await R.wait(1600);
    await R.caption('Export the signed PDF, or the evidence as JSON for auditors');
    await R.moveTo('#release-detail-card button:has-text("PDF")'); await R.wait(900);
    await R.moveTo('#release-detail-card button:has-text("Evidence")'); await R.wait(1600);
  },

  async 'compliance-gitlab-users'(R) {
    const { page } = R;
    await login(R);
    await R.caption('GitLab Users: authors of merged MRs may not approve the release that contains them');
    await R.nav('settings', 900);
    await R.click('#subtab-btn-identities', { after: 1800 });
    await R.caption('Map a GitLab username to the Diffplane user when the names differ');
    await R.type('#identity-gitlab', 'jdoe-acme', 50);
    await R.type('#identity-diffplane', 'reviewer', 50);
    await R.click('#identity-links-container button:has-text("Map")', { after: 1800 });
    await R.moveTo(page.locator('#identity-links-container tr:has-text("jdoe-acme")').first()); await R.wait(2200);
  },

  async 'compliance-audit-log'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Audit Log: every action, chained by HMAC hashes and signed checkpoints');
    await R.nav('audit-log', 1800);
    await R.caption('Filter by actor, action or status');
    await R.type('#audit-filter-action', 'change.approve', 60);
    await R.click('#audit-log-section button:has-text("Refresh")', { after: 1500 });
    await R.click(page.locator('#audit-log-list tbody tr').first(), { after: 2200 });
    await R.type('#audit-filter-action', '', 0); await page.keyboard.press('Backspace');
    await R.click('#audit-log-section button:has-text("Refresh")', { after: 1200 });
    await R.caption('Checkpoint now: sign the chain head and write it to the external anchor');
    await R.click('#audit-checkpoint-button', { after: 2000 });
    await R.caption('Verify integrity: recompute the whole chain and check every signed checkpoint');
    await R.click('#audit-verify-button', { after: 2500 });
    await R.moveTo('#audit-verify-result'); await R.wait(2600);
  },

  async 'notifications'(R) {
    const { page } = R;
    await login(R);
    await R.caption('Notifications: where approvals, deployments and security events are announced');
    await R.nav('notifications', 1500);
    const enable = async id => { if (!(await page.isChecked(id))) await R.click(id, { after: 400 }); else await R.moveTo(id); };
    await R.caption('Slack: tick Enabled, then the incoming-webhook URL and an optional channel');
    await enable('#slack-enabled');
    await R.type('#slack-webhook-url', 'https://hooks.slack.com/services/T000/B000/XXXXXXXX', 15);
    await R.type('#slack-channel', '#infra-changes', 50);
    await R.caption('Microsoft Teams: the channel\'s incoming-webhook URL');
    await enable('#teams-enabled');
    await R.type('#teams-webhook-url', 'https://acme.webhook.office.com/webhookb2/demo', 15);
    await R.caption('Email: SMTP server, sender and recipients');
    await R.type('#email-to', 'cab@acme.example, platform@acme.example', 25);
    await R.caption('Save Configuration applies it to every channel');
    await R.click('button:has-text("Save Configuration")', { after: 1500 });
    await R.moveTo('#notifications-save-status'); await R.wait(2200);
  },

  // -------------------------------------------- State Backend (tfstate_backend plugin)
  // Needs seed_tfstate.py: network-production written through the http backend, dns-production with
  // a forged version appended in the database, and the stack's
  // REQUIRE_GOVERNANCE_SIGNATURES=true (always on in production).
  async 'tfstate-ledger'(R) {
    const { page } = R;
    const tab = name => page.locator(`#tfb-ws-detail .tfb-sub button:has-text("${name}")`).first();
    const ws = async name => { await R.click(page.locator(`.tfb-ws:has-text("${name}")`).first(), { after: 1200 }); };
    await login(R);
    await R.caption('State Backend: Terraform state kept by Diffplane, in its own database');
    await R.nav('tfbackend', 1500);
    await ws('network-production');
    await R.caption('Every version is hash-chained to the one before and signed with the governance key');
    await R.click(tab('Versions'), { after: 1200 });
    await R.moveTo(page.locator('#tfb-ws-body tbody tr').first().locator('td').nth(5)); await R.wait(2600);
    await R.caption('Verify ledger walks the whole history and compares it with Diffplane\'s audit log');
    await R.click(tab('Overview'), { after: 1000 });
    await R.click('button:has-text("Verify ledger")', { after: 1400 });
    await R.moveTo('#tfb-verify-result'); await R.wait(2400);

    await R.caption('dns-production: someone with database access appended a forged version and made it current');
    await R.reveal('.tfb-ws', 'center');
    await ws('dns-production');
    await R.click(tab('Versions'), { after: 1400 });
    await R.caption('It copies a genuine signature, but it does not verify: its chain hash and signature cover other content');
    await R.moveTo(page.locator('#tfb-ws-body tbody tr').first().locator('td').nth(5)); await R.wait(3400);

    await R.caption('Terraform is never given it: the read is refused (500) and recorded in the audit log');
    await R.nav('audit-log', 1200);
    await R.type('#audit-filter-action', 'TFSTATE_INTEGRITY_FAILURE', 25);
    await R.click('#audit-log-section button:has-text("Refresh")', { after: 1500 });
    await R.click(page.locator('#audit-log-list tr:has-text("TFSTATE_INTEGRITY_FAILURE")').first(), { after: 3200 });
    await R.closeModal();

    await R.caption('To recover, an admin makes the newest good version live again');
    await R.nav('tfbackend', 1300);
    await ws('dns-production');
    await R.click(tab('Versions'), { after: 1200 });
    await R.click(page.locator('#tfb-ws-body button:has-text("Make live")').first(), { after: 900 });
    await R.reveal('#tfb-version-detail', 'center');
    await R.click('#tfb-version-detail button:has-text("Roll back")', { after: 1800 });
    await R.caption('A new signed version on top; the forged one stays in history as evidence');
    await R.reveal('#tfb-ws-body', 'start');
    await R.moveTo(page.locator('#tfb-ws-body tbody tr').first().locator('td').nth(5)); await R.wait(1800);
    await R.moveTo(page.locator('#tfb-ws-body tbody tr').nth(1).locator('td').nth(5)); await R.wait(2400);
    await R.caption('Verification keeps reporting it, so the incident is never hidden');
    await R.click(tab('Overview'), { after: 1000 });
    await R.click('button:has-text("Verify ledger")', { after: 1400 });
    await R.moveTo('#tfb-verify-result'); await R.wait(3000);
  },
};

function encode(frames, clip) {
  if (frames.length < 2) throw new Error('no frames captured');
  const dir = path.join(__dirname, `.frames-${clip}`);
  const list = path.join(dir, 'list.txt');
  let s = '';
  for (let i = 0; i < frames.length; i++) {
    const d = i + 1 < frames.length ? Math.max(0.001, frames[i + 1].t - frames[i].t) : 1.0;
    s += `file '${frames[i].file}'\nduration ${d.toFixed(4)}\n`;
  }
  s += `file '${frames[frames.length - 1].file}'\n`;
  fs.writeFileSync(list, s);
  const gif = path.join(OUT, `${clip}.gif`);
  execFileSync('ffmpeg', ['-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', list, '-vf',
    `fps=${GIF_FPS},scale=${GIF_WIDTH}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=192:stats_mode=diff[p];` +
    '[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle', gif], { stdio: 'inherit' });
  if (VIDEO_CLIPS.includes(clip)) {
    fs.mkdirSync(VIDEO_OUT, { recursive: true });
    execFileSync('ffmpeg', ['-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', list, '-vf',
      'fps=25,scale=1280:-2:flags=lanczos', '-c:v', 'libx264', '-preset', 'slow', '-crf', '26',
      '-pix_fmt', 'yuv420p', '-movflags', '+faststart', '-an', path.join(VIDEO_OUT, `${clip}.mp4`)], { stdio: 'inherit' });
  }
  fs.rmSync(dir, { recursive: true, force: true });
  return gif;
}

async function record(clip) {
  const R = await setup(clip);
  try { await CLIPS[clip](R); }
  catch (e) {
    await R.page.screenshot({ path: path.join(__dirname, `${clip}-error.png`) }).catch(() => {});
    await R.browser.close().catch(() => {});
    throw e;
  }
  await R.caption('');
  const frames = await R.stop();
  const gif = encode(frames, clip);
  const kb = Math.round(fs.statSync(gif).size / 1024);
  console.log(`${clip}: ${(frames.at(-1).t - frames[0].t).toFixed(1)} s, ${kb} KiB -> ${path.relative(ROOT, gif)}`);
}

(async () => {
  let clips = process.argv.slice(2);
  if (!clips.length || clips[0] === 'list') { console.log(Object.keys(CLIPS).join('\n')); return; }
  if (clips[0] === 'all') clips = Object.keys(CLIPS);
  for (const c of clips) if (!CLIPS[c]) throw new Error(`unknown clip ${c}`);
  fs.mkdirSync(OUT, { recursive: true });
  let failed = 0;
  for (const c of clips) {
    try { await record(c); } catch (e) { failed++; console.error(`${c}: FAILED: ${e.message.split('\n')[0]}`); }
  }
  process.exit(failed ? 1 : 0);
})();
