// Exercise the exact standalone reference that is linked from DESIGN.md.
const assert = require('node:assert/strict');
const { resolve } = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');

const target = pathToFileURL(resolve(process.argv[2])).href;
const examples = {
  available: [/State\s+Available/, /Install & verify/],
  fits: [/Memory\s+Fits/, /qwen3.6:27b/],
  blocked: [/Memory\s+Blocked/, /deepseek-r1:671b/],
  'unknown-fit': [/Memory\s+Unknown fit/, /Run offline verification/],
  downloaded: [/State\s+Downloaded/, /Run offline verification/],
  verified: [/State\s+Verified/, /retest at 32K/],
  ready: [/State\s+Ready/, /Run offline verification/],
  loaded: [/State\s+Ready · loaded/, /Run offline verification/],
  alternate: [/LM Studio · installed/, /Change runtime/],
  'missing-runtime': [/Ollama · missing/, /prepare the runtime/],
  'missing-runtime-only': [/LM Studio · missing/, /Prepare runtime & verify/],
  'needs-weights': [/Review offline verification/, /Review install/],
  passed: [/Ready for offline use/, /Runtime\s+LM Studio/],
  failed: [/Offline check failed/, /Generation timed out\. Weights saved\./, /Retry verification/],
};

async function verifySpacing(page, lastFilterRow) {
  await page.locator(lastFilterRow).waitFor();
  const spacing = await page.evaluate((filterRow) => {
    const bottom = (selector) => document.querySelector(selector).getBoundingClientRect().bottom;
    const top = (selector) => document.querySelector(selector).getBoundingClientRect().top;
    const row = parseFloat(getComputedStyle(document.querySelector('#terminal')).lineHeight);
    const edges = [
      ['.refresh-row', '#filter'],
      [filterRow, '#sort'],
      ['#sort-options', '#legend'],
      ['#legend', '#result-actions'],
      ['#result-actions', '.column-row'],
      ['.column-row', '.result-row'],
    ];
    return edges.map(([before, after]) => Math.round(((top(after) - bottom(before)) / row) * 100) / 100);
  }, lastFilterRow);
  assert.deepEqual(spacing, [1, 1, 1, 1, 1, 0]);
}

async function resumeReference(page, compact) {
  await page.goto(target + '?view=resume');
  const focused = page.locator('.result-row.selected');
  assert.equal(await focused.getAttribute('data-session'), 'web-3');
  assert.match(await focused.locator('.fixed-gutter').innerText(), /↶ ↻/);
  assert.match(await page.locator('#filter').innerText(), /Saved only/);
  if (!compact) await verifySpacing(page, '#filter-disclosure');
  await page.keyboard.press('Tab');
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('Alt+f');
  assert.equal(await focused.getAttribute('data-session'), 'web-3');
  assert.match(await focused.locator('.fixed-gutter').innerText(), /✓/);
  if (!compact) await verifySpacing(page, '#filter-options');
  assert.match(await page.locator('#filter-options').innerText(), /⌃F/);
  await page.keyboard.press('Control+y');
  assert.equal(await focused.getAttribute('data-session'), 'web-3');
  assert.match(await page.locator('#sort').innerText(), /Last turn/);
  await page.keyboard.press('Control+s');
  assert.match(await page.locator('#sort').innerText(), /Sort paused/);
  await page.keyboard.press('Alt+f');
  assert.equal(await page.locator('#filter-options').isVisible(), false);
  for (const [agent, id, glyph] of [['opencode', 'api-7', 'OC'], ['aider', 'web-6', 'AD']]) {
    await page.locator('#query').fill(agent);
    assert.equal(await focused.getAttribute('data-session'), id);
    assert.ok((await focused.textContent()).includes(glyph));
    await page.keyboard.press('Enter');
    await page.keyboard.press('Escape');
    assert.equal(await focused.getAttribute('data-session'), id);
  }
  await page.locator('#query').fill('responsive navigation');
  assert.equal(await focused.getAttribute('data-session'), 'web-1');
  await page.keyboard.press('Control+x');
  assert.equal(await page.locator('#query').inputValue(), 'responsive navigation');
  await page.keyboard.press('Enter');
  await page.keyboard.press('Escape');
  assert.equal(await focused.getAttribute('data-session'), 'web-1');
  if (compact) {
    for (const id of ['refresh-gap', 'filter-gap', 'sort-gap', 'legend-gap', 'results-gap']) {
      assert.equal(await page.locator('#' + id).isVisible(), false);
    }
    assert.equal(await page.locator('#right-edge').isVisible(), true);
    const before = await focused.locator('.fixed-gutter').boundingBox();
    await page.locator('#table').hover();
    await page.mouse.wheel(0, 210);
    await page.locator('#left-edge').waitFor({ state: 'visible' });
    assert.equal((await focused.locator('.fixed-gutter').boundingBox()).x, before.x);
  }
}

