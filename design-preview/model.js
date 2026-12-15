/* Fictional, deterministic data only. No filesystem, network or persistence. */
(function (root) {
  'use strict';
  const sessions = Object.freeze([
    { id: 'canopy-3', title: 'Fix sign-in redirect', project: 'canopy', agent: 'Codex', model: 'Configured Codex model', host: 'This Mac', live: true, attached: false, age: '2m', order: 1, lastTurnAt: Date.parse('2026-11-21T19:55:00Z') / 1000, branch: 'fix/sign-in-redirect', pr: '#42 · Open', activity: 'Added a regression test for the redirect after sign-in. Checking the session cookie path next.', folder: '~/Projects/canopy', time: 'Last activity 2 minutes ago', slot: 3 },
    { id: 'canopy-7', title: 'Polish the settings page', project: 'canopy', agent: 'Claude Code', model: 'Configured Claude model', host: 'This Mac', live: true, attached: true, age: '8m', order: 2, branch: 'ui/settings', pr: '#43 · Draft', activity: 'Updated the settings layout. Reviewing keyboard focus and the compact screen layout.', folder: '~/Projects/canopy', time: 'Last activity 8 minutes ago', slot: 7 },
    { id: 'folio-2', title: 'Speed up image processing', project: 'folio', agent: 'Codex', model: 'Not reported', host: 'Build Mac', live: true, attached: false, age: '12m', order: 3, lastTurnAt: Date.parse('2026-11-21T19:12:00Z') / 1000, branch: 'perf/images', pr: null, activity: 'The batch processor now reuses its image cache. Running the performance comparison on the build host.', folder: null, time: 'Last activity 12 minutes ago', slot: 2 },
    { id: 'fieldnotes-4', title: 'Add markdown export', project: 'fieldnotes', agent: 'Claude Code', model: 'Configured Claude model', host: 'This Mac', live: true, attached: false, age: '24m', order: 4, lastTurnAt: Date.parse('2026-11-21T19:33:00Z') / 1000, branch: 'feat/export', pr: '#18 · Open', activity: 'Export now preserves headings and lists. Checking filenames and empty notebooks.', folder: '~/Projects/fieldnotes', time: 'Last activity 24 minutes ago', slot: 4 },
    { id: 'canopy-1', title: 'Make auth errors clearer', project: 'canopy', agent: 'Codex', model: 'Saved model metadata', host: 'This Mac', live: false, attached: false, age: '1d', order: 5, branch: 'fix/auth-errors', pr: '#39 · Merged', activity: 'The error messages and tests are updated. This conversation is saved and can be resumed.', folder: '~/Projects/canopy', time: 'Saved yesterday', slot: 1 },
    { id: 'folio-5', title: 'Explore gallery navigation', project: 'folio', agent: 'Claude Code', model: 'Not reported', host: 'This Mac', live: false, attached: false, age: '2d', order: 6, branch: 'design/gallery', pr: null, activity: 'Compared three navigation approaches. Continue with a compact sidebar and keyboard shortcuts.', folder: null, time: 'Saved 2 days ago · workspace needs recovery', slot: 5 }
  ].map(Object.freeze));
  const views = Object.freeze(['website', 'desktop', 'integrations', 'icons', 'hangar', 'readme']);
  function initial() {
    return { view: 'website', icon: 'fox-31', theme: 'dark', scenario: 'normal', project: 'all', tab: 'all', query: '', host: 'all', agent: 'all', selected: 'canopy-3', filters: false, menuOpen: false, appClosed: false, websiteMobile: false, hangar: 'rnnr', client: 'codex', integrationScenario: 'normal', chat: null, connections: { codex: { installed: false, checked: false, enabled: true }, claude: { installed: false, checked: false, enabled: true } } };
  }
  function visible(state) {
    if (['empty', 'loading', 'missing'].includes(state.scenario)) return [];
    const q = state.query.trim().toLocaleLowerCase();
    return sessions.filter(s => (state.project === 'all' || s.project === state.project)
      && (state.tab === 'all' || (state.tab === 'live' ? s.live : !s.live))
      && (state.host === 'all' || s.host === state.host)
      && (state.agent === 'all' || s.agent === state.agent)
      && (!q || [s.title, s.project, s.agent, s.host, s.branch, s.id].join(' ').toLocaleLowerCase().includes(q)));
  }
  function selected(state) { const rows = visible(state); return rows.find(s => s.id === state.selected) || rows[0] || null; }
  function command(session) { return `rn session ${session.live ? 'open' : 'resume'} ${session.project} ${session.slot}${session.host === 'Build Mac' ? ' --host build' : ''}`; }
  function canOpen(state, session) { return !!session && !['loading', 'missing'].includes(state.scenario) && !(state.scenario === 'offline' && session.host !== 'This Mac'); }
  function connectionState(state) {
    const c = state.connections[state.client];
    if (!c.installed) return 'Not installed';
    if (!c.enabled) return 'Disabled';
    if (!c.checked) return 'Installed · not checked';
    if (state.integrationScenario === 'mismatch') return 'Backend mismatch';
    if (state.integrationScenario === 'missing') return 'Backend missing';
    if (state.integrationScenario === 'offline') return 'Ready · one host unavailable';
    return 'Ready';
  }
  const api = Object.freeze({ sessions, views, initial, visible, selected, command, canOpen, connectionState });
  root.RnnrModel = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(globalThis);
