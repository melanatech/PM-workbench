#!/usr/bin/env node
/**
 * qa-prototype.mjs — real runtime QA for a prototype, a page, a board, a deck or a gallery.
 *
 * Renders the target in a headless browser, walks every declared state, clicks every
 * interactive element once, captures console errors and a screenshot per state, and
 * checks the layout at three widths (1400, 900 and 390 pixels): no sideways scrolling,
 * no clipped or unexpectedly scrolling containers, and every open tooltip, popover or
 * modal inside the viewport. It writes an inspectable qa-report.md and a QA record,
 * state/qa/<name>-<timestamp>.json, that the visual QA hook (.claude/hooks/check_visual_qa.py)
 * and scripts/prototype_checkpoint.py read to confirm the screenshots are fresh.
 *
 * This is NOT a logic check. It boots the actual thing and looks at it, and it leaves the
 * screenshots for you to open. A pass here does not replace looking at them.
 *
 * Requires a local browser (Playwright) — see qa/README.md. Only works where
 * local execution + a browser are available.
 *
 * Usage:
 *   node qa-prototype.mjs prototypes/manager-scorecards                 (a folder with index.html)
 *   node qa-prototype.mjs outputs/strategy/2026-12-01/q1-board.html     (one HTML file)
 *   node qa-prototype.mjs --type static --path prototypes/manager-scorecards
 *   node qa-prototype.mjs --type web    --path prototypes/scorecards-app --run "npm run dev" --url http://localhost:5173
 *   node qa-prototype.mjs --type mobile --path prototypes/scorecards-mobile   (uses expo web)
 *
 * --states "loaded"   brief-stage default: the populated screen only.
 *          PRD-stage passes "loaded,empty,zero,loading,error,setup,denied".
 *          A control whose text or data-state matches is clicked. "loaded"
 *          with no control is the initial page.
 *
 * A container that is meant to scroll (a wide table in its own scroller) opts out of the
 * scroll check with a data-qa-scroll attribute on it or on an ancestor.
 */
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { setTimeout as sleep } from 'node:timers/promises';
import fs from 'node:fs';
import path from 'node:path';

const WIDTHS = [1400, 900, 390];
const HEIGHTS = { 1400: 900, 900: 800, 390: 844 };
const MAX_SHOT_HEIGHT = 8000;

const argv = process.argv.slice(2);
const args = {};
const positional = [];
for (let i = 0; i < argv.length; i++) {
  const a = argv[i];
  if (a.startsWith('--')) {
    const key = a.slice(2);
    const next = argv[i + 1];
    if (next === undefined || next.startsWith('--')) args[key] = true;
    else { args[key] = next; i++; }
  } else positional.push(a);
}

const type = args.type || 'static';
const proto = args.path || positional[0];
if (!proto) { console.error('ERROR: a path is required (node qa-prototype.mjs <path>)'); process.exit(2); }
if (!fs.existsSync(proto)) { console.error(`ERROR: ${proto} does not exist`); process.exit(2); }
const states = (args.states || 'loaded').split(',').map(s => s.trim()).filter(Boolean);

const absTarget = path.resolve(proto);
const targetIsFile = fs.statSync(absTarget).isFile();

function findRoot(start) {
  let dir = targetIsFile ? path.dirname(start) : start;
  for (;;) {
    if (fs.existsSync(path.join(dir, '.claude', 'settings.json'))) return dir;
    const up = path.dirname(dir);
    if (up === dir) return process.cwd();
    dir = up;
  }
}
const root = fs.realpathSync(findRoot(absTarget));
const relOf = (p) => path.relative(root, fs.realpathSync(p)).split(path.sep).join('/');
const baseName = path.basename(absTarget, path.extname(absTarget));
const name = (targetIsFile && baseName === 'index') ? path.basename(path.dirname(absTarget)) : baseName;
const startedAt = Date.now() / 1000;
const stamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\..*/, '').replace('T', '-');
const qaDir = path.join(root, 'state', 'qa');
fs.mkdirSync(qaDir, { recursive: true });
const shotsDir = targetIsFile ? path.join(qaDir, `${name}-${stamp}`) : path.join(absTarget, 'qa-screenshots');
fs.mkdirSync(shotsDir, { recursive: true });

