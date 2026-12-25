'use strict';

const query = new URLSearchParams(location.search);
const appearance = query.get('appearance');
const compareAppearances = appearance === 'both';
const singleAppearance = appearance === 'light' || appearance === 'dark';
const usesSnapshot = query.get('sessions') === 'current';
const showsMarkerExamples = query.get('sessions') === 'markers';
const choices = [...document.querySelectorAll('.choice')];
const sourceLink = document.querySelector('.session-source-link');

function updateSourceLink() {
  const alternate = new URLSearchParams(query);
  if (usesSnapshot) alternate.set('sessions', 'markers');
  else alternate.set('sessions', 'current');
  sourceLink.href = '?' + alternate;
}

function selectPalette(palette) {
  document.documentElement.dataset.palette = palette;
  for (const choice of choices) {
    choice.setAttribute('aria-pressed', String(choice.dataset.palette === palette));
  }
  query.set('palette', palette);
  history.replaceState(null, '', '?' + query);
  updateSourceLink();
}

const initialPalette = query.get('palette');
const appearanceLink = document.querySelector('.appearance-link');
if (singleAppearance) {
  selectPalette('slate');
  document.title = 'rnnr running sessions';
  document.querySelector('h1').textContent = 'rnnr';
  document.querySelector('main').classList.add('single-review');
  document.querySelector('.palettes').hidden = true;
  const [column, referenceColumn] = document.querySelectorAll('.pane-column');
  referenceColumn.remove();
  column.querySelector('.pane-label').hidden = true;
  column.querySelector('.pane').dataset.appearance = appearance;
  const otherAppearance = appearance === 'dark' ? 'light' : 'dark';
  const alternate = new URLSearchParams(query);
  alternate.set('appearance', otherAppearance);
  appearanceLink.href = '?' + alternate;
  appearanceLink.textContent = otherAppearance === 'light' ? 'Light mode' : 'Dark mode';
} else if (compareAppearances) {
  selectPalette('slate');
  document.title = 'rnnr Midnight Slate light and dark';
  document.querySelector('h1').textContent = 'Midnight Slate';
  document.querySelector('.palettes').hidden = true;
  const referenceQuery = new URLSearchParams(query);
  referenceQuery.delete('appearance');
  appearanceLink.href = '?' + referenceQuery;
  appearanceLink.textContent = 'Compare with Nightr';

  const [darkColumn, referenceColumn] = document.querySelectorAll('.pane-column');
  darkColumn.querySelector('.pane-label').textContent = 'Dark';
  const lightColumn = darkColumn.cloneNode(true);
  lightColumn.querySelector('.pane-label').textContent = 'Light';
  const lightPane = lightColumn.querySelector('.pane');
  lightPane.dataset.appearance = 'light';
  lightPane.setAttribute('aria-labelledby', 'running-light');
  lightPane.querySelector('h3').id = 'running-light';
  referenceColumn.remove();
  darkColumn.before(lightColumn);
} else {
  if (choices.some(choice => choice.dataset.palette === initialPalette)) selectPalette(initialPalette);
  const appearanceQuery = new URLSearchParams(query);
  appearanceQuery.set('palette', 'slate');
  appearanceQuery.set('appearance', 'both');
  appearanceLink.href = '?' + appearanceQuery;
}
for (const choice of choices) {
  choice.addEventListener('click', () => selectPalette(choice.dataset.palette));
}
sourceLink.textContent = usesSnapshot ? 'Marker examples' : 'Sample snapshot';
updateSourceLink();

// Render above the scrollable list so labels near its edges stay readable.
const tooltip = document.querySelector('.pane-tooltip');
let tooltipTarget;

function showTooltip(target) {
  if (target === tooltipTarget) return;
  tooltipTarget = target;
  tooltip.dataset.appearance = target.closest('.pane')?.dataset.appearance || 'dark';
  tooltip.textContent = target.dataset.tooltip;
  tooltip.hidden = false;
  const rect = target.getBoundingClientRect();
  const width = tooltip.offsetWidth;
  const height = tooltip.offsetHeight;
  const above = rect.top - height - 6;
  const left = Math.min(Math.max(8, rect.left + (rect.width - width) / 2), innerWidth - width - 8);
  tooltip.style.left = left + 'px';
  tooltip.style.top = (above >= 8 ? above : rect.bottom + 6) + 'px';
}

