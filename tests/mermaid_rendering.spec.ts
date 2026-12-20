import { test, expect, Page } from '@playwright/test';
import * as fs from 'fs';
import * as path from 'path';

/*
 * The policy and facts graphs, drawn with the Mermaid build web/index.html loads
 * (pinned by its SRI hash) and the settings it initialises it with
 * (securityLevel 'antiscript'). Needs no running app: the page is served from
 * this checkout, only Mermaid comes from the CDN, as in the app. Run alone with
 *
 *   PLAYWRIGHT_NO_WEBSERVER=1 npx playwright test tests/mermaid_rendering.spec.ts
 */

const ROOT = path.join(__dirname, '..');
const ORIGIN = 'http://diffplane.test';
const INDEX = fs.readFileSync(path.join(ROOT, 'web', 'index.html'), 'utf8');
const MERMAID_TAG = INDEX.match(/<script[^>]*mermaid[^>]*><\/script>/s)![0];
const MERMAID_INIT = INDEX.match(/window\.mermaid\.initialize\(\{[^}]*\}\);/)![0];
const POLICIES = fs.readdirSync(path.join(ROOT, 'policies')).filter(f => f.endsWith('.rego')).sort();
const FACTS_GRAPH = fs.readFileSync(path.join(ROOT, 'tests', 'fixtures', 'mermaid', 'facts_change_graph.mmd'), 'utf8');

// Every ```mermaid block in the Markdown docs (GitHub draws them; a syntax error shows
// as an error box there).
function markdownFiles(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(e => {
    const full = path.join(dir, e.name);
    if (e.isDirectory()) return ['node_modules', '.git', 'test-results', 'playwright-report'].includes(e.name) ? [] : markdownFiles(full);
    return e.name.endsWith('.md') ? [full] : [];
  });
}
const DOC_DIAGRAMS = markdownFiles(ROOT).flatMap(file =>
  [...fs.readFileSync(file, 'utf8').matchAll(/^```mermaid\n([\s\S]*?)^```/gm)]
    .map((m, i) => ({ name: `${path.relative(ROOT, file)} #${i + 1}`, source: m[1] })));

async function open(page: Page, mermaidTag = MERMAID_TAG) {
  const html = `<!DOCTYPE html><html><head><meta charset="utf-8">${mermaidTag}` +
    `<script src="/app.js"></script></head><body><div id="stage"></div></body></html>`;
  await page.route(`${ORIGIN}/**`, route => {
    const { pathname } = new URL(route.request().url());
    if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
    if (pathname === '/app.js') {
      return route.fulfill({ contentType: 'application/javascript', path: path.join(ROOT, 'web', 'app.js') });
    }
    return route.fulfill({ status: 404, body: '' });
  });
  await page.goto(`${ORIGIN}/`);
}

type Drawn = { nodes: number; actors: number; lineBreaks: number; bold: number; scripts: number; handlers: number; syntaxError: boolean };

async function draw(page: Page, source: string): Promise<Drawn> {
  return page.evaluate(async (src) => {
    const w = window as any;
    const { svg } = await w.mermaid.render(`g${Math.random().toString(36).slice(2)}`, src);
    const div = document.createElement('div');
    div.innerHTML = svg;
    document.getElementById('stage')!.appendChild(div);
    await new Promise(r => setTimeout(r, 100));
    return {
      nodes: div.querySelectorAll('g.node').length,
      actors: div.querySelectorAll('.actor').length,
      lineBreaks: div.querySelectorAll('br').length,
      bold: div.querySelectorAll('b').length,
      scripts: div.querySelectorAll('script').length,
      handlers: div.querySelectorAll('[onerror], [onload], [onclick]').length,
      syntaxError: /Syntax error/.test(svg),
    };
  }, source);
}

test.describe('Mermaid graphs', () => {
  test('the pinned build loads and draws every policy and a facts graph', async ({ page }) => {
    await open(page);
    expect(await page.evaluate(() => typeof (window as any).mermaid)).toBe('object');
    await page.evaluate(MERMAID_INIT);

    for (const name of POLICIES) {
      const source = fs.readFileSync(path.join(ROOT, 'policies', name), 'utf8');
      const graph = await page.evaluate((src) => {
        const w = window as any;
        const parsed = w.parseRego(src);
        return parsed.rules.length || Object.keys(parsed.defaults).length ? w.regoToMermaid(parsed) : null;
      }, source);
      if (graph === null) continue;
      const drawn = await draw(page, graph);
      expect(drawn.syntaxError, name).toBe(false);
      expect(drawn.nodes, name).toBeGreaterThan(1);
      expect(drawn.lineBreaks, name).toBeGreaterThan(0);  // labels keep their <br/> under antiscript
    }

    const facts = await draw(page, FACTS_GRAPH);
    expect(facts.syntaxError).toBe(false);
    expect(facts.nodes).toBe(7);
    expect(facts.bold).toBeGreaterThan(0);
    expect(facts.scripts).toBe(0);
  });

  test('markup in a label is drawn, scripts in it are not run', async ({ page }) => {
    await open(page);
    await page.evaluate(MERMAID_INIT);
    const drawn = await draw(page, 'flowchart LR\n  a["x<br/><b>y</b><script>window.PWNED=1<\/script>' +
      '<img src=x onerror=window.PWNED=2>"] --> b');
    expect(drawn.lineBreaks).toBe(1);
    expect(drawn.bold).toBe(1);
    expect(drawn.scripts).toBe(0);
    expect(drawn.handlers).toBe(0);
    expect(await page.evaluate(() => (window as any).PWNED ?? null)).toBeNull();
  });

  test('every diagram in the docs draws', async ({ page }) => {
    expect(DOC_DIAGRAMS.length).toBeGreaterThan(0);
    await open(page);
    await page.evaluate(MERMAID_INIT);
    for (const { name, source } of DOC_DIAGRAMS) {
      const drawn = await draw(page, source).catch(e => ({ error: String(e) }));
      expect(drawn, name).not.toHaveProperty('error');
      expect((drawn as Drawn).syntaxError, name).toBe(false);
      expect((drawn as Drawn).nodes + (drawn as any).actors, name).toBeGreaterThan(0);
    }
  });

  test('a build that does not match the pinned hash is not run', async ({ page }) => {
    await open(page, MERMAID_TAG.replace(/sha384-[A-Za-z0-9+/=]+/, `sha384-${'A'.repeat(64)}`));
    expect(await page.evaluate(() => typeof (window as any).mermaid)).toBe('undefined');
  });
});