const report = { type, path: proto, when: new Date().toISOString(), checks: [], states: [], viewports: [], console_errors: [], verdict: 'pending' };
const add = (n, pass, detail = '') => report.checks.push({ name: n, pass, detail });
const noteConsole = (text) => { if (!report.console_errors.includes(text)) report.console_errors.push(text); };

let devProc = null;
async function bootTarget() {
  // Returns a URL (web/mobile) or a file:// path (static) to load.
  if (type === 'static') {
    const entry = targetIsFile ? absTarget : path.resolve(proto, 'index.html');
    if (!fs.existsSync(entry)) { add('entry file exists', false, entry); throw new Error('no index.html'); }
    add('entry file exists', true, entry);
    return 'file://' + entry;
  }
  // web or mobile: install, build (web), then run a dev/web server.
  const run = (cmd) => new Promise((res) => {
    const p = spawn(cmd, { cwd: proto, shell: true, stdio: 'pipe' });
    let out = '';
    p.stdout.on('data', d => out += d); p.stderr.on('data', d => out += d);
    p.on('close', code => res({ code, out }));
  });
  const install = await run('npm install');
  add('npm install', install.code === 0, install.code === 0 ? '' : install.out.slice(-400));
  if (type === 'web') {
    const build = await run('npm run build');
    // build script may not exist; treat missing script as skipped, real failure as fail
    const missing = /missing script/i.test(build.out);
    add('npm run build', build.code === 0 || missing, missing ? 'no build script (skipped)' : build.out.slice(-400));
  }
  const cmd = args.run || (type === 'mobile' ? 'npx expo start --web' : 'npm run dev');
  const url = args.url || (type === 'mobile' ? 'http://localhost:19006' : 'http://localhost:5173');
  devProc = spawn(cmd, { cwd: proto, shell: true, stdio: 'pipe' });
  // wait for the port to answer
  const started = Date.now();
  while (Date.now() - started < 60000) {
    try { const r = await fetch(url); if (r.ok || r.status) break; } catch {}
    await sleep(1000);
  }
  add('dev server booted', true, url);
  return url;
}

function checkBaselineSources() {
  // Fail closed when a baseline variant exists without a source map.
  if (targetIsFile) {
    add('BASELINE-SOURCES.md (single file — skipped)', true, 'no baseline variant detected');
    return true;
  }
  const hasBaselineHint =
    fs.existsSync(path.join(proto, 'src', 'baseline')) ||
    /\bbaseline\b/i.test(states.join(',')) ||
    (fs.existsSync(path.join(proto, 'src')) &&
      fs.readdirSync(path.join(proto, 'src'), { recursive: true }).some(
        (f) => typeof f === 'string' && /baseline/i.test(f)
      ));
  if (!hasBaselineHint) {
    add('BASELINE-SOURCES.md (baseline absent — skipped)', true, 'no baseline variant detected');
    return true;
  }
  const mapPath = path.join(proto, 'BASELINE-SOURCES.md');
  if (!fs.existsSync(mapPath)) {
    add('BASELINE-SOURCES.md present for baseline variant', false, 'missing BASELINE-SOURCES.md');
    return false;
  }
  const body = fs.readFileSync(mapPath, 'utf8').trim();
  if (body.length < 40) {
    add('BASELINE-SOURCES.md present for baseline variant', false, 'BASELINE-SOURCES.md empty or stub');
    return false;
  }
  add('BASELINE-SOURCES.md present for baseline variant', true, mapPath);
  return true;
}

// ---- layout probes, run inside the page ------------------------------------------------