function hideTooltip() {
  tooltipTarget = undefined;
  tooltip.hidden = true;
}

document.addEventListener('pointerover', event => {
  if (event.pointerType === 'touch') return;
  const target = event.target.closest('[data-tooltip]');
  if (target) showTooltip(target);
});
document.addEventListener('pointerout', event => {
  if (tooltipTarget?.contains(event.target) && !tooltipTarget.contains(event.relatedTarget)) hideTooltip();
});
document.addEventListener('focusin', event => {
  if (event.target.matches('[data-tooltip]:focus-visible')) showTooltip(event.target);
});
document.addEventListener('focusout', event => {
  if (event.target === tooltipTarget) hideTooltip();
});
document.addEventListener('pointerdown', hideTooltip);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') hideTooltip();
});
window.addEventListener('scroll', hideTooltip, { capture: true, passive: true });
window.addEventListener('resize', hideTooltip);

let previewSessions = [];
let allSessions = [];

function previewAction(action, trigger, selectedSession) {
  const menu = trigger.closest('.terminal-actions');
  const focus = menu?.querySelector('summary') || trigger;
  if (menu) menu.open = false;
  focus.focus({ preventScroll: true });
  const sessions = ['All', 'Open'].includes(action) ? allSessions : previewSessions;
  openRnnrTerminal({ action, sessions, selectedSession });
}

for (const menu of document.querySelectorAll('.pane-disclosure')) {
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.open) {
      event.preventDefault();
      menu.open = false;
      menu.querySelector('summary').focus();
    }
  });
  document.addEventListener('click', event => {
    if (!menu.contains(event.target)) menu.open = false;
  });
}

const sessionLists = document.querySelectorAll('.sessions');
const sessionCounts = document.querySelectorAll('.session-count');
const listMenus = [...document.querySelectorAll('.session-controls')];
const listToggles = [...document.querySelectorAll('.session-controls-toggle')];
const sessionIdOrder = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
let filterText = '';
let sessionSort = 'source';
// Status column in mark_resume(..., unified=True) in the active Open picker.
const openMarks = {
  attached: ['●', 'Attached'],
  unattached: ['○', 'Unattached'],
  lastClosed: ['↶', 'Last closed'],
  progress: ['↻', 'In progress'],
  unknown: ['?', 'Unknown']
};
const paneSessionMarks = Object.values(openMarks);

const markerGroups = {
  Status: Object.fromEntries(paneSessionMarks.map(([glyph, label]) => [label, () => sessionMark(glyph)])),
  PR: Object.fromEntries(Object.entries(rnnrPrMarks).map(([state, [glyph, label]]) =>
    [label, () => pullRequestMark(state, glyph)]))
};

const groups = {
  Agent: ['Codex', 'Claude', 'Cursor', 'Other'],
  Status: Object.keys(markerGroups.Status),
  PR: Object.keys(markerGroups.PR),
  Repo: []
};
const selectedFilters = Object.fromEntries(Object.keys(groups).map(key => [key, new Set()]));
const sessionRepo = session => session.repo || String(session.id || '').match(/^(.+)-\d+$/)?.[1] || 'Unassigned';
const activeCount = () => Object.values(selectedFilters).reduce((total, set) => total + set.size, 0);

function drawFilters(rebuild = false) {
  for (const panel of document.querySelectorAll('.multi-filters')) {
    for (const button of panel.querySelectorAll('[data-filter-key]')) {
      const key = button.dataset.filterKey;
      const selected = selectedFilters[key];
      button.lastElementChild.textContent = selected.size || '';
      const choices = panel.querySelector('[data-choices="' + key + '"]');
      if (rebuild) {
        choices.replaceChildren(...groups[key].map(value => {
          const label = document.createElement('label');
          const input = document.createElement('input');
          input.type = 'checkbox';
          input.value = value;
          label.append(input);
          const marker = markerGroups[key]?.[value]?.();
          if (marker) {
            marker.setAttribute('aria-hidden', 'true');
            label.append(marker);
          }
          label.append(value);
          return label;
        }));
      }
      for (const box of choices.querySelectorAll('input')) box.checked = selected.has(box.value);
    }
    panel.querySelector('.reset-filters').disabled = !activeCount();
  }
}