async function selectModelScenario(page, compact, scenario) {
  if (compact) await page.keyboard.press('F6');
  await page.locator('#scenario').selectOption(scenario);
  if (compact) await page.keyboard.press('F6');
}

async function modelReference(page, compact) {
  await page.goto(target + '?view=full');
  await selectModelScenario(page, compact, 'normal');
  if (!compact) await verifySpacing(page, '#filter-actions');
  const columns = page.locator('[role="columnheader"]');
  const titles = (await columns.allTextContents()).map((title) => title.trim().replace(/ [↑↓]$/, ''));
  const benchmarks = await page.locator('#native-picker-data').textContent();
  for (const [, title] of JSON.parse(benchmarks).benchmarks) {
    assert.ok(titles.includes(title.toUpperCase()), title);
  }
  assert.ok(!titles.includes('ACTION'));
  assert.ok(titles.includes('STATUS'));
  assert.ok((await page.locator('#rows .fixed-gutter > :last-child').allTextContents())
    .every((value) => ['○', '↓', '◇', '●', '↻'].includes(value)));
  assert.equal(
    await page.locator('.model-controls-panel').evaluate(
      (panel) => getComputedStyle(panel).backgroundColor,
    ),
    'rgb(25, 30, 37)',
  );
  assert.match(await page.locator('#result-actions').innerText(), /⌥I Install.*⌥V Verify/s);
  assert.match(
    await page.locator('#legend').textContent(),
    /● ready.*◇ verified.*↓ downloaded.*○ available.*↻ in progress/s,
  );
  assert.doesNotMatch(
    await page.locator('#native-picker-controls').innerText(),
    /Hide models that won’t fit|All models|Pause filters|Edit filters|Hide filters/i,
  );
  const clear = page.getByRole('button', { name: /^⌃F Clear/ });
  const resetFilters = page.getByRole('button', { name: /^⌃X Reset/ });
  await clear.waitFor({ state: 'visible', timeout: 5000 });
  assert.equal(await resetFilters.isVisible(), true);
  const filterActions = page.locator('#filter-actions .native-picker-line');
  assert.equal(await filterActions.count(), 1);
  assert.match(await filterActions.textContent(), /⌃F Clear.*⌃X Reset/);
  const filterHeading = page.locator('#filter .native-picker-line > span').first();
  const sortHeading = page.locator('#sort .native-picker-line > span').first();
  assert.equal(await filterHeading.textContent(), 'FILTER');
  assert.equal(await sortHeading.textContent(), 'SORT');
  const filters = (await page.locator('#filter-options .native-picker-line').allTextContents()).join(' ');
  assert.match(filters, /Memory: ✓.*SWE-bench\s+Pro/s);
  const activeFilters = page.locator('#filter-options button.native-current');
  assert.deepEqual(await activeFilters.allTextContents(), ['⌃G Memory: ✓', '⌃B Benchmark: SWE-bench Pro']);
  assert.equal(await page.locator('#filter-options button').count(), 4);
  const headingStyle = (element) => {
    const style = getComputedStyle(element);
    return [style.color, style.backgroundColor, style.textDecorationLine, style.fontWeight];
  };
  const legendStyle = await page.locator('.legend-heading').evaluate(headingStyle);
  assert.deepEqual(await filterHeading.evaluate(headingStyle), legendStyle);
  assert.deepEqual(await sortHeading.evaluate(headingStyle), legendStyle);
  const shortcuts = page.locator('#filter-actions button, #sort-options button');
  const captions = await shortcuts.allTextContents();
  if (!compact) {
    assert.deepEqual(captions, ['⌃F Clear filters', '⌃X Reset filters', '⌃Y Next sort', '⌃S Pause sort']);
  } else {
    assert.deepEqual(captions.map((caption) => caption.split(' ').slice(0, 2).join(' ')), [
      '⌃F Clear', '⌃X Reset', '⌃Y Next', '⌃S Pause',
    ]);
  }
  for (const shortcut of await shortcuts.all()) {
    assert.deepEqual(await shortcut.evaluate(headingStyle), ['rgb(242, 245, 244)', 'rgba(0, 0, 0, 0)', 'none', '700']);
  }
  assert.match(await page.locator('#filter-options').innerText(), /⌃T State.*⌃R Runtime.*⌃G Memory.*⌃B Benchmark/s);
  const unknown = page.locator('[data-model*="Flash-Next"] .fitcell');
  const sortChoices = page.locator('#sort-choices');
  const activeChoice = sortChoices.locator('.native-current');
  await activeChoice.waitFor({ state: 'attached' });
  const sortLabels = (await sortChoices.locator('.native-picker-line').allTextContents()).join(' ').replace(/\s+/g, ' ');
  assert.match(sortLabels, /SWE-bench Pro ↓ Size ↑ Name ↑ Readiness ↓/);
  for (const [, title] of JSON.parse(benchmarks).benchmarks) assert.ok(sortLabels.includes(title + ' ↓'), title);
  assert.equal(await activeChoice.textContent(), 'SWE-bench Pro ↓');
  for (const choice of [activeChoice, activeFilters.first()]) {
    assert.deepEqual(await choice.evaluate(headingStyle), ['rgb(86, 220, 233)', 'rgba(0, 0, 0, 0)', 'none', '700']);
  }
  assert.equal(await page.locator('[data-sort-key="swe-bench-pro"]').innerText(), 'SWE-BENCH PRO ↓');
  assert.equal(await page.locator('[aria-sort="descending"]').count(), 1);
  const sortIndicator = page.locator('[aria-sort] .sort-indicator');
  assert.deepEqual(
    await sortIndicator.evaluate((element) => {
      const style = getComputedStyle(element);
      return [style.color, style.backgroundColor, style.fontWeight];
    }),
    ['rgb(242, 245, 244)', 'rgb(0, 95, 96)', '700'],
  );
  assert.match(await page.locator('#rows .result-row').first().getAttribute('data-model'), /Flash-Next/);
  assert.equal(await unknown.textContent(), '✓');
  assert.equal(await page.locator('[data-model="gpt-oss:120b"]').count(), 0);
  assert.equal(await page.evaluate(() => window.modelPreview.state().benchmark), 'swe-bench-pro');
  await page.keyboard.press('Control+b');
  assert.match(await page.locator('[data-model="gpt-oss:120b"] .score-livebench-coding').innerText(), /60\.2/);
  assert.equal(await page.evaluate(() => window.modelPreview.state().fit), 'fits');
  await resetFilters.click();
  assert.equal(await page.locator('[data-model="gpt-oss:120b"]').count(), 0);
  assert.equal(await page.locator('[data-model="deepseek-r1:671b"]').count(), 0);
  await page.keyboard.press('Control+f');
  assert.equal(await page.locator('[data-model="deepseek-r1:671b"]').count(), 1);
  assert.deepEqual(await page.evaluate(() => {
    const { state, runtime, fit, benchmark } = window.modelPreview.state();
    return [state, runtime, fit, benchmark];
  }), ['all', 'all', 'all', 'all']);
  await page.keyboard.press('Control+f');
  assert.equal(await page.locator('[data-model="deepseek-r1:671b"]').count(), 1);
  const search = page.locator('#query');
  await search.fill('Flash-Next');
  await page.keyboard.press('Control+x');
  await clear.click();
  assert.equal(await search.inputValue(), 'Flash-Next');
  assert.match(await page.locator('.result-row.selected').getAttribute('data-model'), /Flash-Next/);
  assert.equal(await page.locator('[aria-sort="descending"]').count(), 1);
  await search.fill('');
  const before = await page.locator('#query').inputValue();
  await page.keyboard.press('Control+s');
  assert.equal(await page.locator('[aria-sort]').count(), 0);
  assert.equal(await page.locator('.sort-indicator').count(), 0);
  await activeChoice.waitFor({ state: 'detached' });
  assert.match(await sortChoices.innerText(), /SWE-bench Pro ↓/);
  assert.equal(await page.locator('[data-sort-key="swe-bench-pro"]').innerText(), 'SWE-BENCH PRO');
  assert.doesNotMatch(await page.locator('#sort').innerText(), /Snapshot order/);
  assert.equal(await page.locator('#query').inputValue(), before);
  await page.keyboard.press('Control+y');
  assert.equal(await page.locator('[data-sort-key="size"]').getAttribute('aria-sort'), 'ascending');
  assert.equal(await page.locator('[data-sort-key="size"]').innerText(), 'SIZE GB ↑');
  assert.equal(await sortIndicator.textContent(), '↑');
  await activeChoice.filter({ hasText: 'Size ↑' }).waitFor({ state: 'attached' });
  assert.equal(await activeChoice.textContent(), 'Size ↑');
  assert.deepEqual((await columns.allTextContents()).map((title) => title.trim().replace(/ [↑↓]$/, '')), titles);
  const select = page.locator('#scenario');
  const modal = page.locator('#overlay');
  const actions = modal.locator('.modal-actions');
  await page.keyboard.press('Alt+p');
  assert.match(await modal.innerText(), /Model actions.*No model actions in progress/s);
  assert.equal(await page.locator('#result-actions .progress-label').textContent(), 'View progress');
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#query').inputValue(), before);
  if (compact) await page.keyboard.press('F6');
  await select.selectOption('activity');
  if (compact) await page.keyboard.press('F6');
  await page.keyboard.press('Alt+p');
  assert.match(await modal.innerText(), /↻ Downloading.*Layer 42%.*↻ Verifying offline.*Loading model/s);
  await page.keyboard.press('Escape');
  assert.equal(await modal.isVisible(), false);
  assert.equal(await select.locator('#review-examples option').count(), Object.keys(examples).length);
  for (const [name, patterns] of Object.entries(examples)) {
    if (compact) await page.keyboard.press('F6');
    await select.selectOption('review-' + name);
    for (const expected of patterns) assert.match(await modal.innerText(), expected, name);
    assert.doesNotMatch(await actions.innerText(), /Details|Load this pair|Use as default/i);
    assert.equal(
      await modal
        .locator('.modal-hint')
        .evaluate(
          (hint) =>
            parseFloat(getComputedStyle(hint).paddingTop) ===
            parseFloat(getComputedStyle(hint).getPropertyValue('--line')),
        ),
      true,
    );
    if (name === 'blocked') {
      const markers = [
        modal.locator('dd.red'),
        page.locator('[data-model="deepseek-r1:671b"] .fitcell .red'),
        page.locator('#memory-legend .red'),
      ];
      for (const marker of markers) {
        assert.equal(await marker.evaluate((el) => getComputedStyle(el).color), 'rgb(243, 141, 152)');
      }
      assert.equal(await actions.locator('button').count(), 1);
    } else if (name === 'fits') {
      assert.equal(await modal.locator('dd.green').innerText(), 'Fits');
      assert.equal(await page.locator('[data-model="qwen3.6:27b"] .fitcell').textContent(), '✓');
    } else if (name === 'unknown-fit') {
      assert.equal(await modal.locator('dd.hint').innerText(), 'Unknown fit');
      assert.equal(await unknown.textContent(), '?');
    }
    if (name === 'alternate') {
      await actions.getByRole('button', { name: 'Change runtime' }).click();
      assert.match(await modal.innerText(), /mlx-vlm · installed/);
    }
    if (name === 'failed') {
      await page.keyboard.press('Enter');
      assert.match(await modal.innerText(), /Review offline verification/);
    }
    await page.keyboard.press('Escape');
    assert.equal(await modal.isVisible(), false);
  }
  await page.goto(target + '?example=available');
  assert.match(await modal.innerText(), /State\s+Available/);
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Ready for offline use/);
  assert.equal(await actions.locator('button').count(), 1);
  await page.keyboard.press('Enter');
  assert.equal(await modal.isVisible(), false);
  assert.equal(await page.locator('.result-row.selected').getAttribute('data-model'), 'athene-v2:72b');
}

