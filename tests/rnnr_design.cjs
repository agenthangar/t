const assert = require('node:assert/strict');
const { chromium } = require('playwright');

const fs = require('node:fs/promises');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const artifacts = path.join(root, 'artifacts/design/rnnr');
const preview = 'http://rnnr.invalid/design-preview/palettes.html';

async function servePreview(context, failures) {
  // Serve the checkout in memory. All other destinations require an explicit fixture.
  await context.route('**/*', async route => {
    const url = new URL(route.request().url());
    const file = path.resolve(root, '.' + url.pathname);
    if (url.origin === 'http://rnnr.invalid' && (file.startsWith(path.join(root, 'design-preview') + path.sep) ||
        file === path.join(root, 'apps/rnnr/Resources/fox-31.png'))) {
      try { await route.fulfill({path:file}); return; }
      catch (error) { failures.push(error.message); }
    } else { failures.push('Unexpected request: ' + url.pathname); }
    await route.abort();
  });
}

async function comparePalettes(page, width) {
  await page.goto(preview);
  await page.locator('.session-entry').first().waitFor({timeout:5000});
  const fit = () => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  assert.equal(await fit(), true, 'palette comparison must fit ' + width);
  const reference = page.locator('.nightr-reference');
  assert.ok(await reference.evaluate(image => image.complete && image.naturalWidth > 0));
  for (const name of ['umber', 'nightr', 'slate']) {
    const palette = page.locator('.choice[data-palette=' + name + ']');
    await palette.focus();
    await page.keyboard.press('Enter');
    assert.equal(await palette.getAttribute('aria-pressed'), 'true');
    assert.equal(new URL(page.url()).searchParams.get('palette'), name);
    assert.equal(await page.locator('html').getAttribute('data-palette'), name);
  }
  await page.getByLabel('Side index').check({force:true});
  assert.equal(await page.getByLabel('Side index').isChecked(), true);
  await page.getByRole('link', {name:'Sample snapshot'}).click();
  await page.locator('.session-entry').first().waitFor();
  await page.getByRole('link', {name:/Midnight Slate/}).click();
  await page.locator('.session-entry').first().waitFor();
  assert.deepEqual(await page.locator('.pane-label').allTextContents(), ['Light','Dark']);
  assert.equal(await page.locator('.pane[data-appearance=light]').count(), 1);
  assert.equal(await page.locator('.session-entry').count(), 6);
  assert.equal(await fit(), true, 'light and dark comparison must fit ' + width);
  await page.setViewportSize({width:1024,height:900});
  const panes = await page.locator('.pane').evaluateAll(items => items.map(item => item.getBoundingClientRect().x));
  assert.ok(panes[0] < panes[1]);
  assert.equal(await fit(),true);
  await page.locator('main').screenshot({path:path.join(artifacts, 'palette-comparison.png')});
  await page.getByRole('link', {name:'Compare with Nightr'}).click();
  await reference.waitFor();
  await page.setViewportSize({width,height:800});
}