if (singleAppearance || query.get('preview') === 'filters') {
  document.querySelector('.row-options').hidden = true;
  for (const menu of listMenus) {
    const toggle = menu.closest('.pane-head').querySelector('.session-controls-toggle');
    toggle.classList.add('quiet-filter-toggle');
    menu.classList.add('filter-popover');
    menu.setAttribute('aria-label', 'Session filters');
    const caption = document.createElement('span');
    caption.textContent = 'Filters';
    toggle.append(caption);
    menu.querySelector('.session-filter').hidden = true;
    menu.querySelector('.session-options').hidden = true;

    const panel = document.createElement('div');
    panel.className = 'multi-filters';
    const categories = document.createElement('div');
    categories.className = 'filter-categories';
    const options = document.createElement('div');
    options.className = 'filter-options';
    for (const [key, name] of Object.entries({ Agent: 'Agent', Status: 'Status', PR: 'PR state', Repo: 'Repo' })) {
      const category = document.createElement('button');
      category.type = 'button';
      category.dataset.filterKey = key;
      category.append(name, document.createElement('span'));
      categories.append(category);
      const choices = document.createElement('div');
      choices.dataset.choices = key;
      choices.setAttribute('role', 'group');
      choices.setAttribute('aria-label', name);
      options.append(choices);
    }
    function selectCategory(key) {
      for (const category of categories.children) {
        category.setAttribute('aria-pressed', String(key === category.dataset.filterKey));
      }
      for (const choices of options.children) choices.hidden = choices.dataset.choices !== key;
    }
    categories.onclick = event => {
      const category = event.target.closest('button');
      if (category) selectCategory(category.dataset.filterKey);
    };
    const clear = document.createElement('button');
    clear.className = 'reset-filters';
    clear.type = 'button';
    clear.textContent = 'Clear filters';
    clear.onclick = () => {
      for (const selection of Object.values(selectedFilters)) selection.clear();
      drawFilters();
      if (!usesSnapshot || snapshotLoaded) renderSessionLists();
    };
    const actions = document.createElement('div');
    actions.className = 'filter-actions';
    const done = document.createElement('button');
    done.type = 'button';
    done.className = 'filter-done';
    done.textContent = 'Done';
    done.onclick = () => {
      toggle.click();
      toggle.focus({ preventScroll: true });
    };
    actions.append(clear, done);
    panel.append(categories, options, actions);
    options.onchange = event => {
      const box = event.target;
      const key = box.closest('[data-choices]').dataset.choices;
      selectedFilters[key][box.checked ? 'add' : 'delete'](box.value);
      drawFilters();
      if (!usesSnapshot || snapshotLoaded) renderSessionLists();
    };
    menu.append(panel);
    selectCategory('Agent');
  }
  drawFilters(true);
}

for (const [index, menu] of listMenus.entries()) {
  const toggle = listToggles[index];
  const filter = menu.querySelector('.session-filter');
  const sort = menu.querySelector('.session-options .session-sort');
  toggle.setAttribute('aria-expanded', String(!menu.hidden));
  menu.id = `session-controls-${index}`;
  toggle.setAttribute('aria-controls', menu.id);
  function setExpanded(expanded) {
    menu.hidden = !expanded;
    toggle.setAttribute('aria-expanded', String(expanded));
    if (expanded) (filter.hidden ? menu.querySelector('.filter-categories [aria-pressed=true]') : filter).focus({ preventScroll: true });
  }
  function updateOptions() {
    filterText = filter.value;
    sessionSort = sort.value;
    for (const other of listMenus) {
      if (other === menu) continue;
      other.querySelector('.session-filter').value = filterText;
      other.querySelector('.session-options .session-sort').value = sessionSort;
    }
    if (!usesSnapshot || snapshotLoaded) renderSessionLists();
  }
  filter.addEventListener('input', updateOptions);
  sort.addEventListener('change', updateOptions);
  toggle.addEventListener('click', () => setExpanded(menu.hidden));
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      event.preventDefault();
      setExpanded(false);
      toggle.focus({ preventScroll: true });
    }
  });
  document.addEventListener('click', event => {
    if (!menu.hidden && !menu.contains(event.target) && !toggle.contains(event.target)) setExpanded(false);
  });
}