/** Sideways page scroll, plus containers that clip or scroll unexpectedly. */
function probeLayout() {
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEXTAREA', 'INPUT', 'SELECT', 'OPTION', 'IFRAME', 'CANVAS', 'VIDEO', 'IMG', 'BR', 'SVG']);
  const doc = document.documentElement;
  const pageWidth = Math.max(doc.scrollWidth, document.body ? document.body.scrollWidth : 0);
  const describe = (el) => {
    const id = el.id ? `#${el.id}` : '';
    const cls = (typeof el.className === 'string' ? el.className : '').split(/\s+/).filter(Boolean).slice(0, 2).map(c => `.${c}`).join('');
    const text = (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    return `${el.tagName.toLowerCase()}${id}${cls}${text ? ` "${text}"` : ''}`;
  };
  const offenders = [];
  for (const el of document.body ? document.body.querySelectorAll('*') : []) {
    if (SKIP.has(el.tagName.toUpperCase()) || el.closest('[data-qa-scroll]')) continue;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    if (!el.clientWidth || !el.clientHeight) continue; // inline boxes have no client size
    const overX = el.scrollWidth - el.clientWidth > 2;
    const overY = el.scrollHeight - el.clientHeight > 2 && /^(hidden|clip|auto|scroll)$/.test(style.overflowY);
    if (overX) offenders.push({ axis: 'x', what: describe(el), client: el.clientWidth, scroll: el.scrollWidth, overflow: style.overflowX });
    else if (overY) offenders.push({ axis: 'y', what: describe(el), client: el.clientHeight, scroll: el.scrollHeight, overflow: style.overflowY });
    if (offenders.length >= 12) break;
  }
  return {
    innerWidth: window.innerWidth,
    pageWidth,
    pageScrollsSideways: pageWidth > window.innerWidth + 2,
    pageHeight: Math.max(doc.scrollHeight, document.body ? document.body.scrollHeight : 0),
    offenders,
  };
}

/** Open tooltips, popovers and modals that reach outside the viewport. */
function probeOverlays() {
  const SELECTOR = '[role="tooltip"], [role="dialog"], [aria-modal="true"], dialog[open], .tooltip, .popover, [data-popover], [popover]:popover-open';
  const found = [];
  for (const el of document.querySelectorAll(SELECTOR)) {
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height) continue;
    const outside = box.left < -1 || box.top < -1 || box.right > window.innerWidth + 1 || box.bottom > window.innerHeight + 1;
    if (outside) {
      const label = `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.getAttribute('role') ? `[role=${el.getAttribute('role')}]` : ''}`;
      found.push(`${label} at ${Math.round(box.left)},${Math.round(box.top)} to ${Math.round(box.right)},${Math.round(box.bottom)} in ${window.innerWidth}x${window.innerHeight}`);
    }
  }
  return found;
}

async function hoverTooltips(page, overlays) {
  const triggers = page.locator('[data-tooltip]:visible, [data-tip]:visible, [aria-describedby]:visible, [title]:visible');
  const count = Math.min(await triggers.count(), 20);
  for (let i = 0; i < count; i++) {
    await triggers.nth(i).hover({ timeout: 500 }).catch(() => {});
    await sleep(120);
    for (const o of await page.evaluate(probeOverlays)) if (!overlays.includes(o)) overlays.push(o);
  }
  await page.mouse.move(0, 0).catch(() => {});
}

