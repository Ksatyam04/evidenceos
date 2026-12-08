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
  let page;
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
    page = await browser.newPage({ viewport: sizes[0], reducedMotion: 'reduce', hasTouch: true });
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
    await page.getByRole('heading', { name: 'No investigations yet' }).waitFor();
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
      '<h1 id="workflow">Original workflow</h1><p>Original step.</p><script>discard_synthetic</script>' +
      '<h2 id="verify-window">Verification window</h2>' +
      '<p>Allow the receiver ten minutes to acknowledge the sample dispatch.</p>' +
      '<p>Keep the dispatch open until the acknowledgment is recorded.</p>' +
      '<h2 id="rollback">Rollback</h2><p>Return the sample dispatch to the queue.</p>',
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

    phase = 'keyboard passage navigation and exact source link';
    const reader = page.getByRole('region', { name: 'Source reader' });
    const focused = (locator) => locator.evaluate((element) => element === document.activeElement);
    const targetHeading = reader.getByRole('heading', { name: 'Verification window' });
    const nextPassage = reader.getByRole('link', { name: 'Next passage' });
    await reader.getByRole('heading', { name: 'Original workflow' }).waitFor();
    await page.keyboard.press('Shift+Tab');
    assert.ok(await focused(nextPassage));
    await page.keyboard.press('Enter');
    await targetHeading.waitFor();
    assert.ok(await focused(targetHeading));
    await reader.getByText('Allow the receiver ten minutes to acknowledge the sample dispatch.', { exact: false }).waitFor();
    assert.equal(await reader.getByText('Original step.', { exact: true }).count(), 0);
    assert.equal(await reader.getByRole('link', { name: '2 Verification window' }).getAttribute('aria-current'), 'location');
    await reader.getByText('verify-window', { exact: true }).waitFor();
    await reader.getByText('Original synthetic browser fixture.', { exact: true }).waitFor();
    const passageUrl = page.url();
    assert.equal(new URL(await reader.getByRole('link', { name: 'Permalink to this passage' }).getAttribute('href'), passageUrl).href, passageUrl);
    await page.reload();
    await targetHeading.waitFor();
    assert.ok(await focused(targetHeading));

    phase = 'source request failure and live retry';
    const sourceRequest = '**/api/v1/tenants/*/versions/*/source';
    await page.route(sourceRequest, disconnect);
    await page.reload();
    await reader.getByRole('alert').getByText('The source could not be loaded.', { exact: false }).waitFor();
    assert.equal(await targetHeading.count(), 0);
    await page.unroute(sourceRequest, disconnect);
    await reader.getByRole('button', { name: 'Retry source' }).click();
    await targetHeading.waitFor();
    assert.ok(await focused(targetHeading));

    phase = 'responsive passage reader and accessibility';
    const layout = reader.locator('.source-panes');
    const reading = reader.getByRole('article', { name: 'Verification window' });
    const evidence = reader.getByRole('complementary', { name: 'Passage evidence' });
    for (const size of sizes) {
      await page.setViewportSize(size);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const boxes = await layout.evaluate((element) => Array.from(element.children, (child) => {
        const { x, y, right, bottom } = child.getBoundingClientRect();
        return { x, y, right, bottom };
      }));
      if (size.width >= 1440) assert.ok(boxes[0].right <= boxes[1].x && boxes[0].y === boxes[1].y);
      else assert.ok(boxes[0].bottom <= boxes[1].y && boxes[0].x === boxes[1].x);
      await reader.screenshot({ path: resolve(artifactDir, `source-passage-${size.width}x${size.height}.png`) });
    }
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    const passageViolations = await page.evaluate(async () => (await window.axe.run()).violations.map(({ id }) => id));
    assert.deepEqual(passageViolations, [], `axe rule IDs: ${passageViolations.join(', ')}`);

    phase = 'mobile passage finder, provenance and focus return';
    await reading.getByRole('button', { name: 'Browse passages' }).tap();
    const finder = evidence.getByRole('searchbox', { name: 'Find a passage' });
    assert.ok(await focused(finder));
    await finder.fill('nonexistent-anchor');
    await evidence.getByRole('status').getByText('No matching passages.').waitFor();
    await finder.fill('verify-window');
    await evidence.getByRole('status').getByText('Showing 1 of 1 matching passages.').waitFor();
    await finder.fill('rollback');
    await evidence.getByRole('link', { name: '3 Rollback' }).tap();
    const rollback = reader.getByRole('heading', { name: 'Rollback' });
    await rollback.waitFor();
    assert.ok(await focused(rollback));
    await page.goBack();
    await targetHeading.waitFor();
    assert.ok(await focused(targetHeading));
    await evidence.getByText('Source provenance', { exact: true }).tap();
    await evidence.getByText('SHA-256', { exact: true }).waitFor();
    await reader.getByRole('button', { name: 'Back to versions' }).tap();
    const originalOpener = versionRow('v1').getByRole('button', { name: 'Read source' });
    assert.ok(await focused(originalOpener));

    phase = 'browser second upload starts with connected event stream';
    await page.waitForFunction(() => window.ingestionStreamReady);
    const versionForm = page.getByRole('group', { name: 'Add a version' });
    await fillVersion(versionForm, 'v2', 'guide.md', Buffer.from(
      '# Updated workflow\nSecond step.\n## Verification window\nUse the revised procedure.\n',
    ));
    const acceptedVersion = page.waitForResponse((response) => response.request().method() === 'POST'
      && /\/documents\/[^/]+\/versions$/.test(response.url()));
    await versionForm.getByRole('button', { name: 'Upload version' }).click();
    const versionResponse = await acceptedVersion;
    assert.equal(versionResponse.status(), 202);
    const { job_id: jobId, resource_id: secondVersion } = await versionResponse.json();
    phase = 'browser second upload becomes ready and retains version focus';
    await versionRow('v2').getByText('Ready to read').waitFor();
    assert.equal(await versionRow('v2').evaluate((row) => row === document.activeElement), true);
    phase = 'browser second upload receives live ready event';
    await page.waitForFunction((id) => window.ingestionEvents.some((event) =>
      event.job_id === id && event.phase === 'ready'), jobId);
    await page.reload();
    await page.getByRole('heading', { name: 'Browser workflow guide' }).waitFor();
    await versionRow('v2').getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Second step.', { exact: true }).waitFor();
    await versionRow('v1').getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Original step.', { exact: true }).waitFor();

    phase = 'passage from another version is unavailable';
    const unavailableLink = new URL(passageUrl);
    unavailableLink.searchParams.set('version', secondVersion);
    await page.goto(unavailableLink.href);
    const missingPassage = reader.getByRole('heading', { name: 'Passage unavailable' });
    await missingPassage.waitFor();
    assert.ok(await focused(missingPassage));
    assert.equal(await reader.getByText('Second step.', { exact: true }).count(), 0);
    assert.equal(await reader.getByText('Use the revised procedure.', { exact: true }).count(), 0);
    await reader.screenshot({ path: resolve(artifactDir, 'source-passage-unavailable-mobile.png') });
    await reader.getByRole('link', { name: 'Open first passage' }).tap();
    await reader.getByText('Second step.', { exact: true }).waitFor();
    await reader.getByRole('button', { name: 'Back to versions' }).tap();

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

    phase = 'create a saved investigation from the newly uploaded document';
    await page.getByRole('button', { name: 'New investigation' }).click();
    await page.getByLabel('Investigation title').fill('Dispatch procedure investigation');
    const createdInvestigation = page.waitForResponse(response => response.request().method() === 'POST'
      && /\/investigations$/.test(response.url()));
    await page.getByRole('button', { name: 'Create investigation' }).click();
    const investigationResponse = await createdInvestigation;
    phase = `create investigation response HTTP ${investigationResponse.status()}`;
    assert.equal(investigationResponse.status(), 201);
    await page.getByRole('heading', { name: 'Dispatch procedure investigation' }).waitFor();
    phase = 'select v1 of the uploaded guide in the saved investigation';
    await page.getByRole('checkbox', { name: 'v1', exact: true }).check();
    await page.getByRole('checkbox', { name: 'v2', exact: true }).uncheck();
    await page.getByText('No listed index covers the selected versions.').waitFor();
    const question = 'How long does the receiver have to acknowledge the sample dispatch?';
    await page.getByLabel('Question').fill(question);
    assert.equal(await page.getByRole('button', { name: 'Save evidence search' }).isEnabled(), false);
    phase = 'build the selected document index through the browser and local worker';
    await page.getByRole('button', { name: 'Build index for selected versions' }).click();
    await page.getByText('Index ready.', { exact: true }).waitFor({ timeout: 30_000 });
    phase = 'save a cited hybrid result and verify persistence and exact source';
    await page.getByRole('button', { name: 'Save evidence search' }).click();
    const citation = page.getByRole('article').filter({ has: page.getByRole('heading', { name: 'Verification window' }) });
    await citation.getByText('Allow the receiver ten minutes to acknowledge the sample dispatch.', { exact: false }).waitFor();
    assert.equal(await citation.getByText('Browser workflow guide · v1').count(), 1);
    const resultUrl = page.url();
    const resultId = new URL(resultUrl).searchParams.get('result');
    const tenantA = (await tenant.inputValue());
    const queryApi = `${origin}/api/v1/tenants/${tenantA}/queries/${resultId}`;
    const result = await (await page.request.get(queryApi)).json();
    assert.equal(result.disposition, 'evidence_only');
    assert.deepEqual(result.claims, []);
    assert.equal(result.provenance.method, 'rrf');
    assert.ok(result.evidence.every(hit => hit.document_version_id === result.versions[0].id));
    await citation.getByRole('link', { name: /Open cited passage/ }).click();
    await targetHeading.waitFor();
    assert.equal(page.url(), passageUrl);
    await page.goBack();
    await page.reload();
    await page.getByRole('heading', { name: question }).waitFor();
    phase = 'save private feedback and reload its database-backed rating';
    await page.getByLabel('Rating').selectOption('missing_evidence');
    await page.getByLabel('Comment (optional)').fill('Synthetic feedback for the dispatch guide.');
    await page.getByRole('button', { name: 'Save feedback' }).click();
    await page.getByText('Feedback saved.').waitFor();
    await page.reload();
    await page.getByText('Latest rating Missing evidence').waitFor();

    phase = 'select v2 of the uploaded guide in the saved investigation';
    await page.getByRole('link', { name: 'Back to investigation' }).click();
    await page.getByLabel('Document', { exact: true }).selectOption({ label: 'Browser workflow guide' });
    await page.getByRole('checkbox', { name: 'v2', exact: true }).check();
    await page.getByRole('checkbox', { name: 'v1', exact: true }).uncheck();
    await page.getByText('No listed index covers the selected versions.').waitFor();
    phase = 'build an index for the revised upload';
    await page.getByRole('button', { name: 'Build index for selected versions' }).click();
    await page.getByText('Index ready.', { exact: true }).waitFor({ timeout: 30_000 });
    phase = 'save the revised hybrid evidence search';
    const revisedQuestion = 'What revised procedure does the verification window specify?';
    await page.getByLabel('Question').fill(revisedQuestion);
    await page.getByRole('button', { name: 'Save evidence search' }).click();
    await page.getByRole('heading', { name: revisedQuestion, exact: true }).waitFor();
    phase = 'verify the exact revised citation and reopen the saved result';
    await citation.getByText('Use the revised procedure.').waitFor();
    assert.equal(await citation.getByText('Browser workflow guide · v2').count(), 1);
    const revisedResultId = new URL(page.url()).searchParams.get('result');
    await citation.getByRole('link', { name: /Open cited passage/ }).click();
    await targetHeading.waitFor();
    assert.equal(new URL(page.url()).searchParams.get('version'), secondVersion);
    await page.goBack();
    await page.reload();
    await citation.getByText('Use the revised procedure.').waitFor();

    phase = 'save and reopen a real before and after comparison';
    await page.getByRole('link', { name: 'Back to investigation' }).click();
    await page.getByRole('link', { name: question }).waitFor();
    await page.getByRole('link', { name: 'Version comparisons' }).click();
    await page.getByLabel('Document', { exact: true }).selectOption({ label: 'Browser workflow guide' });
    await page.getByLabel('Before version').selectOption({ label: 'v1' });
    await page.getByLabel('After version').selectOption({ label: 'v2' });
    await page.getByRole('button', { name: 'Save version comparison' }).click();
    await page.getByText('v1 → v2 · 4 section changes').waitFor();
    const comparisonUrl = page.url();
    const comparisonId = new URL(comparisonUrl).pathname.split('/').at(-1);
    const changed = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: 'changed', exact: true }) });
    await changed.getByText('Allow the receiver ten minutes', { exact: false }).waitFor();
    await changed.getByText('Use the revised procedure.').waitFor();
    await changed.getByRole('link', { name: /Open after passage/ }).click();
    await targetHeading.waitFor();
    assert.equal(new URL(page.url()).searchParams.get('version'), secondVersion);
    await page.goBack();
    await page.reload();
    await changed.getByText('Use the revised procedure.').waitFor();

    phase = 'responsive saved evidence and comparison with access boundaries';
    const researchViolations = [];
    for (const [url, label, content] of [[resultUrl, 'saved-evidence', question],
      [comparisonUrl, 'version-comparison', 'Browser workflow guide']]) {
      await page.goto(url);
      await page.getByRole('heading', { name: content, exact: true }).waitFor();
      for (const size of sizes) {
        await page.setViewportSize(size);
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.screenshot({ path: resolve(artifactDir, `${label}-${size.width}x${size.height}.png`), fullPage: true });
      }
      await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
      researchViolations.push(...await page.evaluate(async () => (await window.axe.run()).violations.map(({ id }) => id)));
    }
    assert.deepEqual(researchViolations, [], `axe rule IDs: ${researchViolations.join(', ')}`);

    phase = 'evaluation draft review and owner freeze boundary';
    const collectionId = new URL(uploadResponse.url()).pathname.split('/').at(-2);
    const sourceResponse = await page.request.get(`${origin}/api/v1/tenants/${tenantA}/versions/${secondVersion}/source`);
    assert.equal(sourceResponse.status(), 200);
    const manual = (await sourceResponse.json()).data;
    const supporting = manual.sections.find(section => section.content.includes('Use the revised procedure.'));
    assert.ok(supporting);
    const candidateQuestion = 'Which procedure does the verification window use?';
    await page.getByRole('link', { name: 'Evaluation Registry' }).click();
    await page.getByText('Import evaluation draft', { exact: true }).click();
    await page.getByLabel('Draft suite JSON').fill(JSON.stringify({
      collection_id: collectionId, name: 'Browser review fixture', kind: 'gold',
      items: [{ family_id: 'procedure', split: 'development', question: candidateQuestion,
        labels: { answerable: true, document_version_ids: [secondVersion], section_ids: [supporting.id],
          supported_claims: ['Use the revised procedure.'] } }],
    }));
    const draftResponse = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname.endsWith('/evaluation-suites'));
    await page.getByRole('button', { name: 'Create draft' }).click();
    assert.equal((await draftResponse).status(), 201);
    await page.getByRole('heading', { name: 'Browser review fixture' }).waitFor();
    const evaluationUrl = page.url();
    const evaluationId = new URL(evaluationUrl).pathname.split('/').at(-1);
    await page.getByText('Draft · 0 of 1 approved', { exact: true }).waitFor();
    const questionPicker = page.getByRole('combobox', { name: 'Question', exact: true });
    await questionPicker.selectOption({ label: `development · ${candidateQuestion}` });
    await page.getByRole('button', { name: `Source ${secondVersion}`, exact: true }).click();
    await page.getByText('Proposed supporting passage', { exact: true }).waitFor();
    await page.getByLabel('Decision').selectOption('approve');
    await page.getByRole('checkbox', { name: /I reviewed this exact revision/ }).check();
    await page.getByRole('button', { name: 'Record review' }).click();
    await page.getByText('Draft · 1 of 1 approved', { exact: true }).waitFor();
    await page.getByText('Freeze reviewed suite', { exact: true }).click();
    await page.getByLabel('Exposure from selection or error analysis').selectOption('uncertain');
    await page.getByLabel('Disclosure and reviewer overlap').fill('Synthetic browser test fixture.');
    await page.getByRole('checkbox', { name: /Freeze this manifest/ }).check();
    await page.getByRole('button', { name: 'Freeze suite' }).click();
    await page.getByRole('alert').getByText('Check the suite’s split counts before freezing it.').waitFor();
    await page.reload();
    await page.getByText('Draft · 1 of 1 approved', { exact: true }).waitFor();
    await questionPicker.selectOption({ label: `development · ${candidateQuestion}` });
    await page.getByRole('heading', { name: candidateQuestion, exact: true }).waitFor();
    await page.getByText(/^Approved item ID [0-9a-f-]{36}$/).waitFor();
    await page.getByRole('button', { name: `Source ${secondVersion}`, exact: true }).click();
    await page.getByText('Proposed supporting passage', { exact: true }).waitFor();
    const exactPassage = page.getByRole('link', { name: 'Open exact passage', exact: true });
    const evidenceLink = new URL(await exactPassage.getAttribute('href'), origin);
    assert.equal(evidenceLink.searchParams.get('version'), secondVersion);
    assert.equal(evidenceLink.searchParams.get('passage'), supporting.id);
    const evaluationViolations = [];
    for (const size of sizes) {
      await page.setViewportSize(size);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({ path: resolve(artifactDir, `evaluation-review-${size.width}x${size.height}.png`), fullPage: true });
    }
    await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
    evaluationViolations.push(...await page.evaluate(async () => (await window.axe.run()).violations.map(({ id }) => id)));
    assert.deepEqual(evaluationViolations, [], `axe rule IDs: ${evaluationViolations.join(', ')}`);
    await exactPassage.click();
    await reader.getByRole('heading', { name: supporting.heading, exact: true }).waitFor();
    await reader.getByText('Use the revised procedure.', { exact: false }).waitFor();

    await tenant.selectOption({ label: 'Synthetic tenant b' });
    const tenantB = await tenant.inputValue();
    assert.equal((await page.request.get(queryApi.replace(tenantA, tenantB))).status(), 404);
    assert.equal((await page.request.get(
      `${origin}/api/v1/tenants/${tenantB}/comparisons/${comparisonId}`)).status(), 404);
    assert.equal((await page.request.get(
      `${origin}/api/v1/tenants/${tenantB}/evaluation-suites/${evaluationId}`)).status(), 404);
    await page.getByRole('link', { name: 'Collections', exact: true }).click();
    await page.getByRole('link', { name: 'Synthetic collection b' }).click();
    await page.getByRole('button', { name: 'Synthetic document b' }).click();
    await page.getByRole('button', { name: 'Read source' }).click();
    await page.getByText('Example text', { exact: true }).waitFor();
    assert.equal(await page.getByRole('button', { name: 'New document' }).count(), 0);
    assert.equal(await page.getByText('Browser workflow guide').count(), 0);
    const mixedScope = new URL(page.url());
    mixedScope.searchParams.set('version', new URL(passageUrl).searchParams.get('version'));
    mixedScope.searchParams.set('passage', new URL(passageUrl).searchParams.get('passage'));
    await page.goto(mixedScope.href);
    await reader.getByRole('alert').getByText('This source version is unavailable.').waitFor();
    assert.equal(await reader.getByText('verify-window', { exact: true }).count(), 0);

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
      viewports: sizes, accessibility_violations: [...violations, ...passageViolations, ...documentViolations,
        ...researchViolations, ...evaluationViolations],
      persisted_research: { query: resultId, revised_query: revisedResultId, comparison: comparisonId },
      checks: ['live readiness and retry', 'credential failure and real sign-in', 'literal source metadata',
        'responsive workspace', 'keyboard routing and focus', 'protected content gated during session reload',
        'tenant-scoped pending and empty states', 'browser offline list failure and live retry', 'role-aware settings', 'registry and reviews',
        'upload HTML and Markdown versions through the live worker and PostgreSQL',
        'focus the uploaded version, receive its live SSE and reload both immutable sources',
        'display parser rejection with SSE unavailable',
        'keyboard passage navigation, exact source permalink after reload and browser Back',
        'source request failure and live retry to the same passage',
        'four-viewport passage layout and mobile touch navigation, filter empty state, provenance and focus return',
        'unavailable cross-version passage, same-version recovery and cross-workspace link isolation',
        'build a real MiniLM index from the new upload, save an RRF result, and reopen its exact cited passage',
        'index the revised upload, save and reopen a second RRF result, and inspect the exact revised passage',
        'save private feedback and reopen the persisted rating',
        'save and reopen a comparison of both uploads, align the changed heading, and open the revised source',
        'saved research desktop and mobile layouts, automated accessibility and cross-tenant denial',
        'import and review a synthetic evaluation draft, inspect its source, reject an invalid split and verify tenant denial',
        'responsive source reader and viewer tenant isolation', 'unauthorized deep link and session revocation'],
    }, null, 2) + '\n');
  } catch (error) {
    const safeRuleIds = error instanceof assert.AssertionError &&
      /^axe rule IDs: [a-z0-9, -]+$/m.test(error.message.split('\n')[0]) ? error.message.split('\n')[0] : '';
    const line = /browser\.mjs:(\d+):\d+/.exec(error.stack ?? '')?.[1];
    if (page && phase.includes('revised')) {
      await page.screenshot({ path: resolve(artifactDir, 'revised-journey-failure.png'), timeout: 3000 }).catch(() => {});
    }
    if (page && phase.includes('evaluation')) {
      await page.screenshot({ path: resolve(artifactDir, 'evaluation-journey-failure.png'), timeout: 3000 }).catch(() => {});
    }
    throw new Error(`Browser verification failed during ${phase}.${line ? ' Test line ' + line + '.' : ''}${safeRuleIds ? ' ' + safeRuleIds : ''}`);
  } finally {
    await browser?.close();
    await frontend?.close();
  }
}

checkBrowser().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
