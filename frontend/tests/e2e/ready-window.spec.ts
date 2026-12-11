import { createHash } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { expect, test } from '@playwright/test';

import { launchElectronE2E } from './harness';
import { saveScreenshot } from './screenshots';

const reviewedText = '金曜日までに返答案を確認する。';
const reviewedName = '返信案.txt';

function seedReady(dbPath: string, owner: string): void {
  const now = Date.now();
  const verifiedAt = new Date(now).toISOString();
  const db = new DatabaseSync(dbPath);
  try {
    db.exec('PRAGMA busy_timeout=5000');
    const suggestion = db.prepare(
      "INSERT INTO agent_suggestions (suggestion_id, user_id, status, created_at, updated_at) VALUES (?, ?, 'success', ?, ?)"
    );
    const file = db.prepare(
      'INSERT INTO verified_suggestion_files (suggestion_id, filename, content, content_sha256, verified_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)'
    );
    const specimens = [
      { id: 'ready-discard', filename: '不要なメモ.txt', content: '確認済み', hours: 24 },
      { id: 'ready-reply', filename: reviewedName, content: reviewedText, hours: 48 },
      { id: 'ready-expired', filename: '期限切れ.txt', content: '期限切れ', hours: -1 },
    ];
    for (const { id, filename, content, hours } of specimens) {
      suggestion.run(id, owner, verifiedAt, verifiedAt);
      const bytes = Buffer.from(content, 'utf8');
      file.run(
        id,
        filename,
        bytes,
        createHash('sha256').update(bytes).digest('hex'),
        verifiedAt,
        new Date(now + hours * 60 * 60 * 1_000).toISOString()
      );
    }
  } finally {
    db.close();
  }
}

// eslint-disable-next-line no-empty-pattern
test('Ready previews files and makes a TODO only when the user adds one', async ({}, testInfo) => {
  const { harness, stop } = await launchElectronE2E();
  try {
    const { app, page } = harness;
    const todos = () =>
      page.evaluate(() =>
        window
          .electron!.todos!.list({ scope: 'all', project: 'any' })
          .then(({ page }) => page.items)
      );
    await expect
      .poll(() => todos().catch((error: Error) => error.message), { timeout: 90_000 })
      .toEqual([]);
    const owner = await page.evaluate(async () => {
      const state = await window.electron!.auth!.getState();
      const runtime = state.runtimeState;
      if (runtime.status !== 'ready') throw new Error('Local owner has not initialized.');
      return runtime.owner.id;
    });
    await page.getByRole('button', { name: 'Ready' }).click();
    await expect(page.getByText('使える成果物はありません')).toBeVisible();
    seedReady(path.resolve(harness.localArtifactRoot, '../local-backend.sqlite3'), owner);
    await page.evaluate(() => window.dispatchEvent(new Event('focus')));
    const title = page.getByRole('button', { name: '返信案', exact: true });
    const adopt = page.getByRole('button', { name: '返信案をTODOに追加' });
    const discard = page.getByRole('button', { name: '返信案を破棄' });
    await expect(title).toBeVisible();
    await expect(page.getByText('期限切れ')).toHaveCount(0);
    const resize = async (width: number) => {
      await app.evaluate(({ BrowserWindow }, size) => {
        BrowserWindow.getFocusedWindow()?.setSize(size, 900);
      }, width);
      await expect.poll(() => page.evaluate(() => window.innerWidth)).toBe(width);
    };
    for (const [width, name] of [
      [1200, 'ready-wide-ja'],
      [960, 'ready-narrow-ja'],
    ] as const) {
      await resize(width);
      await title.focus();
      await page.keyboard.press('Tab');
      await expect(adopt).toBeFocused();
      await page.keyboard.press('Tab');
      await expect(discard).toBeFocused();
      const adoptBox = (await adopt.boundingBox())!;
      const discardBox = (await discard.boundingBox())!;
      expect(
        discardBox.y > adoptBox.y || (discardBox.y === adoptBox.y && discardBox.x > adoptBox.x)
      ).toBe(true);
      expect(
        await page
          .locator('.ready-page__panel')
          .evaluate((panel) => panel.scrollWidth <= panel.clientWidth)
      ).toBe(true);
      await saveScreenshot(page, testInfo, name);
    }
    await resize(1200);
    await title.focus();
    await page.keyboard.press('Enter');
    await expect(page.getByText(reviewedText)).toBeVisible();
    await expect(page.getByRole('button', { name: /保存/ })).toHaveCount(0);
    await saveScreenshot(page, testInfo, 'ready-preview-ja');

    await page.getByRole('button', { name: '不要なメモを破棄' }).click();
    await expect(page.getByText('不要なメモ', { exact: true })).toHaveCount(0);
    expect(await todos()).toEqual([]);

    await adopt.click();
    await expect(title).toHaveCount(0);
    expect(await todos()).toHaveLength(1);
    await page.getByRole('link', { name: 'TODOを開く' }).click();
    await expect(page.getByRole('heading', { name: '採用した成果物' })).toBeVisible();
    await saveScreenshot(page, testInfo, 'ready-adopted-todo-ja');
    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: `${reviewedName}を保存` }).click();
    const file = await download;
    expect(file.suggestedFilename()).toBe(reviewedName);
    expect(await readFile((await file.path())!, 'utf8')).toBe(reviewedText);
  } finally {
    await stop({ keepArtifacts: testInfo.status !== testInfo.expectedStatus });
  }
});