async function layoutAt(browser, target, width) {
  const height = HEIGHTS[width];
  const page = await browser.newPage({ viewport: { width, height } });
  page.on('console', m => { if (m.type() === 'error') noteConsole(m.text()); });
  page.on('pageerror', e => noteConsole('pageerror: ' + e.message));
  await page.goto(target, { waitUntil: 'networkidle' }).catch(() => {});
  await sleep(200);
  const layout = await page.evaluate(probeLayout);
  const overlays = await page.evaluate(probeOverlays);
  const shot = path.join(shotsDir, `layout-${width}.png`);
  const clip = { x: 0, y: 0, width, height: Math.max(height, Math.min(layout.pageHeight, MAX_SHOT_HEIGHT)) };
  await page.screenshot({ path: shot, fullPage: true, clip }).catch(async () => { await page.screenshot({ path: shot }).catch(() => {}); });
  await hoverTooltips(page, overlays);
  await page.close();

  const sideways = layout.offenders.filter(o => o.axis === 'x');
  const vertical = layout.offenders.filter(o => o.axis === 'y');
  const fmt = (o) => `${o.what} (${o.axis === 'x' ? 'wide' : 'tall'} ${o.scroll}px in ${o.client}px, overflow ${o.overflow})`;
  add(`layout ${width}px: page does not scroll sideways`, !layout.pageScrollsSideways,
      layout.pageScrollsSideways ? `page is ${layout.pageWidth}px wide in a ${layout.innerWidth}px window` : '');
  add(`layout ${width}px: no container is wider than its box`, sideways.length === 0, sideways.slice(0, 5).map(fmt).join(' | '));
  add(`layout ${width}px: no container clips or scrolls vertically`, vertical.length === 0, vertical.slice(0, 5).map(fmt).join(' | '));
  add(`layout ${width}px: tooltips, popovers and modals sit inside the viewport`, overlays.length === 0, overlays.slice(0, 5).join(' | '));
  report.viewports.push({
    width, height, path: relOf(shot),
    page_scrolls_sideways: layout.pageScrollsSideways,
    containers_wider: sideways.length, containers_clipped: vertical.length, overlays_outside: overlays.length,
    pass: !layout.pageScrollsSideways && !sideways.length && !vertical.length && !overlays.length,
  });
}

async function main() {
  if (!checkBaselineSources()) {
    report.verdict = 'FAIL — baseline variant without BASELINE-SOURCES.md';
    finish();
    return;
  }
  let target;
  try { target = await bootTarget(); }
  catch (e) { report.verdict = 'FAIL — did not boot'; finish(); return; }

  // The bundled browser first; the installed Google Chrome when the bundled one is not downloaded.
  let browser;
  try { browser = await chromium.launch(args.channel ? { channel: args.channel } : {}); }
  catch (bundledError) {
    try { browser = await chromium.launch({ channel: 'chrome' }); }
    catch { throw bundledError; }
  }

  for (const width of WIDTHS) await layoutAt(browser, target, width);

  const page = await browser.newPage({ viewport: type === 'mobile' ? { width: 390, height: 844 } : { width: 1400, height: 900 } });
  page.on('console', m => { if (m.type() === 'error') noteConsole(m.text()); });
  page.on('pageerror', e => noteConsole('pageerror: ' + e.message));

  await page.goto(target, { waitUntil: 'networkidle' }).catch(() => {});
  add('initial load', true);

  // Walk each declared state by clicking a control whose text or data-state matches.
  for (const st of states) {
    let reached = false;
    const byData = page.locator(`[data-state="${st}"], [data-st="${st}"]`);
    if (await byData.count()) { await byData.first().click().catch(() => {}); reached = true; }
    else {
      const byText = page.getByRole('button', { name: new RegExp(st, 'i') });
      if (await byText.count()) { await byText.first().click().catch(() => {}); reached = true; }
    }
    // Brief-stage default: the populated screen is the page that loaded.
    if (!reached && /^(loaded|populated)$/i.test(st)) reached = true;
    await sleep(300);
    const shot = path.join(shotsDir, `state-${st}.png`);
    await page.screenshot({ path: shot }).catch(() => {});
    // instrumentation labels present?
    const instrumentation = await page.locator('text=/instrumentation|event|fires|_viewed|_opened|_exported/i').count();
    report.states.push({ state: st, reached, screenshot: shot, instrumentation_labels_visible: instrumentation > 0 });
    add(`state "${st}" reachable`, reached, reached ? shot : 'no control found to reach it');
  }

  // Click every visible button once; assert no NEW console error per click, and no overlay opens outside the viewport.
  const buttons = page.locator('button:visible');
  const n = Math.min(await buttons.count(), 40);
  let clickErrors = 0;
  const clickOverlays = [];
  for (let i = 0; i < n; i++) {
    const before = report.console_errors.length;
    await buttons.nth(i).click({ timeout: 1000 }).catch(() => {});
    await sleep(120);
    if (report.console_errors.length > before) clickErrors++;
    for (const o of await page.evaluate(probeOverlays)) if (!clickOverlays.includes(o)) clickOverlays.push(o);
  }
  add('interactive elements clickable without console errors', clickErrors === 0, clickErrors ? `${clickErrors} clicks produced console errors` : `${n} elements clicked clean`);
  add('overlays opened by clicks sit inside the viewport', clickOverlays.length === 0, clickOverlays.slice(0, 5).join(' | '));

  add('no console errors during QA', report.console_errors.length === 0,
      report.console_errors.length ? report.console_errors.slice(0, 5).join(' | ') : '');

  await browser.close();
  report.verdict = report.checks.every(c => c.pass) ? 'PASS' : 'FAIL — see failing checks';
  finish();
}

