import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { setTimeout as delay } from 'node:timers/promises';

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFrontend('playwright');
const [base, original, target, scenario] = process.argv.slice(2);
const releasePath = '/operator/releases/';

async function readHealth(page, expectedVersion) {
  const response = await page.request.get('/deployment-health/');
  assert.equal(response.status(), 200);
  assert.deepEqual(await response.json(), { status: 'ok', version: expectedVersion });
}

async function verifyApplication(page, expectedVersion) {
  await readHealth(page, expectedVersion);
  const response = await page.request.get('/api/bots/');
  assert.equal(response.status(), 200);
  const { results } = await response.json();
  assert.ok(results.some((bot) => bot.name === process.env.BOT_SMOKE_RECORD && bot.enabled === false),
    'The SQLite record must survive the version switch.');
  await page.goto('/');
  const entry = await page.locator('script[type=module][src]').first().getAttribute('src');
  assert.ok(entry, 'The installed Vben build must supply a JavaScript entry point.');
  const asset = await page.request.get(entry);
  assert.equal(asset.status(), 200);
  assert.match(asset.headers()['content-type'], /javascript/);
  return entry;
}

async function login(page) {
  await page.goto(releasePath);
  assert.match(new URL(page.url()).pathname, /\/operator\/login\//);
  await page.locator('input[name=username]').fill(process.env.DJANGO_SUPERUSER_USERNAME);
  await page.locator('input[name=password]').fill(process.env.DJANGO_SUPERUSER_PASSWORD);
  await page.locator('button[type=submit], input[type=submit]').first().click();
  await page.waitForURL((url) => url.pathname === releasePath);
}

async function changeVersion(page, action, version, status) {
  assert.equal(new URL(page.url()).pathname, releasePath);
  const form = page.locator(`form:has(input[name=action][value=${action}])`);
  const selection = form.locator('select[name=target_version]');
  if (await selection.count()) {
    await selection.selectOption(version);
  } else {
    assert.equal(await form.locator('input[name=target_version]').inputValue(), version);
  }
  await form.locator('input[name=confirm][value="1"]').check();
  const submitted = page.waitForResponse((response) =>
    response.request().method() === 'POST' &&
    new URL(response.url()).pathname === releasePath);
  await form.locator('button[type=submit], input[type=submit]').click();
  assert.equal((await submitted).status(), 303);
  for (let attempt = 0; attempt < 180; attempt += 1) {
    const response = await page.request.get(`${releasePath}?status=1`, { timeout: 3000 }).catch(() => null);
    if (!response || [502, 503].includes(response.status())) {
      await delay(1000);
      continue;
    }
    assert.equal(response.status(), 200);
    assert.equal(new URL(response.url()).pathname, releasePath);
    const { job } = await response.json();
    if (job?.status === status) {
      return;
    }
    if (['failed', 'interrupted'].includes(job?.status)) {
      throw new Error(`${action} to ${version} failed unexpectedly.`);
    }
    await delay(1000);
  }
  throw new Error(`${action} to ${version} did not report ${status}.`);
}

const browser = await chromium.launch({
  executablePath: process.env.BOT_SMOKE_CHROME || undefined,
  headless: true,
});
try {
  const page = await browser.newPage({ baseURL: base });
  await login(page);
  if (scenario === 'switch') {
    const originalAsset = await verifyApplication(page, original);
    await page.goto(releasePath);
    await changeVersion(page, 'upgrade', target, 'succeeded');
    const updatedAsset = await verifyApplication(page, target);
    assert.notEqual(updatedAsset, originalAsset);
    await page.goto('/#/admin/overview');
    const releaseMenu = page.getByRole('menuitem', { name: '版本管理', exact: true });
    await releaseMenu.click();
    await page.waitForURL((url) => url.hash === '#/admin/releases');
    const link = page.getByRole('link', { name: '打开版本管理', exact: true });
    assert.equal(await link.getAttribute('href'), releasePath);
    await link.click();
    await page.waitForURL((url) => url.pathname === releasePath);
    await changeVersion(page, 'rollback', original, 'succeeded');
    assert.equal(await verifyApplication(page, original), originalAsset);
    await page.goto(releasePath);
    assert.equal(new URL(page.url()).pathname, releasePath);
    console.log(`Browser verified upgrade to ${target}, rollback to ${original}, and preserved data and operator session.`);
  } else {
    assert.ok(['corrupt', 'migration'].includes(scenario));
    await changeVersion(page, 'upgrade', target, 'failed');
    await verifyApplication(page, original);
    await page.goto(releasePath);
    assert.equal(new URL(page.url()).pathname, releasePath);
    if (scenario === 'migration') {
      assert.match(await page.locator('#release-job').textContent(), /原版本已恢复运行/);
      console.log(`Browser verified a partial ${target} migration restored ${original} and the original SQLite data.`);
    } else {
      console.log(`Browser verified a corrupt ${target} download left ${original} healthy with unchanged data.`);
    }
  }
} finally {
  const closed = await Promise.race([
    browser.close().then(() => true),
    delay(10000).then(() => false),
  ]);
  if (!closed && browser.isConnected()) {
    throw new Error('Chrome did not disconnect after the smoke test.');
  }
}

// Playwright's request transport can keep Node alive after a connection reset.
process.exit(0);
