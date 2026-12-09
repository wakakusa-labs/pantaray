import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';
import type { ActionLiveUpdate } from '../../../electron/src/actions/actionLiveCore';
import { createActionPage } from './actionTaskFixtures';
import { createTaskDraftBridge } from '@/tests/taskDraftBridge';
import { TaskWorkspace } from './TaskWorkspace';

type ActionFiles = NonNullable<NonNullable<Window['electron']>['actionFiles']>;

let listeners: Set<(update: ActionLiveUpdate) => void>;
const read = vi.fn<ActionFiles['read']>();
const readCommentary = vi.fn<ActionFiles['readCommentary']>();
const openInApp = vi.fn<ActionFiles['openInApp']>();
const quickLook = vi.fn<ActionFiles['quickLook']>();
const reveal = vi.fn<ActionFiles['reveal']>();
const openWithApp = vi.fn<ActionFiles['openWithApp']>();
const revealLink = vi.fn<ActionFiles['open']>();
const writeText = vi.fn(async (_text: string) => {});
type BrowserView = NonNullable<NonNullable<Window['electron']>['browserView']>;
const watch = vi.fn<BrowserView['watch']>();
const unwatch = vi.fn<BrowserView['unwatch']>();

const ANSWER = [
  'Rebuilt the quote: [quote_v3.html](pantaray-file:///work/quote/quote_v3.html)',
  'and the mail pantaray-file:///work/quote/mail.md , the summary pantaray-file:///work/quote/summary.pdf',
  'with pantaray-file:///work/quote/run.log , pantaray-file:///work/quote/chart.png and pantaray-file:///work/quote/rates.xlsx',
  'and the memo pantaray-file:///work/quote/memo.docx',
].join('\n');

function emitPage(
  page: ReturnType<typeof createActionPage>,
  pageVersion: number,
  appBrowserLive = false
) {
  act(() =>
    listeners.forEach((listener) =>
      listener({
        kind: 'action_updated',
        snapshot: {
          actionId: 'act-1',
          page,
          pageVersion,
          transientToolSteps: [],
          approvalBlockers: [],
          userBrowserWaits: [],
          appBrowserLive,
          lifecycle: null,
        },
      })
    )
  );
}

/** The first run's answer, then a follow-up run that finished later. */
function followUpPage() {
  const first = createActionPage('act-1', 'success', 'run-1');
  first.runs[0].final_output = ANSWER;
  const second = createActionPage('act-1', 'success', 'run-2');
  second.runs[0].started_at = '2026-10-10T00:01:00.000000Z';
  second.runs[0].completed_at = '2026-10-10T00:01:05.000000Z';
  // A page lists its runs newest first.
  return { ...second, runs: [...second.runs, ...first.runs] };
}

const toolStep = (step_id: string, step_number: number, label: string) => ({
  step_kind: 'tool' as const,
  step_id,
  step_number,
  label,
  status: 'success' as const,
  outcome: 'completed' as const,
  subject: null,
  output_preview: null,
  output_available: false,
  images: [],
  file_edit: null,
  network_hosts: [],
  hook_id: null,
});

async function renderFinishedTask() {
  const rendered = render(
    <UiLanguageProvider initialLanguage="ja">
      <TaskWorkspace actionId="act-1" title="見積書を作り直す" onAddProject={() => {}} />
    </UiLanguageProvider>
  );
  await screen.findByRole('textbox', { name: 'メッセージ' });
  const page = createActionPage('act-1', 'success');
  page.runs[0].final_output = ANSWER;
  emitPage(page, 1);
  return rendered;
}

const chip = (name: string) =>
  within(screen.getByRole('group', { name: 'この作業の成果物' })).getByRole('button', {
    name: new RegExp(name),
  });

/** Opens the preview's 開く menu and lists its items. */
function openMenu(): HTMLElement[] {
  fireEvent.click(screen.getByRole('button', { name: '開く' }));
  return screen.getAllByRole('menuitem');
}
const menuItem = (name: string) => screen.getByRole('menuitem', { name });