async function check(browser, appearance, width) {
  const context = await browser.newContext({ viewport: { width, height: 800 }, serviceWorkers: 'block' });
  const page = await context.newPage();
  const failures = [];
  page.on('pageerror', error => failures.push(error.message));
  try {
    await servePreview(context, failures);
    await comparePalettes(page, width);
    await page.goto(preview + '?appearance=' + appearance + '&sessions=current');
    await page.locator('.session-entry').first().waitFor();
    const update = page.getByRole('button', {name:'Refresh now'});
    await page.route('**/sample-snapshot.json', route => route.fulfill({status:503,body:'Unavailable'}));
    await update.click();
    await page.getByText('Cached data. Refresh failed', {exact:true}).waitFor();
    assert.equal(await page.locator('.session-entry').count(), 3);
    await page.unroute('**/sample-snapshot.json');
    await update.click();
    await page.getByText('Cached data. Check time unknown', {exact:true}).waitFor();
    const stacked = await page.locator('.session-entry').first().evaluate(el => {
      const box = selector => el.querySelector(selector).getBoundingClientRect();
      return box('.session-tool').left < box('.session-id').left &&
        box('.session-id').bottom <= box('.session-name').top &&
        box('.session-attachment').right <= box('.session-name').left;
    });
    assert.equal(stacked, true, 'Agent on the left, session ID above the conversation title');
    const terminal = page.locator('#rnnr-terminal');
    for (const name of ['New','All','Open','Resume']) {
      if (name !== 'New') await page.locator('.terminal-actions summary').click();
      await page.locator('[data-command="' + name + '"]').click();
      assert.equal(await terminal.getAttribute('data-action'), name.toLowerCase());
      await terminal.press('Escape');
      await terminal.waitFor({state:'hidden'});
    }
    const geometry = await page.locator('.session-entry .session-pr').evaluateAll(badges => badges.map(badge => {
      const glyph = badge.firstElementChild.getBoundingClientRect();
      const number = badge.lastElementChild.getBoundingClientRect();
      return [glyph.x, number.x, glyph.y + glyph.height / 2 - number.y - number.height / 2];
    }));
    for (const [iconX, numberX, baseline] of geometry) {
      assert.equal(iconX, geometry[0][0]);
      assert.equal(numberX, geometry[0][1]);
      assert.equal(baseline, 0);
    }
    const prUrl = 'https://github.com/example/repo/pull/23';
    await page.context().route(prUrl, route=>route.fulfill({body:'Pull request'}));
    const popup = page.waitForEvent('popup');
    await page.getByRole('link',{name:/PR #23/}).locator('.pr-icon').click();
    const prTab = await popup;
    await prTab.waitForURL(prUrl);
    await prTab.close();
    assert.equal(await page.locator('dialog[open]').count(),0);
    const toggle = page.locator('.quiet-filter-toggle');
    assert.equal(await page.locator('.multi-filters').isVisible(),false);
    const firstRowTop = await page.locator('.session-entry').first().evaluate(el => el.getBoundingClientRect().top);
    await toggle.click();
    assert.equal(await page.locator('.session-entry').first().evaluate(el => el.getBoundingClientRect().top), firstRowTop);
    async function choose(group, values) {
      await page.locator('[data-filter-key="'+group+'"]').click();
      const section = page.locator('[data-choices="'+group+'"]');
      for (const name of values) await section.getByRole('checkbox',{name,exact:true}).check();
    }
    assert.equal(await page.getByRole('button',{name:'Marker legend'}).count(),0);
    assert.equal(await page.locator('[data-choices="PR"] label .pr-icon').count(),7);
    await choose('Agent',['Claude','Codex']);
    assert.equal(await page.locator('.session-entry').count(),2);
    await choose('PR',['Merged','Open']);
    await choose('Status',['In progress']);
    assert.equal(await page.locator('.session-entry').count(),1);
    await choose('Status',['Unattached']);
    await choose('Repo',['example','other']);
    assert.equal(await page.locator('.session-entry').count(),2);
    await page.getByRole('button',{name:'Done',exact:true}).click();
    assert.equal(await page.locator('.multi-filters').isVisible(),false);
    assert.equal(await toggle.innerText(),'Filters (8)');
    assert.equal(await page.locator('.session-attachment').first().getAttribute('data-tooltip'),'Unattached');
    assert.equal(await page.locator('.session-progress').first().getAttribute('data-tooltip'),'In progress');
    assert.equal(await page.locator('.pr-icon[data-state="merged"]').first().innerText(),'↴');
    assert.equal(await page.locator('.pr-icon[data-state="open"]').first().innerText(),'○');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.equal(await page.locator('.host-status summary').innerText(),'mini, mac unavailable');
    await page.locator('.host-status summary').click();
    assert.deepEqual(await page.locator('.host-menu li').allInnerTexts(), ['mini', 'mac']);
    assert.equal(await page.locator('[data-command="Move"]').count(), 0);
    await page.locator('.preview-switch button').last().click();
    const picks = [{cancelled:true}, {error:'Choose the root folder of a Git checkout.'},
      {value:'/worktrees/demo'}, {value:'/worktrees/demo'}, {value:'/projects/demo'}];
    const codexCalls = [];
    let installState = 'installed', connectionState = 'connected';
    const provisioned = [];
    let finishInstall;
    const installPending = new Promise(resolve => { finishInstall = resolve; });
    await page.route('**/setup-verify', async route => {
      const {operation, value} = route.request().postDataJSON();
      let json = {error:'Verification failed.'};
      if (operation.startsWith('codex-')) {
        codexCalls.push(operation);
        json = {state:operation === 'codex-detect' ? installState : connectionState};
      }
      if (operation === 'folder' && !value) json = picks.shift() || {folder:'/code',paths:['/code/nested/repo2','/code/repo1']};
      if (operation === 'folder' && value === '/code') json = {folder:'/code',paths:['/code/nested/repo2','/code/repo1']};
      if (operation === 'folder' && value === '/code/app') json = {value};
      if (operation === 'remote' && ['https://example.test/demo.git','https://example.test/keep.git'].includes(value)) json = {value};
      if (operation === 'host' && value === 'mini.local') json = {value};
      if (operation === 'host' && value === 'build.local') json = {value,missing:true};
      if (operation === 'install-host' && value === 'build.local') {
        provisioned.push(value);
        await installPending;
        json = {value};
      }
      if (operation === 'host' && value === 'offline.local') json = {error:'SSH login failed.'};
      if (operation === 'host' && value === 'test.example') json = {error:'SSH connected, but rnnr could not run.'};
      await route.fulfill({json,status:json.error ? 422 : 200});
    });
    const installer = page.frameLocator('#installer-preview');
    const next = installer.locator('#next');
    async function assertActionAligned(label) {
      const action = installer.getByRole('button', { name: label, exact: true });
      const right = element => element.getBoundingClientRect().right;
      const difference = await action.evaluate(right) - await installer.locator('#next').evaluate(right);
      assert.ok(Math.abs(difference) <= 1, label + ' should align with Continue');
    }
    async function assertAgentChecklist(agent, installed, connected = false) {
      const rows = installer.getByRole('list', {name:'Agent setup checklist'}).getByRole('listitem');
      const checks = [[agent, installed, 'Installed', 'Not installed'], ['rnnr connection', connected, 'Connected', 'Not connected']];
      assert.equal(await rows.count(), 2);
      for (const [index, [label, ok, success, pending]] of checks.entries()) {
        const row = rows.nth(index);
        const status = row.locator('[data-ok]');
        assert.equal(await row.textContent(), label + (ok ? success : pending));
        const style = await status.evaluate(el => ({
          color: getComputedStyle(el).color, glyph: getComputedStyle(el,'::before').content
        }));
        const colors = appearance === 'dark' ? ['rgb(255, 174, 159)', 'rgb(133, 221, 171)'] : ['rgb(159, 48, 45)', 'rgb(24, 99, 65)'];
        assert.equal(style.color, colors[Number(ok)]);
        assert.match(style.glyph, ok ? /✓/ : /×/);
      }
      assert.equal(await next.isEnabled(), connected);
    }
    const skip = installer.locator('#skip');
    const reason = installer.locator('footer #continue-reason');
    const agentChoice = name => installer.getByRole('checkbox', {name:new RegExp('Connect ' + name)});
    // Exercise the default live route with isolated backend responses.
    await next.click();
    await agentChoice('Codex').check();
    await next.click();
    await installer.getByText('Connected', {exact:true}).waitFor();
    await assertAgentChecklist('Codex CLI', true, true);
    assert.deepEqual(codexCalls.splice(0), ['codex-detect','codex-connect']);
    await installer.locator('#reset').click();
    installState = 'missing';
    connectionState = 'installFailed';
    await next.click();
    await agentChoice('Codex').check();
    await next.click();
    const installCodex = installer.getByRole('button', {name:'Install Codex CLI', exact:true});
    await installCodex.click();
    await installer.getByText('Codex CLI installation could not be verified. Try installing again.').waitFor();
    await assertAgentChecklist('Codex CLI', false);
    connectionState = 'connected';
    await installCodex.click();
    await installer.getByText('Connected', {exact:true}).waitFor();
    assert.deepEqual(codexCalls.splice(0), ['codex-detect','codex-install','codex-install']);
    await installer.locator('#scenario').selectOption('Fresh install');
    for (const name of ['Codex', 'Claude Code', 'Cursor']) {
      await next.click();
      assert.equal(await next.isDisabled(), true);
      assert.equal(await reason.innerText(), 'To enable Continue, select Codex, Claude Code, or Cursor.');
      assert.equal(await next.getAttribute('aria-describedby'), 'continue-reason');
      await agentChoice(name).check();
      assert.equal(await reason.isVisible(), false);
      await next.click();
      assert.equal(await reason.innerText(), 'Setup requires one connected agent. Connect ' + name + ' to continue.');
      assert.equal(await skip.isVisible(), false);
      await installer.getByRole('button',{name:'Install ' + (name === 'Codex' ? 'Codex CLI' : name),exact:true}).click();
      if (name !== 'Codex') {
        assert.equal(await next.isDisabled(), true);
        await installer.locator('#back').click();
        await agentChoice(name).uncheck();
        assert.equal(await next.isDisabled(), true);
        await agentChoice(name).check();
        await next.click();
        await installer.getByRole('button',{name:'Connect ' + name,exact:true}).click();
      }
      assert.equal(await reason.isVisible(), false);
      assert.equal(await next.getAttribute('aria-describedby'), null);
      await next.click();
      assert.equal(await installer.locator('h1').innerText(),'rnnr is ready');
      await installer.locator('#reset').click();
    }
    for (const [scenario, action] of [['Sign-in needed','Check Again'], ['Legacy integration','Update Integration']]) {
      await installer.locator('#scenario').selectOption(scenario);
      await next.click();
      await agentChoice('Codex').check();
      await next.click();
      await assertAgentChecklist('Codex CLI', true);
      await installer.getByRole('button', {name:action, exact:true}).click();
      await assertAgentChecklist('Codex CLI', true, true);
    }
    await installer.locator('#scenario').selectOption('Already configured');
    await next.click();
    await next.click();
    await assertAgentChecklist('Codex CLI', true, true);
    await installer.locator('#scenario').selectOption('Runtime missing');
    assert.equal(await next.isDisabled(), true);
    assert.match(await installer.locator('#result').innerText(), /Reinstall rnnr/);
    await installer.locator('#scenario').selectOption('Fresh install');
    await next.click();
    for (const name of ['Codex', 'Claude Code', 'Cursor']) await agentChoice(name).check();
    await next.click();
    await skip.click();
    await skip.click();
    assert.equal(await skip.isVisible(), false);
    assert.equal(await next.isDisabled(), true);
    await installer.locator('#back').click();
    await installer.getByRole('button',{name:'Install Claude Code',exact:true}).click();
    await installer.getByRole('button',{name:'Connect Claude Code',exact:true}).click();
    await next.click();
    await skip.click();
    assert.equal(await installer.locator('h1').innerText(),'rnnr is ready');
    await installer.locator('#reset').click();
    await installer.locator('#next').click();
    for (const name of ['Codex', 'Claude Code', 'Cursor']) {
      await installer.getByRole('checkbox', {name:new RegExp('Connect ' + name)}).check();
    }
    for (const name of ['Configure hosts', 'Find or check out repositories']) {
      await installer.getByRole('checkbox', { name:new RegExp(name) }).check();
    }
    await installer.locator('#next').click();
    for (const name of ['Codex', 'Claude Code', 'Cursor']) {
      const installLabel = 'Install ' + (name === 'Codex' ? 'Codex CLI' : name);
      const agent = name === 'Codex' ? 'Codex CLI' : name;
      await assertAgentChecklist(agent, false);
      await assertActionAligned(installLabel);
      await installer.getByRole('button', {name:installLabel, exact:true}).click();
      if (name !== 'Codex') {
        await assertAgentChecklist(agent, true);
        if (name === 'Codex') await page.frames()[1].locator('main').screenshot({path:path.join(artifacts,'installed-unconnected-'+appearance+'.png')});
        await assertActionAligned('Connect ' + name);
        await installer.getByRole('button', {name:'Connect ' + name, exact:true}).click();
      }
      await assertAgentChecklist(agent, true, true);
      await installer.locator('#next').click();
    }
    await assertActionAligned('Add host');
    assert.equal(await installer.getByRole('textbox').count(), 1);
    for (const host of ['build', 'mini']) {
      await installer.getByPlaceholder('user@host').fill(host+'.local');
      await installer.getByRole('button',{name:'Add host', exact:true}).click();
      if (host === 'build') {
        await installer.getByRole('button',{name:'Installing…', exact:true}).waitFor();
        assert.equal(await installer.locator('li .status').count(), 0);
        finishInstall();
      }
      await installer.getByRole('button',{name:'Remove '+host+'.local', exact:true}).waitFor();
    }
    assert.equal(await installer.locator('li .status').count(),2);
    assert.deepEqual(provisioned,['build.local']);
    assert.equal(await installer.getByText('build.local',{exact:true}).count(),1);
    await installer.getByPlaceholder('user@host').fill('build.local');
    await installer.getByPlaceholder('user@host').press('Enter');
    await installer.getByText('Host already added.',{exact:true}).waitFor();
    const frame = page.frames()[1];
    const readyColor = await installer.locator('li .status').first().evaluate(el => getComputedStyle(el).color);
    assert.equal(readyColor, appearance === 'dark' ? 'rgb(133, 221, 171)' : 'rgb(24, 99, 65)');
    assert.equal(await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.frames()[1].locator('main').screenshot({path:path.join(artifacts, 'design-hosts-'+appearance+'.png')});
    await installer.getByRole('button',{name:'Remove build.local',exact:true}).click();
    assert.equal(await installer.locator('li .status').count(),1);
    await installer.getByRole('button',{name:'Remove mini.local',exact:true}).click();
    assert.equal(await installer.locator('li .status').count(),0);
    assert.equal(await installer.locator('#next').isDisabled(),true);
    await installer.getByPlaceholder('user@host').fill('mini.local');
    await installer.getByRole('button',{name:'Add host',exact:true}).click();
    await installer.getByRole('button',{name:'Remove mini.local',exact:true}).waitFor();
    await installer.locator('#next').click();
    await assertActionAligned('Discover repositories…');
    assert.equal(await installer.getByRole('button',{name:'Discover',exact:true}).count(),0);
    await installer.getByText('Choose a parent folder to discover Git repositories in its subfolders, or choose a single checkout to add it directly.',{exact:true}).waitFor();
    await installer.getByRole('button',{name:'Clone',exact:true}).click();
    await assertActionAligned('Check out repository');
    await installer.getByPlaceholder('https://github.com/owner/repo.git').fill('https://example.test/demo.git');
    await installer.locator('#action').click();
    await installer.getByRole('button', {name:'Remove demo',exact:true}).click();
    await installer.getByRole('button',{name:'Local checkout',exact:true}).click();
    await assertActionAligned('Discover repositories…');
    assert.equal(await installer.locator('#result').textContent(),'');
    const checkoutPath = installer.getByRole('textbox',{name:'Folder path',exact:true});
    assert.equal(await installer.getByText('Folder path',{exact:true}).count(),0);
    const chooseFolder = installer.getByRole('button',{name:'Discover repositories…',exact:true});
    const saved = installer.getByRole('list',{name:'Added repositories'});
    const tab = name => installer.getByRole('button',{name,exact:true});
    await chooseFolder.press('Enter');
    await chooseFolder.waitFor();
    assert.equal(await saved.locator('li').count(),0);
    await chooseFolder.click();
    await installer.locator('#result[data-state=error]').waitFor();
    assert.match(await installer.locator('#result').innerText(), /root folder/);
    await chooseFolder.click();
    await saved.locator('li').first().waitFor();
    assert.equal(await saved.locator('li').count(),1);
    for (const name of ['Clone','Local checkout']) {
      await tab(name).click();
      const identity = saved.locator('.repo-identity');
      assert.equal(await identity.locator('strong').innerText(),'demo');
      assert.equal(await identity.locator('.item-address').innerText(),'/worktrees/demo');
      assert.equal(await saved.getByRole('button',{name:'Remove demo',exact:true}).isVisible(),true);
    }
    assert.equal(await tab('Local checkout').getAttribute('aria-pressed'),'true');
    await chooseFolder.click();
    await installer.getByText('Already added.',{exact:true}).waitFor();
    await chooseFolder.click();
    await saved.locator('li').nth(1).waitFor();
    assert.equal(await saved.locator('li').count(),2);
    await saved.getByRole('button',{name:'Remove demo',exact:true}).first().click();
    await saved.getByRole('button',{name:'Remove demo',exact:true}).click();
    await checkoutPath.fill('/not/a/checkout');
    await tab('Discover repositories').click();
    await installer.locator('#result[data-state=error]').waitFor();
    assert.equal(await saved.locator('li').count(),0);
    await checkoutPath.fill('/code/app');
    await assertActionAligned('Discover repositories');
    await checkoutPath.fill(' ');
    await assertActionAligned('Discover repositories…');
    await checkoutPath.fill('/code/app');
    await tab('Clone').click();
    const cloneUrl = installer.getByPlaceholder('https://github.com/owner/repo.git');
    await cloneUrl.fill('https://example.test/missing.git');
    await tab('Check out repository').click();
    await installer.locator('#result[data-state=error]').waitFor();
    assert.equal(await saved.locator('li').count(),0);
    await cloneUrl.fill('https://example.test/keep.git');
    await tab('Local checkout').click();
    assert.equal(await checkoutPath.inputValue(),'/code/app');
    await checkoutPath.press('Enter');
    await saved.getByRole('button',{name:'Remove app'}).waitFor();
    await checkoutPath.fill('/code');
    await tab('Discover repositories').click();
    const repo1 = installer.getByRole('checkbox',{name:'code/repo1',exact:true});
    const repo2 = installer.getByRole('checkbox',{name:'code/nested/repo2',exact:true});
    await repo1.waitFor();
    await installer.getByRole('heading',{name:'Discovered repositories',exact:true}).waitFor();
    await assertActionAligned('Add selected repositories (2)');
    assert.equal(await repo1.isChecked(), true);
    assert.equal(await repo2.isChecked(), true);
    const candidate = installer.locator('.scan-results .repo-row').filter({has:repo2});
    assert.equal(await candidate.locator('strong').innerText(),'repo2');
    assert.equal(await candidate.locator('.item-address').innerText(),'code/nested/repo2');
    const savedRow = saved.locator('.repo-row').filter({hasText:'/code/app'});
    const layout = row => row.evaluate(el => {
      const style = getComputedStyle(el);
      return [style.gridTemplateColumns,style.padding,style.columnGap,style.fontSize];
    });
    assert.deepEqual(await layout(candidate),await layout(savedRow));
    await repo2.uncheck();
    await tab('Clone').click();
    assert.equal(await cloneUrl.inputValue(),'https://example.test/keep.git');
    await tab('Check out repository').click();
    await saved.getByRole('button',{name:'Remove keep'}).waitFor();
    assert.equal(await tab('Clone').getAttribute('aria-pressed'),'true');
    assert.equal(await saved.locator('li').count(),2);
    await tab('Local checkout').click();
    assert.equal(await saved.locator('li').count(),2);
    assert.equal(await repo1.isChecked(),true);
    assert.equal(await repo2.isChecked(),false);
    await tab('Add selected repositories (1)').click();
    assert.equal(await repo1.count(),0);
    assert.equal(await repo2.isChecked(),false);
    await repo2.check();
    await tab('Local checkout').click();
    await saved.getByRole('button',{name:'Remove keep',exact:true}).click();
    await installer.locator('#next').click();
    assert.equal(await installer.locator('h1').innerText(), 'rnnr is ready');
    await installer.locator('#back').click();
    assert.equal(await installer.locator('li').count(),3);
    await page.frames()[1].locator('main').screenshot({path:path.join(artifacts, 'design-repos-'+appearance+'.png')});
    assert.equal(await tab('Local checkout').getAttribute('aria-pressed'),'true');
    await tab('Local checkout').click();
    const repoList = installer.getByRole('list',{name:'Added repositories'});
    assert.equal(await repo1.count(),0);
    assert.equal(await repo2.count(),0);
    await repoList.getByRole('button',{name:'Remove repo2',exact:true}).click();
    assert.equal(await repo2.isChecked(),false);
    assert.equal(await repoList.locator('li').count(),2);
    await installer.getByRole('button',{name:'Discover repositories…',exact:true}).click();
    const restoredRepo = installer.getByRole('checkbox',{name:'code/nested/repo2',exact:true});
    assert.equal(await restoredRepo.isEnabled(),true);
    assert.equal(await repo1.count(),0);
    await restoredRepo.check();
    await installer.getByRole('button',{name:'Add selected repositories (1)',exact:true}).click();
    assert.equal(await repoList.locator('li').count(),3);
    assert.equal(await repo2.count(),0);
    assert.equal(await repo1.count(),0);
    for (const name of ['app', 'repo1', 'repo2']) {
      await repoList.getByRole('button',{name:'Remove '+name,exact:true}).click();
    }
    assert.equal(await repoList.isVisible(),false);
    assert.equal(await installer.locator('#next').isDisabled(),true);
    await installer.getByRole('button',{name:'Discover repositories…',exact:true}).click();
    await repo1.waitFor();
    await installer.getByRole('button',{name:'Clear',exact:true}).click();
    assert.equal(await installer.locator('#next').isDisabled(),true);
    await repo1.check();
    await installer.locator('#next').click();
    await installer.locator('#back').click();
    assert.equal(await repoList.locator('li').count(),1);
    await repoList.getByRole('button',{name:'Remove repo1',exact:true}).waitFor();
    await installer.locator('#next').click();
    assert.equal(await installer.locator('h1').innerText(), 'rnnr is ready');
    await page.locator('.preview-switch button').first().click();
    assert.equal(await toggle.innerText(),'Filters (8)');
    await toggle.click();
    await page.locator('[data-filter-key="Agent"]').click();
    await page.locator('.pane').screenshot({path:path.join(artifacts, 'design-filters-'+appearance+'.png')});
    await page.getByRole('button',{name:'Clear filters'}).click();
    assert.equal(await page.locator('.session-entry').count(),3);
    await page.locator('[data-filter-key="Agent"]').press('Escape');
    assert.equal(await page.locator('.multi-filters').isVisible(), false);
    assert.equal(await toggle.evaluate(el => el === document.activeElement), true);

    await page.locator('.preview-switch button').last().click();
    await installer.locator('#scenario').selectOption('Agents installed');
    await installer.locator('#next').click();
    await installer.getByRole('checkbox',{name:/Configure hosts/}).check();
    assert.equal(await next.isDisabled(), true);
    await agentChoice('Codex').check();
    await next.click();
    await assertAgentChecklist('Codex CLI', true, true);
    await next.click();
    await installer.getByPlaceholder('user@host').fill('offline.local');
    await installer.getByRole('button',{name:'Add host',exact:true}).click();
    await installer.locator('#result[data-state="error"]').waitFor();
    const result = installer.locator('#result');
    assert.equal(await result.getAttribute('data-state'),'error');
    assert.equal(await result.evaluate(el => getComputedStyle(el).color), appearance === 'dark' ? 'rgb(255, 174, 159)' : 'rgb(159, 48, 45)');
    await installer.getByPlaceholder('user@host').fill('another.local');
    assert.equal(await result.textContent(),'');
    await installer.getByRole('button',{name:'Add host',exact:true}).click();
    await installer.locator('#result[data-state="error"]').waitFor();
    assert.equal(await installer.locator('#next').isDisabled(),true);
    await page.frames()[1].locator('main').screenshot({path:path.join(artifacts, 'design-host-error-'+appearance+'.png')});
    await installer.getByRole('button',{name:'Skip for Now',exact:true}).click();
    assert.equal(await installer.locator('h1').innerText(),'rnnr is ready');
    assert.equal(await installer.locator('#result').textContent(),'');
    await installer.locator('#scenario').selectOption('Agents installed');
    await next.click();
    await agentChoice('Codex').check();
    await installer.getByRole('checkbox',{name:/Configure hosts/}).check();
    await next.click();
    await assertAgentChecklist('Codex CLI', true, true);
    await next.click();
    await installer.getByPlaceholder('user@host').fill('test.example');
    await installer.locator('#action').click();
    await installer.locator('#result[data-state="error"]').waitFor();
    assert.match(await installer.locator('#result').innerText(), /rnnr could not run/);
    await page.goto(preview + '?appearance=' + appearance + '&sessions=markers');
    assert.equal(await page.locator('.session-entry').count(),7);
    const markers = await page.locator('.session-entry [data-mark]').evaluateAll(
      elements => [...new Set(elements.map(el => el.dataset.mark))].sort());
    assert.deepEqual(markers, ['●', '○', '↶', '↻', '?'].sort());
    const states = await page.locator('.session-entry .pr-icon').evaluateAll(
      elements => elements.map(el => el.dataset.state).sort());
    assert.deepEqual(states, ['merged','open','draft','conflict','closed','unknown'].sort());
    assert.equal(await page.locator('.session-entry:not(:has(.session-pr))').count(),1);
    assert.equal(await page.getByRole('link',{name:'Sample snapshot',exact:true}).count(),1);
    const example = page.getByRole('button',{name:'PR #101 (Open)',exact:true});
    await example.hover();
    assert.equal(await page.locator('.pane-tooltip').innerText(),'PR #101 (Open)');
    await example.locator('.pr-number').click();
    assert.equal(await page.locator('.pr-dialog h2').innerText(),'PR #101 (Open)');
    await page.getByRole('button',{name:'Close',exact:true}).click();
    assert.equal(await page.locator('dialog[open]').count(),0);
    await page.locator('.pane').screenshot({path:path.join(artifacts, 'marker-examples-'+appearance+'.png')});
    assert.deepEqual(failures, []);
    console.log('PASS rnnr pane and installer (' + appearance + ', ' + width + 'px)');
  } finally { await context.close(); }
}

async function main() {
  await fs.mkdir(artifacts, {recursive:true});
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    await check(browser, 'dark', 392);
    await check(browser, 'light', 320);
  } finally { await browser.close(); }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
