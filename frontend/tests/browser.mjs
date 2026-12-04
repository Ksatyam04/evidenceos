import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { relative, resolve } from 'node:path';
import { createRequire } from 'node:module';
import { chromium } from 'playwright-core';
import { preview } from 'vite';

const apiPort = Number(process.env.EVIDENCEOS_TEST_API_PORT);
const origin = process.env.EVIDENCEOS_TEST_ORIGIN ?? '';
const password = process.env.EVIDENCEOS_TEST_PASSWORD;
const artifactDir = resolve(process.env.EVIDENCEOS_BROWSER_ARTIFACT_DIR ?? '.');
const location = relative('.cache/verification', artifactDir);
const host = '127.0.0.1';
const require = createRequire(import.meta.url);
const sizes = [
  { width: 1440, height: 900 }, { width: 1920, height: 1080 },
  { width: 768, height: 1024 }, { width: 390, height: 844 },
];

async function checkBrowser() {
  if (!Number.isInteger(apiPort) || apiPort < 1 || apiPort > 65535 ||
      !/^http:\/\/127\.0\.0\.1:[1-9]\d{0,4}$/.test(origin) ||
      !password || !/^[\w+-]+$/.test(location)) {
    throw new Error('Run the browser check through python -m scripts.project verify.');
  }

  let phase = 'Vite preview startup';
  let frontend;
  let browser;
  try {
    frontend = await preview({
      logLevel: 'silent',
      build: { outDir: resolve(artifactDir, 'dist') },
      preview: {
        host,
        port: Number(new URL(origin).port),
        strictPort: true,
        proxy: {
          '/api/v1/': `http://${host}:${apiPort}`,
          '^/health/(live|ready)$': `http://${host}:${apiPort}`,
        },
      },
    });
    phase = 'installed browser launch';
    browser = await chromium.launch({
      ...(process.env.EVIDENCEOS_BROWSER_EXECUTABLE
        ? { executablePath: process.env.EVIDENCEOS_BROWSER_EXECUTABLE }
        : { channel: 'msedge' }),
      timeout: 15_000,
    });
    const page = await browser.newPage({ viewport: sizes[0], reducedMotion: 'reduce' });
    await page.addInitScript(() => {
      const EventStream = window.EventSource;
      window.ingestionEvents = [];
      window.ingestionStreamReady = false;
      window.EventSource = class extends EventStream {
        constructor(...args) {
          super(...args);
          this.addEventListener('resync_required', () => { window.ingestionStreamReady = true; });
          this.addEventListener('job.progress', (event) => {
            window.ingestionEvents.push(JSON.parse(event.data));
          });
        }
      };
    });
    page.setDefaultTimeout(15_000);
    let pageErrors = 0;
    page.on('pageerror', () => { pageErrors += 1; });
    const retry = page.getByRole('button', { name: 'Check connection' });

    phase = 'built frontend and live readiness';
    const response = await page.goto(origin + '/connection');
    assert.equal(response.status(), 200);
    await page.getByRole('heading', { name: 'Local foundation' }).waitFor();
    await page.getByText('Local prerequisites ready', { exact: true }).waitFor();

    phase = 'keyboard retry and connection recovery';
    const disconnect = (route) => route.abort('connectionfailed');
    await page.route('**/health/ready', disconnect);
    await page.keyboard.press('Tab');
    assert.equal(await retry.evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press('Enter');
    await page.getByText('API unavailable', { exact: true }).waitFor();
    await page.unroute('**/health/ready', disconnect);
    await retry.click();
    await page.getByText('Local prerequisites ready', { exact: true }).waitFor();

    phase = 'real cookie session and login CSRF';
    await page.getByRole('link', { name: 'EvidenceOS', exact: true }).click();
    const email = page.getByLabel('Email address');
    const passwordField = page.getByLabel('Password');
    await email.waitFor();
    await page.screenshot({ path: resolve(artifactDir, 'sign-in.png') });
    await email.fill('owner@example.com');
    await passwordField.fill('incorrect password');
    await page.getByRole('button', { name: 'Sign in' }).click();
    const summary = page.getByRole('alert');
    await summary.getByText('The email or password is incorrect.').waitFor();
    assert.equal(await summary.evaluate((element) => element === document.activeElement), true);
    assert.equal(await email.inputValue(), 'owner@example.com');
    assert.equal(await passwordField.inputValue(), '');
    await passwordField.fill(password);
    await passwordField.press('Enter');
    await page.getByRole('heading', { name: 'Synthetic collection a' }).waitFor();
    await page.getByText('<strong>Literal description</strong>', { exact: true }).waitFor();
    assert.equal(await page.locator('.record-list strong').count(), 0);
    assert.equal(await page.getByRole('heading', { name: 'Removed collection' }).count(), 0);
    const cookie = (await page.context().cookies(origin)).find((item) => item.name === 'evidenceos_session');
    assert.ok(cookie?.httpOnly && cookie.sameSite === 'Lax');

    phase = 'responsive workspace and automated accessibility';
    for (const size of sizes) {
      await page.setViewportSize(size);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({ path: resolve(artifactDir, `workspace-${size.width}x${size.height}.png`) });
    }
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    const violations = await page.evaluate(async () => (await window.axe.run()).violations.map(({ id }) => id));
    assert.deepEqual(violations, [], `axe rule IDs: ${violations.join(', ')}`);

    phase = 'keyboard route, heading focus and persisted session';
    const investigations = page.getByRole('link', { name: 'Investigations' });
    await page.getByRole('link', { name: 'Collections' }).focus();
    await page.keyboard.press('Tab');
    assert.ok(await investigations.evaluate((element) => element === document.activeElement));
    await page.keyboard.press('Enter');
    const investigationHeading = page.getByRole('heading', { name: 'Investigations', exact: true });
    await page.getByRole('heading', { name: 'Synthetic configuration investigation' }).waitFor();
    assert.ok(await investigationHeading.evaluate((element) => element === document.activeElement));
    assert.equal(await investigations.getAttribute('aria-current'), 'page');
    let releaseSession;
    const sessionGate = new Promise((done) => { releaseSession = done; });
    const delaySession = async (route) => { await sessionGate; await route.continue(); };
    await page.route('**/api/v1/me', delaySession);
    try {
      await page.reload();
      await page.getByText('Checking your session…', { exact: true }).waitFor();
      assert.equal(await page.getByRole('link', { name: 'Investigations' }).count(), 0);
    } finally {
      releaseSession();
    }
    await page.getByRole('heading', { name: 'Synthetic configuration investigation' }).waitFor();
    await page.unroute('**/api/v1/me', delaySession);

    phase = 'tenant switch, pending and empty states';
    const nextInvestigations = '**/api/v1/tenants/*/investigations';
    let release;
    const gate = new Promise((done) => { release = done; });
    const delayed = async (route) => { await gate; await route.continue(); };
    await page.route(nextInvestigations, delayed);
    const tenant = page.getByRole('combobox', { name: 'Workspace' });
    await tenant.selectOption({ label: 'Synthetic tenant b' });
    try {
      await page.getByText('Loading workspace records…', { exact: true }).waitFor();
      assert.equal(await page.getByText('Synthetic configuration investigation').count(), 0);
    } finally {
      release();
    }
    await page.getByRole('heading', { name: 'No investigations yet' }).waitFor();
    await page.screenshot({ path: resolve(artifactDir, 'workspace-empty-mobile.png') });
    await page.unroute(nextInvestigations, delayed);
    await page.getByRole('link', { name: 'Settings' }).click();
    await page.getByText('Workspace management requires the owner role.').waitFor();

    phase = 'offline route failure and retry';
    await page.context().setOffline(true);
    await page.getByText('API unavailable', { exact: true }).waitFor();
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    await page.getByRole('link', { name: 'Collections' }).click();
    await page.getByRole('alert').getByText('The records could not be loaded.', { exact: false }).waitFor();
    await page.screenshot({ path: resolve(artifactDir, 'workspace-failure-mobile.png') });
    await page.context().setOffline(false);
    await page.getByText('Local prerequisites ready', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Try again' }).click();
    await page.getByRole('heading', { name: 'Synthetic collection b' }).waitFor();
    assert.equal(await page.getByRole('heading', { name: 'Synthetic collection a' }).count(), 0);

    phase = 'review and registry routes';
    await page.getByRole('link', { name: 'Change Reviews' }).click();
    await page.getByRole('heading', { name: 'Version comparisons are unavailable' }).waitFor();
    await page.getByRole('link', { name: 'Evaluation Registry' }).click();
    await page.getByRole('heading', { name: 'No evaluation suites yet' }).waitFor();
    await tenant.selectOption({ label: 'Synthetic tenant a' });
    await page.getByRole('heading', { name: 'Synthetic suite metadata' }).waitFor();

    phase = 'browser empty collection';
    await page.getByRole('link', { name: 'Collections', exact: true }).click();
    await page.getByRole('link', { name: 'Reference notes' }).click();
    await page.getByText('No documents in this collection.').waitFor();
    phase = 'browser opens existing collection';
    await page.getByRole('link', { name: 'All collections', exact: true }).click();
    await page.getByRole('link', { name: 'Synthetic collection a' }).click();
    await page.getByRole('button', { name: 'Synthetic document a' }).waitFor();
    phase = 'browser upload form';
    await page.getByRole('button', { name: 'New document' }).click();
    const initial = page.getByRole('group', { name: 'Upload a document' });
    await initial.getByLabel('Document title').fill('Browser workflow guide');
    const fillVersion = async (form, label, name, buffer) => {
      await form.getByLabel('Version label').fill(label);
      await form.getByLabel('Source file').setInputFiles({ name, mimeType: 'text/plain', buffer });
      await form.getByLabel('Source notice').fill('Original synthetic browser fixture.');
      await form.getByRole('checkbox').check();
    };
    await fillVersion(initial, 'v1', 'guide.html', Buffer.from(
      '<h1 id="workflow">Original workflow</h1><p>Original step.</p><script>discard_synthetic</script>',
    ));
    phase = 'browser initial version acceptance';
    const acceptedUpload = page.waitForResponse((response) => response.request().method() === 'POST'
      && /\/collections\/[^/]+\/documents$/.test(response.url()));
    await initial.getByRole('button', { name: 'Upload document' }).click();
    const uploadResponse = await acceptedUpload;
    assert.equal(uploadResponse.status(), 202);
    const versionRow = (label) => page.getByRole('list', { name: 'Document versions' })
      .getByRole('listitem').filter({ hasText: label });
    phase = 'browser initial version becomes ready';
    await versionRow('v1').getByText('Ready to read').waitFor();
    phase = 'browser original source preview';
    await versionRow('v1').getByRole('button', { name: 'Read source' }).click();
    await page.getByRole('heading', { name: 'Original workflow' }).waitFor();
    assert.equal(await page.getByText('discard_synthetic').count(), 0);

    phase = 'browser second upload receives live progress';
    await page.waitForFunction(() => window.ingestionStreamReady);
    const versionForm = page.getByRole('group', { name: 'Add a version' });
    await fillVersion(versionForm, 'v2', 'guide.md', Buffer.from('# Updated workflow\nSecond step.\n'));
    const acceptedVersion = page.waitForResponse((response) => response.request().method() === 'POST'
      && /\/documents\/[^/]+\/versions$/.test(response.url()));
    await versionForm.getByRole('button', { name: 'Upload version' }).click();
    const versionResponse = await acceptedVersion;
    assert.equal(versionResponse.status(), 202);
    const { job_id: jobId } = await versionResponse.json();
    await versionRow('v2').getByText('Ready to read').waitFor();
    assert.equal(await versionRow('v2').evaluate((row) => row === document.activeElement), true);
    await page.waitForFunction((id) => window.ingestionEvents.some((event) =>
      event.job_id === id && event.phase === 'ready'), jobId);
    await page.reload();
    await page.getByRole('heading', { name: 'Browser workflow guide' }).waitFor();
    await versionRow('v2').getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Second step.', { exact: true }).waitFor();
    await versionRow('v1').getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Original step.', { exact: true }).waitFor();

    phase = 'browser parser rejection while event streaming is unavailable';
    const sse = '**/api/v1/tenants/*/events';
    await page.route(sse, (route) => route.abort());
    await page.reload();
    await fillVersion(versionForm, 'v3 rejected', 'invalid.txt', Buffer.from([255, 254]));
    await versionForm.getByRole('button', { name: 'Upload version' }).click();
    await versionRow('v3 rejected').getByText('Save the file as UTF-8 and upload a new version.').waitFor();
    await page.unroute(sse);
    await versionRow('v2').getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Second step.', { exact: true }).waitFor();

    phase = 'responsive source reader and accessibility';
    for (const size of sizes) {
      await page.setViewportSize(size);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({ path: resolve(artifactDir, `documents-${size.width}x${size.height}.png`), fullPage: true });
    }
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    const documentViolations = await page.evaluate(async () => (await window.axe.run()).violations.map(({ id }) => id));
    assert.deepEqual(documentViolations, [], `axe rule IDs: ${documentViolations.join(', ')}`);
    await tenant.selectOption({ label: 'Synthetic tenant b' });
    await page.getByRole('link', { name: 'Synthetic collection b' }).click();
    await page.getByRole('button', { name: 'Synthetic document b' }).click();
    await page.getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Example text', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'New document' }).count(), 0);
    assert.equal(await page.getByText('Browser workflow guide').count(), 0);

    phase = 'unauthorized deep link and sign-out revocation';
    await page.goto(origin + '/workspaces/00000000-0000-0000-0000-000000000000/collections');
    await page.getByRole('heading', { name: 'Workspace unavailable' }).waitFor();
    await page.getByRole('button', { name: 'Sign out' }).click();
    await page.getByRole('heading', { name: 'Sign in' }).waitFor();
    await page.getByText('You signed out.').waitFor();
    const replay = await page.request.get(origin + '/api/v1/me', {
      headers: { Cookie: `evidenceos_session=${cookie.value}` },
    });
    assert.equal(replay.status(), 401);
    await page.reload();
    await page.getByRole('heading', { name: 'Sign in' }).waitFor();
    assert.equal(pageErrors, 0);

    phase = 'browser report';
    await writeFile(resolve(artifactDir, 'browser.json'), JSON.stringify({
      mode: 'built_application_with_synthetic_postgresql_data', browser_version: browser.version(),
      viewports: sizes, accessibility_violations: [...violations, ...documentViolations],
      checks: ['live readiness and retry', 'credential failure and real sign-in', 'literal source metadata',
        'responsive workspace', 'keyboard routing and focus', 'protected content gated during session reload',
        'tenant-scoped pending and empty states', 'browser offline list failure and live retry', 'role-aware settings', 'registry and reviews',
        'upload HTML and Markdown versions through the live worker and PostgreSQL',
        'focus the uploaded version, receive its live SSE and reload both immutable sources',
        'display parser rejection with SSE unavailable',
        'responsive source reader and viewer tenant isolation', 'unauthorized deep link and session revocation'],
    }, null, 2) + '\n');
  } catch (error) {
    const safeRuleIds = error instanceof assert.AssertionError &&
      /^axe rule IDs: [a-z0-9, -]+$/m.test(error.message.split('\n')[0]) ? error.message.split('\n')[0] : '';
    throw new Error(`Browser verification failed during ${phase}.${safeRuleIds ? ' ' + safeRuleIds : ''}`);
  } finally {
    await browser?.close();
    await frontend?.close();
  }
}

checkBrowser().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