beforeEach(() => {
  listeners = new Set();
  read.mockReset();
  readCommentary.mockReset();
  openInApp.mockReset().mockResolvedValue({ kind: 'opened' });
  quickLook.mockReset().mockResolvedValue({ kind: 'shown' });
  reveal.mockReset().mockResolvedValue({ kind: 'revealed' });
  openWithApp.mockReset().mockResolvedValue({ kind: 'opened' });
  revealLink.mockReset().mockResolvedValue(undefined);
  writeText.mockReset();
  watch.mockReset().mockResolvedValue({ kind: 'watching', watchId: 'w-1' });
  unwatch.mockReset().mockResolvedValue(undefined);
  Object.defineProperty(window, 'electron', {
    configurable: true,
    value: {
      actions: {
        openConversation: vi.fn(async () => {}),
        submitMessage: vi.fn(() => new Promise(() => {})),
        resumeAction: vi.fn(() => new Promise(() => {})),
        readConversationPage: vi.fn(),
        readToolOutputPage: vi.fn(),
        ...createTaskDraftBridge().window(),
        discardAttachment: vi.fn(),
        onConversationUpdated: (callback: (update: ActionLiveUpdate) => void) => {
          listeners.add(callback);
          return () => listeners.delete(callback);
        },
      },
      orchestration: { send: vi.fn() },
      actionFiles: {
        open: revealLink,
        read,
        readCommentary,
        openInApp,
        quickLook,
        reveal,
        openWithApp,
      },
      clipboard: { writeText },
      browserView: { watch, unwatch, onUpdate: () => () => {} },
    },
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('TaskWorkspace', () => {
  it('opens a document beside the conversation and closes it, keeping the draft', async () => {
    const pdfUrl = 'pantaray-action-file://local/?kind=action&path=quote_v3.html&render=r1';
    read.mockResolvedValue({ kind: 'pdf', url: pdfUrl });
    const { container } = await renderFinishedTask();
    const message = screen.getByRole('textbox', { name: 'メッセージ' });
    fireEvent.change(message, { target: { value: '単価をもう一度確認して' } });
    expect(chip('quote_v3.html').getAttribute('aria-pressed')).toBe('false');

    fireEvent.click(chip('quote_v3.html'));
    const preview = await screen.findByRole('region', { name: 'quote_v3.html' });
    expect(read).toHaveBeenCalledWith({
      target: { kind: 'action', id: 'act-1' },
      path: '/work/quote/quote_v3.html',
    });
    expect(chip('quote_v3.html').getAttribute('aria-pressed')).toBe('true');
    expect(container.querySelector('.action-task--split')).not.toBeNull();

    // The page as the PDF main printed of it.
    const frame = await waitFor(() => {
      const found = preview.querySelector('iframe');
      expect(found).not.toBeNull();
      return found as HTMLIFrameElement;
    });
    expect(frame.getAttribute('src')).toBe(pdfUrl);

    // The conversation stayed mounted: the same composer still holds the draft.
    expect(screen.getByRole('textbox', { name: 'メッセージ' })).toBe(message);
    expect((message as HTMLTextAreaElement).value).toBe('単価をもう一度確認して');

    fireEvent.click(screen.getByRole('button', { name: 'プレビューを閉じる' }));
    expect(screen.queryByRole('region', { name: 'quote_v3.html' })).toBeNull();
    expect(container.querySelector('.action-task--split')).toBeNull();
    expect(chip('quote_v3.html').getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByRole('textbox', { name: 'メッセージ' })).toBe(message);
    expect((message as HTMLTextAreaElement).value).toBe('単価をもう一度確認して');
  });

  it('previews the frozen PDF by its exact commentary link, with no mutable fallback or commands', async () => {
    const preparedUrl = 'pantaray-action-file://local/?kind=action&id=act-1&render=frozen';
    readCommentary.mockResolvedValueOnce({ kind: 'pdf', url: preparedUrl });
    readCommentary.mockResolvedValueOnce({ kind: 'unavailable', reason: 'not_found' });
    await renderFinishedTask();
    const page = createActionPage('act-1', 'processing');
    page.runs[0].entries = [
      {
        step_kind: 'assistant',
        step_id: 'step-7',
        feedback_source_step_id: 'step-7',
        step_number: 1,
        content:
          '[公開版](pantaray-file:///work/reports/sub/../Report%20%231.pdf) ' +
          '[別資料](pantaray-file:///work/reports/other.pdf)',
      },
    ];
    emitPage(page, 2);

    fireEvent.click(screen.getByRole('button', { name: '公開版' }));
    const ready = await screen.findByRole('region', { name: 'Report #1.pdf' });
    expect(readCommentary).toHaveBeenCalledWith({
      actionId: 'act-1',
      stepId: 'step-7',
      path: '/work/reports/sub/../Report #1.pdf',
    });
    await waitFor(() => expect(ready.querySelector('iframe')).toHaveAttribute('src', preparedUrl));
    expect(within(ready).getByText('この発言時点の版')).toBeVisible();
    expect(
      within(ready)
        .getAllByRole('button')
        .map((button) => button.getAttribute('aria-label'))
    ).toEqual(['プレビューを閉じる']);

    act(() => listeners.forEach((listener) => listener({ kind: 'reset' })));
    expect(screen.queryByRole('region', { name: 'Report #1.pdf' })).toBeNull();
    emitPage(page, 3);

    fireEvent.click(screen.getByRole('button', { name: '別資料' }));
    const missing = await screen.findByRole('region', { name: 'other.pdf' });
    expect(
      await within(missing).findByText('この発言時点のファイルを表示できません。')
    ).toBeVisible();
    expect(missing.querySelector('iframe')).toBeNull();
    expect(read).not.toHaveBeenCalled();
    expect(revealLink).not.toHaveBeenCalled();
  });

  it('renders a Markdown document and says when only its beginning is shown', async () => {
    read.mockResolvedValue({ kind: 'text', text: '# 送付メール\n\n本文', truncated: true });
    await renderFinishedTask();
    fireEvent.click(chip('mail.md'));
    expect(await screen.findByRole('heading', { level: 1, name: '送付メール' })).toBeTruthy();
    expect(screen.getByText('途中まで表示しています。')).toBeTruthy();
    // Text reads here already, so Quick Look is not offered.
    expect(openMenu().map((item) => item.textContent)).toEqual([
      'Finder で表示',
      '既定のアプリで開く',
      'アプリを選んで開く…',
    ]);

    // Its chip again closes the preview.
    fireEvent.click(chip('mail.md'));
    expect(screen.queryByRole('region', { name: 'mail.md' })).toBeNull();
  });

  it('shows other text as it is, an image as a picture, and a PDF in the PDF viewer', async () => {
    read.mockResolvedValueOnce({ kind: 'text', text: 'step 1 ok\nstep 2 ok', truncated: false });
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:chart');
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    await renderFinishedTask();

    fireEvent.click(chip('run.log'));
    expect((await screen.findByText(/step 2 ok/)).tagName).toBe('PRE');

    read.mockResolvedValueOnce({ kind: 'image', bytes: new Uint8Array([1]), mime: 'image/png' });
    fireEvent.click(chip('chart.png'));
    expect((await screen.findByRole('img', { name: 'chart.png' })).getAttribute('src')).toBe(
      'blob:chart'
    );

    fireEvent.click(chip('summary.pdf'));
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:chart');
    const frame = screen.getByTitle('summary.pdf');
    expect(frame.getAttribute('src')).toMatch(
      /^pantaray-action-file:\/\/local\/\?kind=action&id=act-1&path=%2Fwork%2Fquote%2Fsummary\.pdf&revision=run-1/
    );
    // A sandboxed frame turns the PDF viewer off.
    expect(frame.hasAttribute('sandbox')).toBe(false);
    expect(read).toHaveBeenCalledTimes(2);
  });

  it('opens a file it cannot show from the 開く menu, each way through its own call', async () => {
    read.mockResolvedValue({ kind: 'unavailable', reason: 'binary' });
    await renderFinishedTask();
    fireEvent.click(chip('run.log'));
    const preview = await screen.findByRole('region', { name: 'run.log' });
    expect(await screen.findByText('このファイルはここでは表示できません。')).toBeTruthy();

    // A spreadsheet is never read here; the menu offers Quick Look for it.
    fireEvent.click(chip('rates.xlsx'));
    expect(preview.isConnected).toBe(false);
    expect(read).toHaveBeenCalledTimes(1);
    expect(screen.getByText('このファイルは「開く」から見られます。')).toBeTruthy();
    expect(openMenu().map((item) => item.textContent)).toEqual([
      'Finder で表示',
      'Quick Look で見る',
      '既定のアプリで開く',
      'アプリを選んで開く…',
    ]);

    const request = { target: { kind: 'action', id: 'act-1' }, path: '/work/quote/rates.xlsx' };
    const calls = [
      ['Finder で表示', reveal],
      ['Quick Look で見る', quickLook],
      ['既定のアプリで開く', openInApp],
      ['アプリを選んで開く…', openWithApp],
    ] as const;
    for (const [name, call] of calls) {
      fireEvent.click(menuItem(name));
      // Choosing closes the menu.
      expect(screen.queryByRole('menu')).toBeNull();
      await waitFor(() => expect(call).toHaveBeenCalledWith(request));
      if (name !== 'アプリを選んで開く…') openMenu();
    }
    for (const [, call] of calls) expect(call).toHaveBeenCalledTimes(1);
    expect(revealLink).not.toHaveBeenCalled();

    // Cancelling the app picker is no failure; an app that fails to open the file is.
    openWithApp.mockResolvedValueOnce({ kind: 'cancelled' });
    openMenu();
    fireEvent.click(menuItem('アプリを選んで開く…'));
    await waitFor(() => expect(openWithApp).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('alert')).toBeNull();

    openInApp.mockResolvedValue({ kind: 'unavailable', reason: 'open_failed' });
    openMenu();
    fireEvent.click(menuItem('既定のアプリで開く'));
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      'ファイルを開けませんでした。'
    );
  });

  it('moves through the 開く menu by keyboard and returns focus when it closes', async () => {
    read.mockResolvedValue({ kind: 'text', text: '# 送付メール', truncated: false });
    await renderFinishedTask();
    fireEvent.click(chip('mail.md'));
    const trigger = await screen.findByRole('button', { name: '開く' });
    expect(trigger.getAttribute('aria-haspopup')).toBe('menu');
    expect(trigger.getAttribute('aria-expanded')).toBe('false');

    const items = openMenu();
    expect(trigger.getAttribute('aria-expanded')).toBe('true');
    expect(trigger.getAttribute('aria-controls')).toBe(screen.getByRole('menu').id);
    expect(document.activeElement).toBe(items[0]);
    const menu = screen.getByRole('menu');
    fireEvent.keyDown(menu, { key: 'ArrowUp' });
    expect(document.activeElement).toBe(items[2]);
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(document.activeElement).toBe(items[0]);
    fireEvent.keyDown(menu, { key: 'End' });
    expect(document.activeElement).toBe(items[2]);
    fireEvent.keyDown(menu, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it('keeps open the file its suggestion had open, read from the suggestion', async () => {
    read.mockResolvedValue({ kind: 'text', text: '# Reply', truncated: false });
    render(
      <UiLanguageProvider initialLanguage="ja">
        <TaskWorkspace
          actionId="act-1"
          title="見積書を作り直す"
          initialPreview={{
            target: { kind: 'suggestion', id: 'sug-1' },
            file: { path: 'drafts/reply.md', name: 'reply.md', kind: 'markdown', label: 'MD' },
          }}
          onAddProject={() => {}}
        />
      </UiLanguageProvider>
    );

    expect(await screen.findByRole('heading', { name: 'Reply' })).toBeInTheDocument();
    expect(read).toHaveBeenCalledWith({
      target: { kind: 'suggestion', id: 'sug-1' },
      path: 'drafts/reply.md',
    });
  });

  it('opens a file an answer links in the preview, as its chip does', async () => {
    read.mockResolvedValue({ kind: 'text', text: '# 送付メール', truncated: false });
    await renderFinishedTask();

    fireEvent.click(screen.getByRole('link', { name: 'mail.md' }));
    expect(await screen.findByRole('region', { name: 'mail.md' })).toBeTruthy();
    expect(read).toHaveBeenCalledWith({
      target: { kind: 'action', id: 'act-1' },
      path: '/work/quote/mail.md',
    });
    expect(chip('mail.md').getAttribute('aria-pressed')).toBe('true');
    // Not Finder: the link stays in the app.
    expect(revealLink).not.toHaveBeenCalled();
  });

  it('copies the absolute path of the file and says so', async () => {
    read.mockResolvedValue({ kind: 'text', text: '# 送付メール', truncated: false });
    await renderFinishedTask();
    fireEvent.click(chip('mail.md'));

    fireEvent.click(await screen.findByRole('button', { name: /^パスをコピー: \// }));
    expect(await screen.findByText('コピーしました')).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith('/work/quote/mail.md');
  });

  it('reads the open file again when a later run finishes, as it may have rewritten it', async () => {
    read.mockResolvedValueOnce({ kind: 'text', text: '# 見積書 v1', truncated: false });
    await renderFinishedTask();
    fireEvent.click(chip('mail.md'));
    expect(await screen.findByRole('heading', { name: '見積書 v1' })).toBeTruthy();

    read.mockResolvedValueOnce({ kind: 'text', text: '# 見積書 v2', truncated: false });
    emitPage(followUpPage(), 2);
    expect(await screen.findByRole('heading', { name: '見積書 v2' })).toBeTruthy();
    expect(read).toHaveBeenCalledTimes(2);
    expect(read).toHaveBeenLastCalledWith({
      target: { kind: 'action', id: 'act-1' },
      path: '/work/quote/mail.md',
    });

    // The PDF frame's URL changes with the run, so it loads the file again.
    fireEvent.click(chip('summary.pdf'));
    expect(screen.getByTitle('summary.pdf').getAttribute('src')).toContain('revision=run-2');
  });

  it('shows a Word document as the page textutil made of it, without scripts', async () => {
    read.mockResolvedValue({
      kind: 'html',
      html: '<!DOCTYPE html><p>御見積書</p><script>parent.alert(1)</script>',
    });
    await renderFinishedTask();
    fireEvent.click(chip('memo.docx'));
    const frame = await waitFor(() => screen.getByTitle('memo.docx'));
    expect(read).toHaveBeenCalledWith({
      target: { kind: 'action', id: 'act-1' },
      path: '/work/quote/memo.docx',
    });
    // The app's origin lets the pane measure the page; scripts stay off.
    expect(frame.getAttribute('sandbox')).toBe('allow-same-origin');
    expect(frame.getAttribute('srcdoc')).toMatch(
      /^<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="default-src 'none';.*<p>御見積書<\/p>/
    );

    quickLook.mockResolvedValue({ kind: 'unavailable', reason: 'not_found' });
    openMenu();
    fireEvent.click(menuItem('Quick Look で見る'));
    expect(await screen.findByRole('alert')).toHaveProperty(
      'textContent',
      'ファイルを開けませんでした。'
    );
  });

  it('offers Quick Look for a document that will not convert', async () => {
    read.mockResolvedValue({ kind: 'unavailable', reason: 'conversion_failed' });
    await renderFinishedTask();
    fireEvent.click(chip('memo.docx'));
    expect(await screen.findByText('このファイルはここでは表示できません。')).toBeTruthy();
    expect(screen.queryByTitle('memo.docx')).toBeNull();
    openMenu();
    expect(menuItem('Quick Look で見る')).toBeTruthy();
  });

  it("offers the app's page on browser rows only while it is live, beside the conversation", async () => {
    const { container } = render(
      <UiLanguageProvider initialLanguage="ja">
        <TaskWorkspace actionId="act-1" title="見積書を作り直す" onAddProject={() => {}} />
      </UiLanguageProvider>
    );
    await screen.findByRole('textbox', { name: 'メッセージ' });
    const running = createActionPage('act-1', 'processing');
    running.runs[0].entries = [toolStep('read-1', 1, 'read'), toolStep('browser-1', 2, 'browser')];
    emitPage(running, 1, false);
    fireEvent.click(screen.getByRole('button', { name: /^Pantarayの作業 2/ }));
    expect(screen.getByText('ブラウザで確認')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'ブラウザを見る' })).toBeNull();

    emitPage(running, 1, true);
    // Beside the section's toggle and on the browser row only, never inside either control.
    const offers = screen.getAllByRole('button', { name: 'ブラウザを見る' });
    expect(offers).toHaveLength(2);
    for (const offer of offers) expect(offer.parentElement?.closest('button')).toBeNull();
    const open = offers.find((offer) => offer.closest('.action-conversation__tool'));
    expect(open?.closest('.action-conversation__tool')?.textContent).toContain('ブラウザで確認');
    if (!open) throw new Error('No browser row offers the page.');
    fireEvent.click(open);
    expect(await screen.findByRole('region', { name: 'ブラウザ' })).toBeTruthy();
    expect(container.querySelector('.action-task--split')).not.toBeNull();
    expect(watch).toHaveBeenCalledWith({ actionId: 'act-1' });
    await act(async () => {});

    fireEvent.click(screen.getByRole('button', { name: 'ブラウザの表示を閉じる' }));
    expect(screen.queryByRole('region', { name: 'ブラウザ' })).toBeNull();
    expect(unwatch).toHaveBeenCalledWith({ watchId: 'w-1' });

    emitPage(running, 1, false);
    expect(screen.queryByRole('button', { name: 'ブラウザを見る' })).toBeNull();
  });

  it("offers the app's page beside the folded section in progress, not beside finished ones", async () => {
    render(
      <UiLanguageProvider initialLanguage="ja">
        <TaskWorkspace actionId="act-1" title="見積書を作り直す" onAddProject={() => {}} />
      </UiLanguageProvider>
    );
    await screen.findByRole('textbox', { name: 'メッセージ' });
    const finished = createActionPage('act-1', 'success', 'run-1');
    finished.runs[0].entries = [toolStep('browser-1', 1, 'browser')];
    const running = createActionPage('act-1', 'processing', 'run-2');
    running.runs[0].started_at = '2026-10-10T00:01:00.000000Z';
    running.runs[0].entries = [toolStep('browser-2', 1, 'browser')];
    // A page lists its runs newest first.
    const page = { ...running, runs: [...running.runs, ...finished.runs] };
    emitPage(page, 1, false);
    expect(screen.getAllByRole('button', { name: /^Pantarayの作業 1/ })).toHaveLength(2);
    expect(screen.queryByRole('button', { name: 'ブラウザを見る' })).toBeNull();

    emitPage(page, 1, true);
    // Both sections stay folded; only the one in progress offers the page, beside its toggle.
    const [open] = screen.getAllByRole('button', { name: 'ブラウザを見る' });
    expect(screen.getAllByRole('button', { name: 'ブラウザを見る' })).toHaveLength(1);
    expect(open.parentElement?.closest('button')).toBeNull();
    expect(
      open.parentElement?.querySelector('[aria-expanded="false"]')?.getAttribute('aria-label')
    ).toMatch(/実行 2/);
    fireEvent.click(open);
    expect(await screen.findByRole('region', { name: 'ブラウザ' })).toBeTruthy();
    expect(watch).toHaveBeenCalledWith({ actionId: 'act-1' });
  });
});
