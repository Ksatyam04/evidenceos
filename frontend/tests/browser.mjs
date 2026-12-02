import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
import { relative, resolve } from 'node:path';
import { chromium } from 'playwright-core';
import { preview } from 'vite';

const apiPort = Number(process.env.EVIDENCEOS_TEST_API_PORT);
const artifactDir = resolve(process.env.EVIDENCEOS_BROWSER_ARTIFACT_DIR ?? '.');
const location = relative('.cache/verification', artifactDir);
const host = '127.0.0.1';

async function checkBrowser() {
  if (!Number.isInteger(apiPort) || apiPort < 1 || apiPort > 65535 || !/^[\w+-]+$/.test(location)) {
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
        port: 0,
        strictPort: true,
        proxy: { '^/health/(live|ready)$': `http://${host}:${apiPort}` },
      },
    });
    const port = frontend.httpServer.address().port;

    phase = 'installed browser launch';
    browser = await chromium.launch({
      ...(process.env.EVIDENCEOS_BROWSER_EXECUTABLE
        ? { executablePath: process.env.EVIDENCEOS_BROWSER_EXECUTABLE }
        : { channel: 'msedge' }),
      timeout: 15_000,
    });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.setDefaultTimeout(15_000);
    let pageErrors = 0;
    page.on('pageerror', () => { pageErrors += 1; });
    const status = page.getByRole('status');
    const retry = page.getByRole('button', { name: 'Check connection' });

    phase = 'built frontend page load';
    const response = await page.goto(`http://${host}:${port}/`);
    assert.equal(response.status(), 200);
    await page.getByRole('heading', { name: 'Local foundation' }).waitFor();
    phase = 'live PostgreSQL readiness through the frontend proxy';
    await status.getByText('Local prerequisites ready').waitFor();
    await page.screenshot({ path: resolve(artifactDir, 'desktop.png') });

    phase = 'keyboard retry and connection recovery';
    const disconnect = (route) => route.abort('connectionfailed');
    await page.route('**/health/ready', disconnect);
    await page.keyboard.press('Tab');
    assert.equal(await retry.evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press('Enter');
    await status.getByText('API unavailable').waitFor();
    await page.unroute('**/health/ready', disconnect);
    await retry.click();
    await status.getByText('Local prerequisites ready').waitFor();

    phase = 'responsive layout';
    const widths = [1440, 768, 390];
    for (const width of widths) {
      await page.setViewportSize({ width, height: 900 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    }
    await page.screenshot({ path: resolve(artifactDir, 'mobile.png') });
    assert.equal(pageErrors, 0);

    phase = 'browser report';
    await writeFile(resolve(artifactDir, 'browser.json'), JSON.stringify({
      mode: 'synthetic_fixture', browser_version: browser.version(), widths,
      checks: ['live readiness', 'keyboard retry', 'simulated disconnect and live recovery', 'responsive layout'],
    }, null, 2) + '\n');
  } catch {
    throw new Error(`Browser verification failed during ${phase}.`);
  } finally {
    await browser?.close();
    await frontend?.close();
  }
}

checkBrowser().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
