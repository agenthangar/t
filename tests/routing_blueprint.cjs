// Exercise the downloaded proposal, including the case where no network is available.
const assert = require('node:assert/strict');
const { resolve } = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');

async function verify(page) {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (!/^(file|data):/.test(request.url())) errors.push(request.url());
  });
  await page.context().setOffline(true);
  const file = pathToFileURL(resolve(__dirname, '../docs/routing-blueprint.html'));
  await page.goto(`${file}?case=unknown`);
  const text = id => page.locator(`#${id}`).textContent();
  const scenario = name => page.locator(`[data-case="${name}"]`).press('Enter');
  const select = (id, value) => page.locator(`#${id}`).selectOption(String(value));
  const slide = (id, value) => page.locator(`#${id}`).evaluate((input, n) => {
    input.value = n;
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }, value);

  // An invalid bookmark must still open a usable, interactive map.
  assert.equal(await text('outcome'), '2 start now · 0 waiting');
  await scenario('burst');
  assert.equal(await text('awsTag'), 'Starting');
  await page.locator('#controls summary').press('Enter');
  await slide('jobs', 0);
  assert.equal(await text('awsTag'), 'Stopped');
  await select('extra', 'cancel');
  await slide('used', 0);
  await select('miniState', 'ready');
  assert.equal(await text('awsTag'), 'Stopped');
  assert.doesNotMatch(await text('explain'), /both macs are full/i);
  await scenario('normal');
  await slide('ram', 7.5);
  assert.equal(await text('N'), '0');

  // Three ordinary tests fit on the Macs. One more waits; two more can request a boot.
  await scenario('normal');
  await slide('jobs', 4);
  await slide('age', 29);
  assert.equal(await text('awsTag'), 'Stopped');
  await slide('age', 30);
  assert.equal(await text('awsTag'), 'Starting');
  await slide('age', 0);
  await slide('jobs', 5);
  assert.equal(await text('awsTag'), 'Starting');
  await select('os', 'mac');
  assert.equal(await text('awsTag'), 'Ineligible');
  await select('os', 'pin');
  assert.equal(await text('miniTag'), 'Ineligible');
  assert.equal(await text('awsTag'), 'Ineligible');
  await scenario('offline');
  for (const host of ['studio', 'mini', 'aws']) assert.equal(await text(host + 'Tag'), 'Excluded');

  await select('mode', 'away');
  await select('authorBudget', 90);
  assert.match(await text('selection'), /m5-max\/muse-128k#xhigh.*Wait for a reviewer/);
  await select('mode', 'private');
  await select('authorBudget', 610);
  assert.match(await text('selection'), /studio\/nano-768k#max/);
  assert.match(await text('routeReason'), /unload the local lead/);
  await select('assignment', 'side');
  await select('authorBudget', 125);
  await select('reviewBudget', 175);
  assert.match(await text('selection'), /muse-128k#xhigh.*Review queued.*nano-256k#max/);
  await select('reviewBudget', 510);
  assert.match(await text('selection'), /Review queued/);
  assert.match(await text('routeReason'), /Unload both profiles/);
  await select('mode', 'offline');
  await select('assignment', 'code');
  await select('reviewBudget', 90);
  assert.match(await text('selection'), /m5-max\/nano-128k#max.*m5-max\/muse-128k#xhigh/);
  assert.doesNotMatch(await text('selection'), /studio\/|openrouter\/|openai\//);
  await select('reviewBudget', 175);
  assert.match(await text('selection'), /Wait for a reviewer/);
  await slide('hours', 3);
  assert.equal(await text('total'), '$7.56');

  for (const width of [1440, 850, 320]) {
    await page.setViewportSize({ width, height: 820 });
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch();
  try {
    await verify(await browser.newPage({ reducedMotion: 'reduce' }));
    console.log('PASS offline model and test routing blueprint');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