async function modelOverview(page) {
  await page.goto(target);
  const query = page.locator('#query');
  const modal = page.locator('#overlay');
  const actions = modal.locator('.modal-actions');
  const focused = modal.locator('button.selected');

  await query.fill('Qwen3.8-27B-8bit');
  const readyModel = await page.locator('.result-row.selected').getAttribute('data-model');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Status\s+Ready/);
  assert.match(await focused.innerText(), /Back/);
  assert.match(await actions.innerText(), /Verify again/);
  assert.doesNotMatch(await actions.innerText(), /Install/);
  assert.equal(await modal.locator('dt').count(), 4);
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Technical details.*Publisher benchmarks/s);
  await page.keyboard.press('Escape');
  assert.match(await focused.innerText(), /Technical details/);
  await page.keyboard.press('Escape');
  assert.equal(await query.inputValue(), 'Qwen3.8-27B-8bit');
  assert.equal(await page.locator('.result-row.selected').getAttribute('data-model'), readyModel);

  await query.fill('athene-v2:72b');
  const table = page.locator('#table');
  assert.equal(await page.locator('#model-pan-hint').isVisible(), true);
  await page.keyboard.press('ArrowRight');
  assert.match(await table.getAttribute('class'), /has-left/);
  await page.keyboard.press('ArrowLeft');
  assert.doesNotMatch(await table.getAttribute('class'), /has-left/);
  assert.equal(await query.inputValue(), 'athene-v2:72b');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Status\s+Available/);
  assert.match(await focused.innerText(), /Install/);
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Weights\s+47\.0 GB, download required/);
  assert.match(await modal.innerText(), /Offline check\s+No successful check recorded/);
  assert.match(await modal.innerText(), /Artifact source\s+https:\/\/ollama\.com\/library\/athene-v2\/tags/);
  const panel = modal.locator('.modal-content');
  if (await panel.evaluate(el => el.scrollHeight > el.clientHeight)) {
    await page.keyboard.press('PageDown');
    assert.ok(await panel.evaluate(el => el.scrollTop > 0));
  }
  await page.keyboard.press('Escape');
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Review install/);
  await page.keyboard.press('Escape');
  assert.match(await focused.innerText(), /Install/);
  await page.keyboard.press('Escape');
  assert.equal(await query.inputValue(), 'athene-v2:72b');

  await query.fill('gpt-oss:120b');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Status\s+Downloaded/);
  assert.match(await focused.innerText(), /Verify offline/);
  await page.keyboard.press('Escape');

  await query.fill('deepseek-r1:671b');
  await page.keyboard.press('Enter');
  assert.match(await modal.innerText(), /Memory\s+Insufficient memory/);
  assert.match(await focused.innerText(), /Back/);
  assert.doesNotMatch(await actions.innerText(), /Verify|Install/);
  await page.keyboard.press('Escape');
}

