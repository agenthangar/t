/* Standalone, simulated Terminal surface. No commands, network or live discovery. */
(() => {
  'use strict';

  const repos = [
    { id: 'meadow', title: 'Meadow', detail: '~/Projects/meadow' },
    { id: 'orbit', title: 'Orbit', detail: '~/Projects/orbit' },
    { id: 'willow', title: 'Willow', detail: '~/Projects/willow' }
  ];
  const histories = [
    { id: 'sample-24', title: 'Polish the keyboard navigation', repo: 'willow', slot: 24, agent: 'Codex', host: 'This Mac', turn: '2026-11-21 16:14', closed: '2026-11-21 16:20', status: 'closed', prs: [{ number: 108, state: 'open' }] },
    { id: 'sample-18', title: 'Trace a slow search request', repo: 'orbit', slot: 18, agent: 'Claude', host: 'Studio', turn: '2026-11-21 15:42', closed: '2026-11-21 16:05', status: 'progress', prs: [{ number: 76, state: 'open' }] },
    { id: 'sample-7', title: 'Document the first-run experience', repo: 'meadow', slot: 7, agent: 'Claude', host: 'This Mac', turn: '2026-11-21 14:09', closed: '2026-11-21 14:12', status: '', prs: [] },
    { id: 'sample-21', title: 'Preview the new empty state', repo: 'willow', slot: 21, agent: 'Codex', host: 'Studio', turn: '2026-11-20 18:25', closed: '2026-11-20 18:30', status: 'preview', prs: [{ number: 101, state: 'draft' }] },
    { id: 'sample-12', title: 'Consolidate the color tokens', repo: 'willow', slot: 12, agent: 'Codex', host: 'This Mac', turn: '2026-11-20 11:04', closed: '2026-11-20 11:18', status: '', prs: [{ number: 92, state: 'merged' }] },
    { id: 'sample-9', title: 'Keep unknown PR states visible', repo: 'orbit', slot: 9, agent: 'Claude', host: 'Studio', turn: '2026-11-19 09:22', closed: '', status: '', prs: [{ number: 61, state: 'merged' }, { number: 63, state: 'unknown' }] },
    { id: 'sample-live-3', title: 'Attached: improve search feedback', repo: 'meadow', slot: 3, agent: 'Codex', host: 'This Mac', turn: '2026-11-21 16:32', closed: '', attached: true, status: 'attached', prs: [{ number: 88, state: 'open' }] },
    { id: 'sample-live-8', title: 'Attached: inspect the component gallery', repo: 'willow', slot: 8, agent: 'Claude', host: 'Studio', turn: '2026-11-21 16:28', closed: '', attached: true, status: 'attached', prs: [] }
  ];
  const sortModes = ['last closed', 'last turn', 'repository', 'agent', 'host', 'session'];
  const destinations = [
    { id: 'local', title: 'This Mac', detail: 'A new Terminal window · simulated' },
    { id: 'studio', title: 'Studio', detail: 'Fictional remote host · simulated' }
  ];
  // Match the status and PR legend in t resume (libexec/t_picker_filters.py).
  const resumeMarks = {
    attached: ['●', 'Attached'], closed: ['↶', 'Last closed'],
    progress: ['↻', 'Work in progress'], preview: ['↗', 'Preview deployment'],
    marked: ['✓', 'Marked in Resume']
  };
  const prMarks = {
    merged: ['↴', 'Merged'], open: ['○', 'Open'], draft: ['◌', 'Draft'],
    conflict: ['!', 'Merge conflict'], closed: ['×', 'Closed'],
    unknown: ['?', 'State unknown'], none: ['—', 'No PR']
  };
  globalThis.rnnrResumeMarks = resumeMarks;
  globalThis.rnnrPrMarks = prMarks;
  let dialog;
  let content;
  let state;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  const agentGlyphs = {
    codex: ['Codex', ''],
    claude: ['Claude Code', ''],
    cursor: ['Cursor', '<>']
  };

  function agentIcon(name) {
    const kind = String(name || '').toLowerCase().split(/\s+/)[0];
    if (!Object.hasOwn(agentGlyphs, kind)) return null;
    const [label, glyph] = agentGlyphs[kind];
    const icon = el('span', 'agent-icon agent-icon--' + kind, glyph);
    icon.setAttribute('role', 'img');
    icon.setAttribute('aria-label', label);
    return icon;
  }

  function agentCell(name) {
    const cell = el('td', 'rt-agent');
    cell.append(agentIcon(name) || '—');
    return cell;
  }

  globalThis.rnnrAgentIcon = agentIcon;

  function button(text, handler, className = '') {
    const node = el('button', 'rt-button ' + className, text);
    node.type = 'button';
    node.addEventListener('click', handler);
    return node;
  }
  function line(label, value) {
    const node = el('div', 'rt-receipt-line');
    node.append(el('span', '', label), el('strong', '', value));
    return node;
  }
  function ensureDialog() {
    if (dialog) return;
    dialog = el('dialog', 'rnnr-terminal');
    dialog.id = 'rnnr-terminal';
    dialog.setAttribute('aria-labelledby', 'rt-window-title');
    const chrome = el('header', 'rt-chrome');
    const close = button('×', () => dialog.close(), 'rt-window-close');
    close.setAttribute('aria-label', 'Close Terminal preview');
    chrome.append(close, el('span', 'rt-window-title', 'rnnr — Terminal'), el('span', 'rt-preview-badge', 'Preview'));
    chrome.querySelector('.rt-window-title').id = 'rt-window-title';
    content = el('div', 'rt-content');
    dialog.append(chrome, content);
    document.body.append(dialog);
    dialog.addEventListener('keydown', onKey);
    dialog.addEventListener('click', event => { if (event.target === dialog) dialog.close(); });
  }
  function restoreSearch() {
    const input = content.querySelector('.rt-search');
    input?.focus({ preventScroll: true });
    if (input) input.setSelectionRange(input.value.length, input.value.length);
  }
  function announce(message) {
    const live = content.querySelector('.rt-announcement');
    if (live) live.textContent = message;
  }
  function footer(hints) {
    const node = el('footer', 'rt-footer');
    for (const [key, description] of hints) {
      const hint = el('span');
      hint.append(el('kbd', '', key), document.createTextNode(' ' + description));
      node.append(hint);
    }
    content.append(node, el('div', 'rt-announcement rt-sr-only'));
    content.lastElementChild.setAttribute('role', 'status');
    content.lastElementChild.setAttribute('aria-live', 'polite');
  }
  function search(placeholder, label) {
    const wrap = el('label', 'rt-search-wrap');
    wrap.append(el('span', 'rt-search-glyph', '›'));
    const input = el('input', 'rt-search');
    input.type = 'search';
    input.placeholder = placeholder;
    input.value = state.query;
    input.autocomplete = 'off';
    input.spellcheck = false;
    input.setAttribute('aria-label', label);
    input.addEventListener('input', () => {
      state.query = input.value;
      state.index = 0;
      if (state.action === 'Resume') updateResume();
      else updateChoices();
    });
    wrap.append(input, el('span', 'rt-search-help', '↑ ↓ to move'));
    content.append(wrap);
  }
  function matching(value) {
    const text = value.toLocaleLowerCase();
    return state.query.trim().toLocaleLowerCase().split(/\s+/).every(word => text.includes(word));
  }
  function basicSession(session, index) {
    return {
      id: String(session.id ?? 'provided-' + (index + 1)),
      title: String(session.title || session.id || 'Untitled session'),
      agent: String(session.agent || 'Unknown agent'),
      host: String(session.host || 'Unknown host'),
      status: String(session.status ?? (session.attached ? '●' : '○')),
      lastTurn: String(session.lastTurn || '—')
    };
  }
  function currentChoices() {
    let items;
    if (state.step === 'destination') items = destinations;
    else if (state.action === 'New') items = repos;
    else items = state.sessions.map(session => ({ ...session, detail: [session.id, session.agent, session.host, session.status].join(' · ') }));
    return items.filter(item => matching([item.title, item.id, item.detail || ''].join(' ')));
  }
  function updateChoices() {
    const rows = content.querySelector('.rt-choice-list');
    if (!rows) return;
    state.visible = currentChoices();
    state.index = Math.max(0, Math.min(state.index, state.visible.length - 1));
    rows.replaceChildren();
    content.querySelector('.rt-count').textContent = state.visible.length + (state.visible.length === 1 ? ' result' : ' results');
    const openPicker = state.action === 'Open';
    if (openPicker) {
      const headings = el('div', 'rt-open-columns');
      headings.setAttribute('aria-hidden', 'true');
      for (const label of ['', 'State', 'Session', 'Working on', 'Tool', 'Host', '']) headings.append(el('span', label === 'Host' ? 'rt-open-host' : '', label));
      rows.append(headings);
    }
    if (!state.visible.length) {
      const empty = el('div', 'rt-empty', state.query ? 'No matching results' : 'No sessions in this snapshot');
      rows.append(empty);
    }
    state.visible.forEach((item, index) => {
      const row = button('', () => choose(item), 'rt-choice' + (index === state.index ? ' rt-selected' : ''));
      row.dataset.choiceIndex = String(index);
      row.tabIndex = index === state.index ? 0 : -1;
      row.append(el('span', 'rt-choice-arrow', index === state.index ? '›' : ' '));
      if (openPicker) {
        row.classList.add('rt-open-row');
        const tool = el('span');
        tool.append(agentIcon(item.agent) || '—');
        const identity = el('span', 'rt-open-id');
        identity.append(el('span', '', item.id), el('small', 'rt-open-inline-host', item.host));
        row.append(el('span', 'rt-open-state', item.status), identity, el('span', 'rt-open-task', item.title === item.id ? '—' : item.title), tool, el('span', 'rt-open-host', item.host));
        row.title = [item.id, item.title, item.host].join(' · ');
        row.setAttribute('aria-label', 'Open ' + [item.id, item.title === item.id ? '' : item.title, item.agent, item.host].filter(Boolean).join(', '));
      } else {
        const copy = el('span', 'rt-choice-copy');
        const detail = el('span', 'rt-choice-meta');
        if (item.agent) {
          const icon = agentIcon(item.agent);
          if (icon) detail.append(icon);
          detail.append(el('span', '', [item.id, item.host].join(' · ')));
        } else {
          detail.textContent = item.detail;
        }
        copy.append(el('strong', '', item.title), detail);
        row.append(copy);
      }
      row.append(el('span', 'rt-enter', '↵'));
      row.addEventListener('focus', () => { state.index = index; highlightChoices(); });
      rows.append(row);
    });
    announce(state.visible.length + ' results');
  }
  function highlightChoices() {
    content.querySelectorAll('[data-choice-index]').forEach(row => {
      const active = Number(row.dataset.choiceIndex) === state.index;
      row.classList.toggle('rt-selected', active);
      row.tabIndex = active ? 0 : -1;
      row.querySelector('.rt-choice-arrow').textContent = active ? '›' : ' ';
    });
    content.querySelector('.rt-selected')?.scrollIntoView({ block: 'nearest' });
  }
  function choose(item) {
    if (state.step === 'destination') {
      showReceipt(state.action === 'Move' ? 'Session move previewed' : 'Session open previewed', state.chosen, item.title);
    } else if (state.action === 'New') {
      showReceipt('New session previewed', { title: item.title, id: 'Fictional repository', agent: 'Codex', host: 'This Mac' }, 'This Mac');
    } else if (state.action === 'Open') {
      showReceipt('Session attachment previewed', item, item.host);
    } else {
      state.chosen = item;
      state.step = 'destination';
      state.query = '';
      state.index = 0;
      render();
    }
  }
  function renderChoices() {
    const destination = state.step === 'destination';
    const meta = el('div', 'rt-picker-heading');
    meta.append(el('h2', '', destination ? 'Choose destination' : state.action === 'New' ? 'New local session' : 'Choose a session'), el('span', 'rt-count'));
    content.append(meta);
    if (destination) content.append(button('← Sessions', () => { state.step = 'session'; state.query = ''; state.index = 0; render(); }, 'rt-text-button'));
    search(destination ? 'Search destinations…' : state.action === 'New' ? 'Search repositories…' : 'Search sessions…', destination ? 'Search simulated destinations' : 'Search ' + (state.action === 'New' ? 'sample repositories' : 'sessions'));
    content.append(el('div', 'rt-choice-list'));
    footer([['↑ ↓', 'move'], ['Return', destination ? 'simulate' : 'select'], ['Esc', 'close']]);
    updateChoices();
    restoreSearch();
  }
  function renderAll() {
    const heading = el('div', 'rt-picker-heading');
    heading.append(el('h2', '', 'All sessions'), el('span', 'rt-count', state.sessions.length + ' in snapshot'));
    content.append(heading);
    const scroll = el('div', 'rt-table-scroll rt-all-scroll');
    const table = el('table', 'rt-table rt-all-table');
    const head = el('thead');
    const titles = el('tr');
    for (const text of ['STATUS', 'SESSION', 'WORKING ON', 'HOST', 'TOOL', 'LAST TURN']) titles.append(el('th', '', text));
    head.append(titles);
    const body = el('tbody');
    state.sessions.forEach(session => {
      const row = el('tr');
      row.append(el('td', '', session.status), el('td', '', session.id), el('td', 'rt-all-task', session.title === session.id ? '—' : session.title),
        el('td', '', session.host), agentCell(session.agent), el('td', '', session.lastTurn));
      body.append(row);
    });
    table.append(head, body);
    scroll.append(table);
    content.append(scroll);
    if (!state.sessions.length) content.append(el('p', 'rt-empty', 'No sessions in the provided snapshot.'));
    footer([['Esc', 'close']]);
    const close = button('Close preview', () => dialog.close(), 'rt-primary rt-all-close');
    content.append(close);
    close.focus();
  }
  function filterEnabled() { return state.filters.on; }
  function filteredHistory() {
    return histories.filter(item => {
      const f = state.filters;
      if (!filterEnabled()) return true;
      return (f.attached || !item.attached)
        && (!f.merged || !item.prs.length || !item.prs.every(pr => pr.state === 'merged'))
        && (!f.repo || item.repo === f.repo)
        && (!f.agent || item.agent === f.agent)
        && (!f.host || item.host === f.host);
    });
  }
  function resumeRows() {
    const scoped = filteredHistory();
    const rows = scoped.filter(item => matching([item.title, item.repo, item.slot, item.agent, item.host, item.id, item.turn, item.prs.map(pr => pr.state + ' ' + pr.number).join(' ')].join(' ')));
    if (state.sortOn) {
      const sort = sortModes[state.sort];
      rows.sort((a, b) => {
        if (sort === 'last closed') return (b.closed || b.turn).localeCompare(a.closed || a.turn) || b.turn.localeCompare(a.turn) || a.id.localeCompare(b.id);
        if (sort === 'last turn') return b.turn.localeCompare(a.turn) || a.id.localeCompare(b.id);
        const key = { repository: 'repo', agent: 'agent', host: 'host', session: 'slot' }[sort];
        return String(a[key]).localeCompare(String(b[key]), undefined, { numeric: true }) || b.turn.localeCompare(a.turn) || a.id.localeCompare(b.id);
      });
    }
    return { rows, hidden: histories.length - scoped.length };
  }
  function mutateFilters(operation) {
    const id = state.visible[state.index]?.id;
    operation();
    const remaining = new Set(filteredHistory().map(item => item.id));
    for (const marked of state.marks) if (!remaining.has(marked)) state.marks.delete(marked);
    updateResume(id);
    renderResumeControls();
  }
  function toggleFilter(name) {
    mutateFilters(() => { state.filters[name] = !state.filters[name]; state.filters.on = true; });
  }
  function rowFilter(name) {
    const selected = state.visible[state.index];
    if (!selected) return;
    mutateFilters(() => { state.filters[name] = state.filters[name] === selected[name] ? '' : selected[name]; state.filters.on = true; });
  }
  function selectFilter(label, key, options) {
    const wrap = el('label', 'rt-filter-field', label);
    const select = el('select');
    select.setAttribute('aria-label', label);
    select.dataset.control = 'filter-' + key;
    const any = el('option', '', 'Any');
    any.value = '';
    select.append(any);
    options.forEach(value => { const option = el('option', '', value); option.value = value; select.append(option); });
    select.value = state.filters[key];
    select.addEventListener('change', () => mutateFilters(() => { state.filters[key] = select.value; state.filters.on = true; }));
    wrap.append(select);
    return wrap;
  }
  function renderResumeControls() {
    const controls = content.querySelector('.rt-controls');
    if (!controls) return;
    const active = controls.contains(document.activeElement) ? document.activeElement.dataset.control : '';
    controls.replaceChildren();
    const filters = el('div', 'rt-control-row');
    const on = button('Filters ' + (state.filters.on ? 'ON' : 'OFF') + '  ⌃F', () => mutateFilters(() => { state.filters.on = !state.filters.on; }), 'rt-toggle');
    on.dataset.control = 'filters';
    on.setAttribute('aria-pressed', String(state.filters.on));
    const attached = button((state.filters.attached ? 'Attached included' : 'Saved only') + '  ⌃T', () => toggleFilter('attached'), 'rt-text-button');
    attached.dataset.control = 'attached';
    attached.setAttribute('aria-pressed', String(state.filters.attached));
    const merged = button((state.filters.merged ? 'Merged hidden' : 'Merged shown') + '  ⌃D', () => toggleFilter('merged'), 'rt-text-button');
    merged.dataset.control = 'merged';
    merged.setAttribute('aria-pressed', String(state.filters.merged));
    filters.append(on, attached, merged);
    controls.append(filters);
    const narrow = Object.entries({ repo: 'Repo', agent: 'Agent', host: 'Host' }).filter(([key]) => state.filters[key]);
    if (narrow.length) {
      const values = el('div', 'rt-active-filters');
      const keys = { repo: '⌃R', agent: '⌃G', host: '⌃O' };
      for (const [key, label] of narrow) {
        const chip = button(label + ': ' + state.filters[key] + '  ' + keys[key] + ' ×',
          () => mutateFilters(() => { state.filters[key] = ''; }), 'rt-filter-chip');
        chip.dataset.control = 'chip-' + key;
        values.append(chip);
      }
      controls.append(values);
    }
    const editorToggle = button((state.editor ? 'Hide' : 'Edit') + ' filter options  ⌥F', () => { state.editor = !state.editor; renderResumeControls(); if (state.editor) controls.querySelector('select')?.focus(); else restoreSearch(); }, 'rt-text-button rt-editor-toggle');
    editorToggle.dataset.control = 'editor';
    editorToggle.setAttribute('aria-expanded', String(state.editor));
    controls.append(editorToggle);
    if (state.editor) {
      const editor = el('div', 'rt-filter-editor');
      const reset = button('Reset  ⌃X', resetFilters, 'rt-text-button');
      reset.dataset.control = 'reset';
      editor.append(selectFilter('Repository', 'repo', repos.map(repo => repo.id)),
        selectFilter('Agent', 'agent', ['Codex', 'Claude']), selectFilter('Host', 'host', ['This Mac', 'Studio']), reset);
      controls.append(editor);
    }
    const sort = el('div', 'rt-control-row rt-sort-row');
    const sortButton = button('Sort: ' + (state.sortOn ? sortModes[state.sort] + (state.sort < 2 ? ' ↓' : ' ↑') : 'OFF') + '  ⌃S', toggleSort, 'rt-toggle');
    sortButton.setAttribute('aria-pressed', String(state.sortOn));
    sortButton.dataset.control = 'sort';
    const nextSort = button('Next sort  ⌃Y', cycleSort, 'rt-text-button');
    nextSort.dataset.control = 'next-sort';
    sort.append(sortButton, nextSort);
    controls.append(sort);
    if (active) {
      const replacement = [...controls.querySelectorAll('[data-control]')].find(control => control.dataset.control === active);
      if (replacement) replacement.focus({ preventScroll: true });
      else restoreSearch();
    }
  }
  function resetFilters() {
    mutateFilters(() => { state.filters = { on: true, attached: false, merged: false, repo: '', agent: '', host: '' }; });
  }
  function toggleSort() { const id = state.visible[state.index]?.id; state.sortOn = !state.sortOn; updateResume(id); renderResumeControls(); }
  function cycleSort() { const id = state.visible[state.index]?.id; state.sort = (state.sort + 1) % sortModes.length; state.sortOn = true; updateResume(id); renderResumeControls(); }
  function renderLegend() {
    const legend = el('div', 'rt-legend');
    const statusKeys = Object.entries(resumeMarks).filter(([state]) => state !== 'marked');
    const groups = [
      ['Status', statusKeys.map(([state, [glyph, label]]) => [state, `${glyph} ${label.toLowerCase()}`])],
      ['PRs', Object.entries(prMarks).map(([state, [glyph, label]]) => [state === 'closed' ? 'closed-pr' : state, `${glyph} ${label.toLowerCase()}`])]
    ];
    for (const [label, values] of groups) {
      const group = el('div');
      group.append(el('span', 'rt-legend-label', label));
      values.forEach(([kind, text]) => group.append(el('span', 'rt-' + kind, text)));
      legend.append(group);
    }
    const agents = el('div');
    agents.append(el('span', 'rt-legend-label', 'Agent'));
    for (const name of ['Codex', 'Claude']) {
      const item = el('span', 'rt-legend-agent');
      const icon = agentIcon(name);
      icon.setAttribute('aria-hidden', 'true');
      item.append(icon, document.createTextNode(name));
      agents.append(item);
    }
    legend.append(agents);
    content.append(legend);
  }
  function updateResume(keepId) {
    const result = resumeRows();
    state.visible = result.rows;
    const kept = keepId ? state.visible.findIndex(item => item.id === keepId) : -1;
    state.index = kept >= 0 ? kept : Math.max(0, Math.min(state.index, state.visible.length - 1));
    content.querySelector('.rt-count').textContent = result.rows.length + '/' + histories.length + ' results · ' + result.hidden + ' hidden'
      + (state.marks.size ? ' · ' + state.marks.size + ' marked' : '');
    const body = content.querySelector('.rt-resume-body');
    body.replaceChildren();
    if (!state.visible.length) {
      const row = el('tr');
      const cell = el('td', 'rt-no-results');
      cell.colSpan = 8;
      cell.append(el('strong', '', 'No matching sessions'), el('p', '', 'Edit your query or reset filters. Return does nothing here.'), button('Reset filters  ⌃X', resetFilters, 'rt-text-button'));
      row.append(cell);
      body.append(row);
    }
    state.visible.forEach((item, index) => {
      const row = el('tr', index === state.index ? 'rt-selected' : '');
      row.id = 'rt-history-' + item.id;
      row.dataset.resumeIndex = String(index);
      row.setAttribute('aria-selected', String(index === state.index));
      const [glyph, label] = resumeMarks[item.status] || ['', 'Saved history'];
      const status = el('td', 'rt-status-cell rt-' + item.status, glyph);
      if (state.marks.has(item.id)) status.prepend(el('span', 'rt-attached', resumeMarks.marked[0] + ' '));
      status.title = label;
      const prs = el('td', 'rt-pr-cell');
      if (!item.prs.length) prs.append(el('span', 'rt-muted', prMarks.none[0]));
      item.prs.forEach(pr => prs.append(el('span', 'rt-pr rt-' + (pr.state === 'closed' ? 'closed-pr' : pr.state), prMarks[pr.state][0] + ' #' + pr.number)));
      row.append(status, prs, el('td', '', item.repo), el('td', '', item.slot));
      row.append(agentCell(item.agent), el('td', '', item.host), el('td', 'rt-turn', item.turn), el('td', 'rt-title-cell', item.title));
      row.addEventListener('click', () => { state.index = index; highlightResume(); restoreSearch(); });
      row.addEventListener('dblclick', () => resume(item));
      body.append(row);
    });
    highlightResume(false);
    announce(content.querySelector('.rt-count').textContent);
  }
  function highlightResume(scroll = true) {
    content.querySelectorAll('[data-resume-index]').forEach(row => {
      const active = Number(row.dataset.resumeIndex) === state.index;
      row.classList.toggle('rt-selected', active);
      row.setAttribute('aria-selected', String(active));
    });
    const row = content.querySelector('.rt-resume-body .rt-selected');
    const input = content.querySelector('.rt-search');
    if (row) input.setAttribute('aria-activedescendant', row.id);
    else input.removeAttribute('aria-activedescendant');
    if (scroll) row?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function resume(item) {
    if (item) showReceipt(item.attached ? 'Attached session selected' : 'Saved conversation selected', item, item.host);
  }
  function resumeSelection() {
    const marked = histories.filter(item => state.marks.has(item.id));
    if (marked.length === 1) resume(marked[0]);
    else if (marked.length) showReceipt('Marked conversations selected', {
      title: marked.map(item => item.title).join(' · '), id: marked.length + ' histories',
    }, 'Separate Terminal windows');
    else resume(state.visible[state.index]);
  }
  function resumeLatest() {
    const item = histories.filter(row => row.closed).sort((a, b) => b.closed.localeCompare(a.closed))[0];
    if (item) resume(item);
    else announce('No verified close in the sample history.');
  }
  function renderResume() {
    const meta = el('div', 'rt-picker-heading');
    meta.append(el('h2', '', 'Resume'), el('span', 'rt-count'));
    content.append(meta);
    search('Search sessions, repositories, agents…', 'Search fictional saved and attached sessions');
    const refresh = el('div', 'rt-refresh');
    refresh.append(el('span', '', 'Sample history · 16:34'), button('Refresh preview  ⌃U', () => { announce('Fictional snapshot refreshed. No live discovery was performed.'); content.querySelector('.rt-snapshot-note').textContent = 'Sample refreshed · no live discovery'; }, 'rt-text-button'), el('span', 'rt-hosts', '✓ This Mac   ✓ Studio'), el('span', 'rt-snapshot-note'));
    content.append(refresh, el('div', 'rt-controls'));
    renderResumeControls();
    renderLegend();
    const actions = el('div', 'rt-resume-actions');
    actions.append(button('Return  resume selected', resumeSelection, 'rt-text-button'), button('↶ Last closed  ⌃B', resumeLatest, 'rt-text-button'));
    content.append(actions);
    const scroll = el('div', 'rt-table-scroll rt-resume-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('aria-label', 'Session results. Scroll horizontally for all columns.');
    const table = el('table', 'rt-table rt-resume-table');
    table.id = 'rt-results';
    table.setAttribute('role', 'grid');
    table.setAttribute('aria-label', 'Fictional Resume sessions');
    const header = el('thead');
    const headerRow = el('tr');
    ['STATUS', 'PRS', 'REPO', 'SLOT', 'AGENT', 'HOST', 'LAST TURN', 'WORKING ON'].forEach(text => headerRow.append(el('th', '', text)));
    header.append(headerRow);
    table.append(header, el('tbody', 'rt-resume-body'));
    scroll.append(table);
    content.append(scroll);
    const input = content.querySelector('.rt-search');
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-controls', 'rt-results');
    input.setAttribute('aria-expanded', 'true');
    input.setAttribute('aria-haspopup', 'grid');
    footer([['↑ ↓', 'move'], ['Tab', 'mark'], ['⌃G/O/R', 'agent / host / repo'], ['Esc', 'close']]);
    updateResume();
    restoreSearch();
  }
  function showReceipt(title, item, destination) {
    state.receipt = { title, item, destination };
    render();
  }
  function renderReceipt() {
    const receipt = state.receipt;
    const card = el('section', 'rt-receipt');
    card.append(el('span', 'rt-receipt-check', '✓'), el('h2', '', receipt.title), el('p', 'rt-receipt-title', receipt.item?.title || 'No session selected'));
    if (receipt.item) card.append(line('Session', receipt.item.id), line('Agent', receipt.item.agent || 'Unknown'), line('Destination', receipt.destination || receipt.item.host || 'Unknown'));
    if (state.action === 'Resume') card.append(el('p', 'rt-receipt-note', receipt.item.attached ? 'Return would attach to the existing terminal session.' : 'Return would resume this saved conversation through the normal workspace safety checks.'));
    const actions = el('div', 'rt-receipt-actions');
    if (state.action !== 'Attach') actions.append(button('← Back to ' + state.action.toLowerCase(), () => { state.receipt = null; render(); }, 'rt-button'));
    const close = button('Close preview', () => dialog.close(), 'rt-primary');
    actions.append(close);
    card.append(actions);
    content.append(card);
    footer([['Esc', 'close']]);
    close.focus();
  }
  function render() {
    content.replaceChildren();
    dialog.dataset.action = state.action.toLowerCase();
    if (state.receipt) renderReceipt();
    else if (state.action === 'Resume') renderResume();
    else if (state.action === 'All') renderAll();
    else renderChoices();
  }
  function onKey(event) {
    if (event.key === 'Escape') {
      if (event.target.classList.contains('rt-search')) {
        event.preventDefault();
        dialog.close();
      }
      return;
    }
    if (state.receipt || state.action === 'All') return;
    const editingSelect = event.target.tagName === 'SELECT';
    if (editingSelect && !event.ctrlKey && !event.altKey) return;
    const key = event.key.toLowerCase();
    if (state.action === 'Resume' && event.ctrlKey && !event.altKey && !event.metaKey) {
      const actions = {
        t: () => toggleFilter('attached'), d: () => toggleFilter('merged'),
        f: () => mutateFilters(() => { state.filters.on = !state.filters.on; }), x: resetFilters,
        a: () => mutateFilters(() => { state.filters.on = false; }), l: () => mutateFilters(() => { state.filters.on = true; }),
        s: toggleSort, y: cycleSort,
        g: () => rowFilter('agent'), o: () => rowFilter('host'), r: () => rowFilter('repo'),
        b: resumeLatest, u: () => content.querySelector('.rt-refresh button').click()
      };
      if (actions[key]) { event.preventDefault(); actions[key](); return; }
    }
    if (state.action === 'Resume' && event.altKey && (key === 'f' || event.code === 'KeyF')) {
      event.preventDefault();
      content.querySelector('.rt-editor-toggle').click();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey || editingSelect) return;
    if (event.key === 'Tab' && !event.shiftKey && state.action === 'Resume' && event.target.classList.contains('rt-search')) {
      const item = state.visible[state.index];
      if (!item) return;
      event.preventDefault();
      if (!state.marks.delete(item.id)) state.marks.add(item.id);
      const nextIndex = Math.min(state.index + 1, state.visible.length - 1);
      updateResume(state.visible[nextIndex].id);
      highlightResume();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      state.index = Math.max(0, Math.min(state.visible.length - 1, state.index + (event.key === 'ArrowDown' ? 1 : -1)));
      if (state.action === 'Resume') highlightResume();
      else {
        highlightChoices();
        if (event.target.classList.contains('rt-choice')) content.querySelector('.rt-choice.rt-selected')?.focus({ preventScroll: true });
      }
    } else if (event.key === 'Enter' && (event.target.classList.contains('rt-search') || event.target.classList.contains('rt-table-scroll'))) {
      event.preventDefault();
      if (state.action === 'Resume') resumeSelection();
      else if (state.visible[state.index]) choose(state.visible[state.index]);
    }
  }

  /** @returns {HTMLDialogElement} Singleton modal; native close restores the invoker. */
  globalThis.openRnnrTerminal = function openRnnrTerminal({ action = 'New', sessions = [], selectedSession } = {}) {
    const name = ['New', 'All', 'Open', 'Resume', 'Move', 'Attach'].find(value => value.toLowerCase() === String(action).toLowerCase()) || 'New';
    ensureDialog();
    const supplied = Array.isArray(sessions) ? sessions.filter(session => session && typeof session === 'object').map(basicSession) : [];
    state = {
      action: name, sessions: supplied, query: '', index: 0, step: 'session', visible: [], receipt: null,
      sort: 0, sortOn: true, editor: false, marks: new Set(),
      filters: { on: true, attached: false, merged: false, repo: '', agent: '', host: '' }
    };
    if (selectedSession && ['Open', 'Move', 'Attach'].includes(name)) {
      state.chosen = basicSession(selectedSession, 0);
      state.step = 'destination';
    }
    if (name === 'Attach') {
      const item = state.chosen || supplied[0];
      state.receipt = { title: item ? 'Session attachment previewed' : 'No session selected', item, destination: item?.host };
    }
    if (!dialog.open) dialog.showModal();
    render();
    return dialog;
  };
})();
