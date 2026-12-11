import { expect, test } from '@playwright/test';
import type { ViteDevServer } from 'vite';

import type { TodoView } from '../../electron/src/todos/todoContracts';
import { startRendererServer } from './rendererServer';
import { saveScreenshot } from './screenshots';
import { installTaskDrafts } from './taskDrafts';

let vite: ViteDevServer;
test.beforeAll(async () => {
  vite = await startRendererServer();
});
test.afterAll(async () => vite.close());
test.use({ locale: 'ja-JP', timezoneId: 'Asia/Tokyo', colorScheme: 'dark' });

test('Ready refreshes on focus, opens the file, and makes a TODO only when added', async ({
  page,
}, testInfo) => {
  const reviewedText = '金曜日までに返答案を確認する。';
  const fileName = '返信案.txt';
  const adopted: TodoView = {
    todo_id: 'saved-reply',
    text: '返信案',
    author: 'user',
    origin: { kind: 'written' },
    starts_on: null,
    due: null,
    project_id: null,
    organization_id: null,
    state: { kind: 'working', note: null },
    deletion_request: null,
    auto_completion: null,
    appended: [],
    conversation: { kind: 'none' },
  };
  const reply = {
    id: 'reply',
    title: '返信案',
    filename: fileName,
    expires_at: '2026-12-13T03:00:00Z',
  };
  const mail = {
    id: 'mail',
    title: '不要なメモ',
    filename: '不要なメモ.txt',
    expires_at: '2026-12-12T03:00:00Z',
  };
  let items = [mail];
  let todos: TodoView[] = [];
  await page.exposeFunction('readyTestList', () => items);
  await page.exposeFunction('readyTestTodos', () => todos);
  await page.exposeFunction('readyTestAdopt', (id: string) => {
    if (!items.some((item) => item.id === id)) return null;
    items = items.filter((item) => item.id !== id);
    todos = [adopted];
    return adopted.todo_id;
  });
  await page.exposeFunction('readyTestDiscard', (id: string) => {
    items = items.filter((item) => item.id !== id);
  });
  await page.clock.setFixedTime(new Date('2026-12-11T03:00:00Z'));
  await page.addInitScript(
    ({ reviewedText, fileName }) => {
      if (window.top !== window) return;
      localStorage.setItem('pantaray_ui_language', 'ja');
      const noop = () => {};
      const subscribe = () => noop;
      const owner = { id: 'ready-fixture', kind: 'guest' };
      const bridge = window as Window & {
        readyTestList: () => Promise<unknown>;
        readyTestTodos: () => Promise<TodoView[]>;
        readyTestAdopt: (id: string) => Promise<string | null>;
        readyTestDiscard: (id: string) => Promise<void>;
      };
      Object.defineProperty(window, 'electron', {
        value: {
          process: { platform: 'darwin', env: { NODE_ENV: 'test' } },
          ipcRenderer: { on: subscribe, send: noop },
          ui: {
            initialLanguage: 'ja',
            getLanguage: async () => 'ja',
            onLanguageChanged: subscribe,
          },
          workspaceSettings: {
            get: async () => ({
              read_access_scope: 'workspace',
              organizations: [],
              projects: [],
              folders: [],
            }),
          },
          auth: {
            getState: async () => ({
              authStatus: 'unauthenticated',
              isLoggedIn: false,
              user: null,
              runtimeState: { status: 'ready', message: null, owner },
            }),
            onStateChanged: subscribe,
          },
          onboarding: { getState: async () => ({ status: 'completed' }) },
          aiConnection: { getState: () => new Promise(() => {}), onChanged: subscribe },
          chat: {
            listItems: async () => ({ items: [], next_cursor: null }),
            getTurnState: async () => null,
            onItemAppended: subscribe,
            onTurnState: subscribe,
          },
          orchestration: { onStatus: subscribe, onEvent: subscribe },
          suggestions: { onSnapshot: subscribe },
          actions: { onConversationUpdated: subscribe },
          history: {
            fetch: async () => ({
              data: [],
              nextCursor: null,
              unreadActionIds: [],
              error: null,
              errorCode: null,
            }),
            readItem: async () => null,
            onChanged: subscribe,
          },
          todos: {
            list: async () => ({
              page: { items: await bridge.readyTestTodos(), today: '2026-12-11' },
              unreadTodoIds: [],
            }),
            listReady: bridge.readyTestList,
            readReadyFile: async () => new TextEncoder().encode(reviewedText).buffer,
            adoptReady: ({ id }: { id: string }) => bridge.readyTestAdopt(id),
            discardReady: ({ id }: { id: string }) => bridge.readyTestDiscard(id),
            readAdoptedFileName: async ({ id }: { id: string }) =>
              (await bridge.readyTestTodos()).some((todo) => todo.todo_id === id) ? fileName : null,
            onChanged: subscribe,
          },
        },
      });
    },
    { reviewedText, fileName }
  );
  await installTaskDrafts(page);

  await page.goto(vite.resolvedUrls!.local[0] + '#/history');
  await page.getByRole('button', { name: 'Ready' }).click();
  await expect(page.getByRole('button', { name: mail.title, exact: true })).toBeVisible();
  items.push(reply);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  const title = page.getByRole('button', { name: reply.title, exact: true });
  const adopt = page.getByRole('button', { name: '返信案をTODOに追加' });
  const discard = page.getByRole('button', { name: '返信案を破棄' });
  await expect(title).toBeVisible();
  for (const width of [1360, 640]) {
    await page.setViewportSize({ width, height: 780 });
    await title.focus();
    await page.keyboard.press('Tab');
    await expect(adopt).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(discard).toBeFocused();
    const before = (await adopt.boundingBox())!;
    const after = (await discard.boundingBox())!;
    expect(after.y > before.y || (after.y === before.y && after.x > before.x)).toBe(true);
    await saveScreenshot(page, testInfo, `ready-ja-${width}`);
  }
  await title.press('Enter');
  await expect(page.getByText(reviewedText)).toBeVisible();
  await expect(page.getByRole('button', { name: /保存/ })).toHaveCount(0);

  await page.getByRole('button', { name: '不要なメモを破棄' }).click();
  await expect(page.getByRole('button', { name: mail.title, exact: true })).toHaveCount(0);
  expect(todos).toHaveLength(0);
  await adopt.click();
  await page.getByRole('link', { name: 'TODOを開く' }).click();
  await expect(page.getByRole('heading', { name: '採用した成果物' })).toBeVisible();
  expect(todos).toHaveLength(1);
  await expect(page.getByRole('button', { name: `${fileName}を保存` })).toBeVisible();
});