for (const list of sessionLists) {
  list.addEventListener('keydown', event => {
    if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
    const row = event.target.closest('.session')?.closest('.session-entry');
    if (!row) return;
    event.preventDefault();
    const sibling = event.key === 'ArrowDown' ? row.nextElementSibling : row.previousElementSibling;
    sibling?.querySelector('.session')?.focus();
  });
}
function showSessionMessage(text) {
  for (const list of sessionLists) {
    const item = document.createElement('li');
    item.className = 'empty-sessions';
    item.textContent = text;
    list.replaceChildren(item);
  }
}

function sessionMark(mark) {
  const glyph = document.createElement('span');
  glyph.className = 'status-icon';
  glyph.dataset.mark = mark;
  glyph.textContent = mark;
  return glyph;
}

function pullRequestMark(state, glyph) {
  const icon = document.createElement('span');
  icon.className = 'status-icon pr-icon';
  icon.dataset.state = state;
  icon.textContent = glyph;
  return icon;
}

function pullRequestState(pr) {
  const state = String(pr.state).toLowerCase();
  return state !== 'none' && Object.hasOwn(rnnrPrMarks, state) ? state : 'unknown';
}

function sessionStatus(session) {
  const markers = new Set((session.status || '').trim().split(/\s+/));
  return paneSessionMarks.filter(([glyph]) => markers.has(glyph));
}

const prDialog = document.querySelector('.pr-dialog');

function pullRequestBadge(pr) {
  const state = pullRequestState(pr);
  const [glyph, stateLabel] = rnnrPrMarks[state];
  const urlNumber = pr.url?.match(/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/([1-9]\d*)$/)?.[1];
  const linked = urlNumber === String(pr.number);
  const badge = document.createElement(linked ? 'a' : 'button');
  badge.className = 'session-pr';
  const icon = pullRequestMark(state, glyph);
  icon.setAttribute('aria-hidden', 'true');
  const number = document.createElement('span');
  number.className = 'pr-number';
  number.textContent = '#' + pr.number;
  badge.append(icon, number);
  const label = `PR #${pr.number} (${stateLabel})`;
  badge.dataset.tooltip = label;
  if (linked) {
    badge.href = pr.url;
    badge.target = '_blank';
    badge.rel = 'noopener noreferrer';
    badge.setAttribute('aria-label', label + ', opens on GitHub in a new tab');
  } else {
    badge.type = 'button';
    badge.setAttribute('aria-label', label);
    badge.addEventListener('click', () => {
      hideTooltip();
      prDialog.dataset.appearance = badge.closest('.pane').dataset.appearance || 'dark';
      prDialog.querySelector('h2').textContent = label;
      prDialog.querySelector('p').textContent = usesSnapshot
        ? 'The GitHub link is unavailable for this pull request.'
        : 'Example pull request.';
      prDialog.showModal();
    });
  }
  return badge;
}