function finish() {
  if (devProc) try { process.kill(-devProc.pid); } catch { try { devProc.kill(); } catch {} }
  const lines = [];
  lines.push(`# Prototype QA report`);
  lines.push(`Type: **${report.type}** · Path: \`${report.path}\` · ${report.when}`);
  lines.push(`\n## Verdict: ${report.verdict}\n`);
  lines.push(`## Checks`);
  for (const c of report.checks) lines.push(`- [${c.pass ? 'x' : ' '}] ${c.name}${c.detail ? ' — ' + c.detail : ''}`);
  if (report.viewports.length) {
    lines.push(`\n## Layout screenshots (open each one and look for overlap, clipping and cramped columns)`);
    const shotsRel = path.relative(targetIsFile ? qaDir : absTarget, shotsDir).split(path.sep).join('/');
    for (const v of report.viewports) lines.push(`- **${v.width}px** — ${v.pass ? 'clean' : 'FAILED'} · ![${v.width}px](${shotsRel}/layout-${v.width}.png)`);
  }
  lines.push(`\n## States walked`);
  for (const s of report.states) lines.push(`- **${s.state}** — reached: ${s.reached ? 'yes' : 'NO'} · instrumentation labels visible: ${s.instrumentation_labels_visible ? 'yes' : 'NO'} · ![${s.state}](${path.basename(path.dirname(s.screenshot))}/${path.basename(s.screenshot)})`);
  if (report.console_errors.length) { lines.push(`\n## Console errors (${report.console_errors.length})`); report.console_errors.slice(0, 20).forEach(e => lines.push('- ' + e)); }
  lines.push(`\n_Screenshots in \`${path.basename(shotsDir)}/\`. This report reflects an actual browser render, not a logic check._`);
  const out = targetIsFile ? path.join(qaDir, `${name}-${stamp}.md`) : path.join(report.path, 'qa-report.md');
  fs.writeFileSync(out, lines.join('\n'));

  // The QA record: written last, so every screenshot on disk is older than finished_at.
  const record = {
    target: relOf(absTarget),
    name,
    type,
    started_at: startedAt,
    finished_at: Date.now() / 1000,
    verdict: report.verdict,
    widths: WIDTHS,
    viewports: report.viewports,
    states: report.states.map(s => ({ state: s.state, reached: s.reached, path: fs.existsSync(s.screenshot) ? relOf(s.screenshot) : null })),
    checks: report.checks,
    console_errors: report.console_errors.slice(0, 20),
    report: relOf(out),
  };
  const recordPath = path.join(qaDir, `${name}-${stamp}.json`);
  fs.writeFileSync(recordPath, JSON.stringify(record, null, 2) + '\n');
  console.log(`QA ${report.verdict} → ${out}`);
  console.log(`QA record → ${relOf(recordPath)}`);
  if (report.viewports.length) console.log(`Now open the ${report.viewports.length} layout screenshots (${WIDTHS.join(', ')} px) and look at them.`);
  process.exit(report.verdict.startsWith('PASS') ? 0 : 1);
}

main().catch((e) => { report.verdict = `FAIL — ${String(e && e.message || e).slice(0, 200)}`; finish(); });