async function modelManagementActivity(page, compact) {
  await page.goto(target + '?view=full');
  await selectModelScenario(page, compact, 'activity');
  const query = page.locator('#query');
  const actions = page.locator('#result-actions');
  const modal = page.locator('#overlay');
  const selectedAction = modal.locator('.modal-actions .selected');

  for (const [model, phase, detail] of [
    ['athene-v2:72b', 'Downloading', 'Layer 42%'],
    ['mlx-community/Qwen3.8-27B-8bit', 'Verifying offline', 'Loading model'],
  ]) {
    await query.fill(model);
    const selected = page.locator('.result-row.selected');
    assert.equal(await selected.getAttribute('data-model'), model);
    assert.equal(await selected.getByLabel('In progress').textContent(), '↻');
    assert.match(await actions.getByRole('button', { name: /Manage/ }).innerText(), /Manage/);
    assert.match(await actions.getByRole('button', { name: /Clear search/ }).innerText(), /Clear search/);

    await page.keyboard.press('Enter');
    assert.match(await modal.locator('dd.amber').innerText(), new RegExp('↻ ' + phase));
    assert.match(await selectedAction.innerText(), /View progress/);
    assert.doesNotMatch(await modal.locator('.modal-actions').innerText(), /Install|Verify again/);
    await page.keyboard.press('Enter');
    assert.match(await modal.innerText(), new RegExp('Model progress.*' + detail, 's'));
    await page.keyboard.press('Escape');
    assert.match(await selectedAction.innerText(), /View progress/);
    await page.keyboard.press('Escape');
    assert.equal(await query.inputValue(), model);
    assert.equal(await selected.getAttribute('data-model'), model);
    await page.keyboard.press('Escape');
    assert.equal(await query.inputValue(), '');
    assert.equal(await modal.isVisible(), false);
  }
}