function sessionRow(session, showHost) {
  const item = document.createElement('li');
  item.className = 'session-entry';
  const row = document.createElement('button');
  row.type = 'button';
  row.className = 'session';
  row.innerHTML = '<span class="session-heading"><span class="session-name"></span></span><span class="window-arrow" aria-hidden="true" data-tooltip="Open in a new Terminal window">↗</span>';
  const meta = document.createElement('div');
  meta.className = 'session-meta';
  meta.innerHTML = '<span class="session-tool" aria-hidden="true"></span><span class="session-identity"><span class="session-id"><span class="slot"></span></span><span class="session-state" aria-hidden="true"></span><span class="session-host"></span></span>';
  const marks = sessionStatus(session);
  const state = meta.querySelector('.session-state');
  const heading = row.querySelector('.session-heading');
  const name = row.querySelector('.session-name');
  const slot = meta.querySelector('.slot');
  for (const [mark, label] of marks) {
    const glyph = sessionMark(mark);
    glyph.dataset.tooltip = label;
    if (mark === openMarks.progress[0]) {
      glyph.classList.add('session-progress');
      glyph.setAttribute('aria-hidden', 'true');
      slot.after(glyph);
    } else if (mark === openMarks.unattached[0] || mark === openMarks.attached[0]) {
      glyph.classList.add('session-attachment');
      glyph.setAttribute('aria-hidden', 'true');
      heading.insertBefore(glyph, name);
    } else {
      state.append(glyph);
    }
  }
  const stateNames = marks.map(([, label]) => label);
  const icon = rnnrAgentIcon(session.agent);
  if (icon) {
    icon.dataset.tooltip = icon.getAttribute('aria-label');
    meta.querySelector('.session-tool').append(icon);
  }
  const title = session.workingOn ?? session.title;
  const idle = /^\((?:idle|no active conversation)\b/i.test(title);
  const hasTitle = Boolean(title && title !== session.id && title !== '—' && !idle);
  const parts = session.id.match(/^(.*?)(-\d+)$/)?.slice(1) || [session.id];
  for (const part of parts) {
    const segment = document.createElement('span');
    segment.textContent = part;
    slot.append(segment);
  }
  if (showHost) meta.querySelector('.session-host').textContent = `(${session.host})`;
  name.textContent = hasTitle ? title : idle ? 'No active conversation' : 'Untitled session';
  item.classList.toggle('session-untitled', !hasTitle);
  const info = [session.id, hasTitle && title, idle && 'No active conversation', session.host, ...stateNames].filter(Boolean);
  name.title = [...info, 'Opens in a new Terminal window'].join('\n');
  row.setAttribute('aria-label', ['Open in a new Terminal window', ...info, session.agent || 'Agent unknown'].join(', '));
  item.addEventListener('click', event => {
    if (!event.target.closest('.session-pr')) previewAction('Attach', row, session);
  });
  item.append(row, meta);
  if (session.prs?.length) {
    const prs = document.createElement('div');
    prs.className = 'session-prs';
    prs.append(...session.prs.map(pullRequestBadge));
    meta.append(prs);
  }
  return item;
}

function renderSessions(sessions) {
  previewSessions = sessions;
  const numberWidth = Math.max(4, ...sessions.flatMap(session =>
    (session.prs || []).map(pr => String(pr.number).length + 1)));
  for (const list of sessionLists) list.style.setProperty('--pr-number-width', numberWidth + 'ch');
  groups.Repo = [...new Set([...sessions.map(sessionRepo), ...selectedFilters.Repo])].sort(sessionIdOrder.compare);
  drawFilters(true);
  renderSessionLists();
}

function turnTime(session) {
  return Number.isFinite(session.lastTurnAt) ? session.lastTurnAt : -Infinity;
}

function renderSessionLists() {
  const needle = filterText.trim().toLocaleLowerCase();
  const visible = previewSessions.filter(session => {
    const prs = (session.prs || []).map(pr => '#' + pr.number);
    const agent = groups.Agent.slice(0, 3).find(name => String(session.agent || '').toLowerCase().includes(name.toLowerCase())) || 'Other';
    const states = (session.prs || []).map(pr => rnnrPrMarks[pullRequestState(pr)][1]);
    const values = {
      Agent: [agent],
      Status: sessionStatus(session).map(([, label]) => label),
      PR: states.length ? states : [rnnrPrMarks.none[1]],
      Repo: [sessionRepo(session)]
    };
    if (Object.entries(selectedFilters).some(([key, set]) => set.size && !values[key].some(v => set.has(v)))) return false;
    return [session.workingOn ?? session.title, session.id, session.agent, session.host, ...prs]
      .some(value => String(value || '').toLocaleLowerCase().includes(needle));
  });
  if (sessionSort === 'session') visible.sort((a, b) => sessionIdOrder.compare(a.id, b.id));
  if (sessionSort === 'turn') visible.sort((a, b) => turnTime(b) - turnTime(a) || 0);
  for (const count of sessionCounts) count.textContent = String(visible.length);
  for (const [index, menu] of listMenus.entries()) {
    const caption = listToggles[index].querySelector('span');
    if (caption) {
      const active = activeCount();
      caption.textContent = active ? 'Filters (' + active + ')' : 'Filters';
      listToggles[index].setAttribute('aria-label', caption.textContent);
    }
    listToggles[index].toggleAttribute('data-active', Boolean(needle || activeCount()) || sessionSort !== 'source');
    menu.querySelector('.session-results').textContent = `${visible.length} of ${previewSessions.length}`;
  }
  if (!previewSessions.length) {
    showSessionMessage('No sessions to show.');
    return;
  }
  if (!visible.length) {
    showSessionMessage('No matching sessions.');
    return;
  }
  const seen = new Set();
  const duplicateIds = new Set();
  for (const { id } of previewSessions) {
    if (seen.has(id)) duplicateIds.add(id);
    seen.add(id);
  }
  for (const list of sessionLists) {
    list.replaceChildren(...visible.map(session => sessionRow(session, duplicateIds.has(session.id))));
  }
}

function showUnavailableHosts(count, hosts) {
  const names = [...new Set(hosts.map(({ host }) => host).filter(Boolean))];
  const additional = Math.max(0, count - names.length);
  const label = names.length
    ? names.join(', ') + (additional ? ' +' + additional : '') + ' unavailable'
    : count + (count === 1 ? ' host unavailable' : ' hosts unavailable');
  for (const status of document.querySelectorAll('.host-status')) {
    status.hidden = !count;
    if (!count) status.open = false;
    status.querySelector('.host-count').textContent = label;
    const list = status.querySelector('.host-menu');
    list.replaceChildren();
    if (count && !names.length) {
      const item = document.createElement('li');
      item.textContent = 'Host details unavailable in this snapshot.';
      list.append(item);
    }
    for (const host of names) {
      const item = document.createElement('li');
      const name = document.createElement('strong');
      name.textContent = host;
      item.append(name);
      list.append(item);
    }
  }
}

const cacheLabels = document.querySelectorAll('.cache-status');
const refreshButtons = document.querySelectorAll('.refresh-sessions');
let snapshotLoaded = false;
let snapshotPending = false;
let oldestObservation;

function formatObservation(timestamp) {
  const observed = new Date(timestamp * 1000);
  return observed.toDateString() === new Date().toDateString()
    ? observed.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
    : observed.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

function showCacheStatus(label) {
  for (const status of cacheLabels) {
    status.textContent = label;
    if (oldestObservation) {
      status.dataset.tooltip = `Oldest cached host check ${new Date(oldestObservation * 1000).toLocaleString()}`;
    } else {
      delete status.dataset.tooltip;
    }
  }
}

async function loadSnapshot(refresh = false) {
  if (snapshotPending) return;
  snapshotPending = true;
  for (const button of refreshButtons) {
    button.setAttribute('aria-disabled', 'true');
    button.textContent = refresh ? 'Refreshing…' : 'Refresh now';
  }
  if (!snapshotLoaded) showSessionMessage('Loading sessions…');
  try {
    const response = await fetch('sample-snapshot.json', {cache: 'no-store'});
    if (!response.ok) throw new Error('Session discovery failed');
    const { sessions, allSessions: current, unavailableHosts, hostDetails = [], cacheHosts = [], refreshIncomplete } = await response.json();
    const shownHosts = new Set(sessions.map(session => session.host));
    const observations = cacheHosts.filter(host => !shownHosts.size || shownHosts.has(host.host))
      .map(host => host.observedAt).filter(value => Number.isFinite(value) && value > 0);
    oldestObservation = observations.length ? Math.min(...observations) : undefined;
    allSessions = current ?? sessions;
    renderSessions(sessions);
    showUnavailableHosts(unavailableHosts, hostDetails);
    snapshotLoaded = true;
    const allFailed = refresh && cacheHosts.length && cacheHosts.every(host => host.reason);
    const label = refreshIncomplete ? 'Cached data. Check incomplete' : allFailed ? 'Cached data. Refresh failed'
      : oldestObservation ? `Cached ${formatObservation(oldestObservation)}` : 'Cached data. Check time unknown';
    showCacheStatus(label);
  } catch {
    if (!snapshotLoaded) showSessionMessage('Sessions unavailable. Use Refresh now to retry.');
    showCacheStatus(snapshotLoaded ? 'Cached data. Refresh failed' : 'Cache unavailable');
  } finally {
    snapshotPending = false;
    for (const button of refreshButtons) {
      button.removeAttribute('aria-disabled');
      button.textContent = 'Refresh now';
    }
  }
}

function markerExamples() {
  const { attached, unattached, lastClosed, progress, unknown } = openMarks;
  const examples = [
    { id: 'web-18', agent: 'Codex', title: 'Fix keyboard focus in the checkout form', marks: [attached], pr: 'open' },
    { id: 'api-42', agent: 'Claude Code', title: 'Add retries to the import job', marks: [unattached, progress], pr: 'merged' },
    { id: 'web-24', agent: 'Cursor', title: 'Draft the mobile navigation', marks: [unattached], pr: 'draft' },
    { id: 'api-45', agent: 'Codex', title: 'Resolve the schema migration conflict', marks: [unattached], pr: 'conflict' },
    { id: 'web-12', agent: 'Claude Code', title: 'Evaluate the alternate search layout', marks: [lastClosed], pr: 'closed' },
    { id: 'cli-06', agent: 'Cursor', title: 'Review the release script', marks: [unknown], pr: 'unknown' },
    { id: 'cli-11', agent: 'Codex', title: 'Trace the startup delay', marks: [unattached] }
  ];
  return examples.map(({ marks, pr, ...example }, index) => ({
    ...example,
    host: 'This Mac',
    attached: marks.includes(attached),
    live: marks.includes(attached) || marks.includes(unattached),
    status: marks.map(([glyph]) => glyph).join(' '),
    prs: pr ? [{ number: 101 + index, state: pr }] : []
  }));
}

if (usesSnapshot) {
  for (const row of document.querySelectorAll('.session-freshness')) row.hidden = false;
  for (const note of document.querySelectorAll('.session-preview-note')) note.textContent = 'Sample sessions. Terminal actions are simulated.';
  for (const button of refreshButtons) button.addEventListener('click', () => loadSnapshot(true));
  showCacheStatus('Reading cache…');
  loadSnapshot();
} else if (showsMarkerExamples) {
  for (const heading of document.querySelectorAll('.pane-heading h3')) heading.textContent = 'Session examples';
  allSessions = markerExamples();
  renderSessions(allSessions);
  for (const note of document.querySelectorAll('.session-preview-note')) {
    note.textContent = 'Example sessions. Terminal actions are simulated.';
  }
} else {
  allSessions = globalThis.RnnrModel.sessions.filter(session => session.live);
  renderSessions(allSessions.filter(session => !session.attached).map(session => {
    const pr = session.pr?.match(/^#(\d+) · (\w+)$/);
    return { ...session, status: '○', prs: pr ? [{ number: Number(pr[1]), state: pr[2].toLowerCase() }] : [] };
  }));
}

for (const button of document.querySelectorAll('[data-command]')) {
  button.addEventListener('click', () => previewAction(button.dataset.command, button));
}

const screenButtons = [...document.querySelectorAll('.preview-switch button')];
const installerFrame = document.querySelector('#installer-preview');
function syncInstallerAppearance() {
  if (singleAppearance && installerFrame.contentDocument?.documentElement) {
    installerFrame.contentDocument.documentElement.style.colorScheme = appearance;
  }
}
installerFrame.addEventListener('load', syncInstallerAppearance);
function showPreviewScreen(installer) {
  syncInstallerAppearance();
  document.querySelector('main').hidden = installer;
  installerFrame.hidden = !installer;
  screenButtons.forEach((button, index) => button.setAttribute('aria-pressed', String(index === Number(installer))));
}
screenButtons.forEach((button, index) => button.addEventListener('click', () => showPreviewScreen(index === 1)));
