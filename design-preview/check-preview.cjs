'use strict';
// Pure prototype checks: no agent, shell, browser, network, or user state.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const M = require('./model.js');
let checks = 0;
function check(name, fn) { fn(); checks++; console.log(`PASS ${name}`); }
check('scripts parse', () => {
  for (const file of ['model.js', 'app.js']) new vm.Script(fs.readFileSync(path.join(__dirname, file), 'utf8'), { filename: file });
});
check('filtering selects only matching sessions', () => {
  const s = M.initial(); s.query = 'SIGN-IN';
  assert.deepEqual(M.visible(s).map(x => x.id), ['canopy-3']);
  s.query = ''; s.tab = 'saved'; s.project = 'canopy';
  assert.equal(M.selected(s).id, 'canopy-1');
  s.agent = 'Claude Code'; assert.equal(M.selected(s), null);
  s.tab = 'all'; s.project = 'all'; s.agent = 'Codex'; s.host = 'Build Mac';
  assert.deepEqual(M.visible(s).map(x => x.id), ['folio-2']);
  s.query = '<img src=x onerror=alert(1)>'; assert.equal(M.visible(s).length, 0);
});
check('unavailable host leaves local sessions usable', () => {
  const s = M.initial(); s.scenario = 'offline';
  assert.equal(M.canOpen(s, M.sessions[0]), true);
  assert.equal(M.canOpen(s, M.sessions[2]), false);
  assert.equal(M.visible(s).length, 6); // cached remote result remains visible
});
check('missing, loading and empty states do not invent sessions', () => {
  for (const scenario of ['missing', 'loading', 'empty']) {
    const s = M.initial(); s.scenario = scenario;
    assert.equal(M.visible(s).length, 0); assert.equal(M.selected(s), null);
  }
});
check('live and saved handoffs use distinct commands', () => {
  assert.equal(M.command(M.sessions[0]), 'rn session open canopy 3');
  assert.equal(M.command(M.sessions[4]), 'rn session resume canopy 1');
  assert.equal(M.command(M.sessions[2]), 'rn session open folio 2 --host build');
});
check('plugins require installation, enablement and verification per client', () => {
  const s = M.initial(); const c = s.connections.codex;
  assert.equal(M.connectionState(s), 'Not installed');
  c.installed = true; assert.equal(M.connectionState(s), 'Installed · not checked');
  c.enabled = false; assert.equal(M.connectionState(s), 'Disabled');
  c.enabled = true; c.checked = true; assert.equal(M.connectionState(s), 'Ready');
  s.integrationScenario = 'mismatch'; assert.equal(M.connectionState(s), 'Backend mismatch');
  s.integrationScenario = 'offline'; assert.equal(M.connectionState(s), 'Ready · one host unavailable');
  s.client = 'claude'; assert.equal(M.connectionState(s), 'Not installed');
});
check('reset creates fresh state and sample data cannot mutate', () => {
  const a = M.initial(), b = M.initial(); a.connections.codex.installed = true;
  assert.equal(b.connections.codex.installed, false);
  assert.throws(() => { M.sessions[0].title = 'changed'; }, TypeError);
});
check('preview assets and draft documentation links exist', () => {
  const html = fs.readFileSync(path.join(__dirname, 'index.html'), 'utf8');
  for (const [,ref] of html.matchAll(/(?:src|href)="([^"#]+)"/g)) {
    assert(fs.existsSync(path.resolve(__dirname, ref)), `missing ${ref}`);
  }
  const draft = fs.readFileSync(path.join(__dirname, 'README-draft.md'), 'utf8');
  assert(draft.split('\n').length <= 150);
  for (const [,ref] of draft.matchAll(/\]\((\.\.\/[^)]+)\)/g)) assert(fs.existsSync(path.resolve(__dirname, ref)), ref);
});
console.log(`${checks} prototype checks passed`);