async function managementExamples(page) {
  const cases = [
    ['devstral-small-2:24b', /↻ Downloading \(Layer 42%\)/, /View progress/],
    ['qwen3.6:27b', /↻ Verifying offline \(Loading model\)/, /View progress/],
    ['athene-v2:72b', /Status\s+Available/, /Install/],
    ['gpt-oss:120b', /Status\s+Downloaded/, /Verify offline/],
    ['mlx-community/Qwen3.5-122B-A10B-4bit', /Status\s+Verified/, /Verify offline/],
    ['mlx-community/Qwen3.8-27B-8bit', /Status\s+Ready/, /Back/],
    ['gpt-oss:20b', /Status\s+Ready \(loaded\)/, /Back/],
    ['deepseek-r1:671b', /Memory\s+Insufficient memory/, /Back/],
    ['nace-ai/Qwen3.8-Flash-Next-MLX-4bit', /Memory\s+Unknown fit/, /Verify offline/],
    ['lmstudio-community/Qwen3-Coder-Next-MLX-6bit', /Runtime\s+mlx-vlm \(missing\)/, /Install/],
  ];
  await page.goto(target + '?view=full');
  await page.locator('.result-row.selected').waitFor();
  assert.equal(await page.locator('#scenario').inputValue(), 'management');
  const modal = page.locator('#overlay');
  const rows = page.locator('#rows .result-row');
  assert.deepEqual(await rows.evaluateAll((entries) => entries.map((row) => row.dataset.model)),
    cases.map(([model]) => model));
  const colors = {
    '○': 'rgb(140, 153, 157)', '↓': 'rgb(237, 189, 104)', '↻': 'rgb(237, 189, 104)',
    '◇': 'rgb(202, 154, 246)', '●': 'rgb(130, 223, 155)',
    '✓': 'rgb(130, 223, 155)', '✕': 'rgb(243, 141, 152)', '?': 'rgb(140, 153, 157)',
  };
  const appearance = (elements) => elements.map((el) => [el.textContent, getComputedStyle(el).color]);
  const markers = ['↻', '↻', '○', '↓', '◇', '●', '●', '○', '↓', '○'];
  assert.deepEqual(await page.locator('.in-progress .model-detail').evaluateAll(appearance),
    cases.slice(0, 2).map(([model]) => [model, colors['↻']]));
  const backgrounds = () => rows.evaluateAll(entries => entries.slice(0, 3).map(row =>
    [row, row.querySelector('.fixed-gutter')].map(el => getComputedStyle(el).backgroundColor)));
  const activeFill = ['rgb(57, 48, 37)', 'rgb(57, 48, 37)'];
  const focusedActiveFill = ['rgb(103, 72, 31)', 'rgb(103, 72, 31)'];
  assert.deepEqual((await backgrounds()).slice(0, 2), [focusedActiveFill, activeFill]);
  await page.keyboard.press('ArrowDown');
  assert.deepEqual((await backgrounds()).slice(0, 2), [activeFill, focusedActiveFill]);
  await page.keyboard.press('ArrowDown');
  assert.deepEqual(await backgrounds(), [activeFill, activeFill, ['rgb(0, 95, 96)', 'rgb(0, 95, 96)']]);
  const progress = page.locator('#result-actions [data-action="progress"]');
  assert.equal((await progress.innerText()).trim(), '⌥P View progress');
  await page.locator('#query').fill('athene');
  assert.equal(await page.locator('.in-progress').count(), 0);
  await progress.click();
  assert.match(await modal.innerText(), /devstral-small-2:24b.*qwen3.6:27b/s);
  await page.keyboard.press('Escape');
  await page.locator('#query').fill('');
  assert.deepEqual(await rows.locator('.fixed-gutter > :last-child').evaluateAll(appearance),
    markers.map((icon) => [icon, colors[icon]]));
  for (const [icon, color] of await rows.locator('.fitcell > span').evaluateAll(appearance)) {
    assert.equal(color, colors[icon], icon);
  }
  const legend = page.locator('#legend .legend-items > span > span');
  assert.deepEqual(await legend.evaluateAll(appearance),
    ['●', '◇', '↓', '○', '↻', '✓', '✕', '?'].map((icon) => [icon, colors[icon]]));
  const focused = page.locator('.result-row.selected');
  for (const [model, status, action] of cases) {
    assert.equal(await focused.getAttribute('data-model'), model);
    await page.keyboard.press('Enter');
    await modal.waitFor({ state: 'visible' });
    assert.equal(await modal.locator('h2').innerText(), model);
    assert.match(await modal.innerText(), status);
    assert.match(await modal.locator('.modal-actions .selected').innerText(), action);
    await page.keyboard.press('Escape');
    assert.equal(await modal.isVisible(), false);
    assert.equal(await focused.getAttribute('data-model'), model);
    await page.keyboard.press('ArrowDown');
  }
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const [width, height] of [
      [1360, 900],
      [320, 330],
    ]) {
      const page = await browser.newPage({ viewport: { width, height } });
      const errors = [];
      const network = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.route(/https?:\/\//, (route) => {
        network.push(route.request().url());
        return route.abort();
      });
      await resumeReference(page, width < 600);
      if (width < 600) await page.setViewportSize({ width, height: 440 });
      await modelReference(page, width < 600);
      await modelOverview(page);
      await modelManagementActivity(page, width < 600);
      await managementExamples(page);
      assert.deepEqual(errors, []);
      assert.deepEqual(network, []);
      await page.close();
    }
    const tall = await browser.newPage({ viewport: { width: 360, height: 980 } });
    await tall.goto(target + '?view=resume');
    await verifySpacing(tall, '#filter-disclosure');
    await tall.keyboard.press('Alt+f');
    await verifySpacing(tall, '#filter-options');
    await tall.goto(target + '?view=full');
    await verifySpacing(tall, '#filter-actions');
    await tall.close();
    const live = await browser.newPage({viewport: {width: 960, height: 760}});
    await live.clock.install();
    await live.goto(target);
    await selectModelScenario(live, false, 'activity');
    await live.locator('#query').fill('athene');
    await live.keyboard.press('Alt+p');
    const monitor = live.locator('#overlay');
    assert.match(await monitor.innerText(), /Checksum 1 of 4/);
    await live.clock.fastForward(6500);
    assert.match(await monitor.innerText(), /Layer 76%/);
    assert.match(await monitor.innerText(), /Checksum 3 of 4/);
    assert.match(await monitor.innerText(), /Generating a test response/);
    await live.keyboard.press('Control+u');
    assert.equal(await monitor.locator('#progress-refresh').innerText(), '⌃U refresh now');
    await live.clock.fastForward(30000);
    assert.match(await monitor.innerText(), /No model actions in progress/);
    await live.keyboard.press('Escape');
    assert.equal(await live.locator('#query').inputValue(), 'athene');
    assert.equal(await live.locator('.result-row.selected [aria-label="Ready"]').textContent(), '●');
    await live.close();
    console.log('Picker reference passed at normal, narrow and short sizes');
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
