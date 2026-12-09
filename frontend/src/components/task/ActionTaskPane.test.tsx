import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';
import type { ActionConversationPage } from '../../../electron/src/actions/actionContracts';
import type {
  ActionApprovalBlocker,
  ActionLiveSnapshot,
  ActionLiveUpdate,
} from '../../../electron/src/actions/actionLiveCore';
import { ActionTaskPane } from './ActionTaskPane';
import { createActionPage } from './actionTaskFixtures';
import { expectIconButtonTooltips, expectTooltipIsName } from '@/tests/iconTooltip';
import { createTaskDraftBridge } from '@/tests/taskDraftBridge';

type Actions = NonNullable<NonNullable<Window['electron']>['actions']>;

function update(
  page: ActionConversationPage | null,
  pageVersion: number,
  extra: Partial<ActionLiveSnapshot> = {}
): ActionLiveUpdate {
  return {
    kind: 'action_updated',
    snapshot: {
      actionId: 'act-1',
      page,
      pageVersion,
      transientToolSteps: [],
      approvalBlockers: [],
      userBrowserWaits: [],
      appBrowserLive: false,
      lifecycle: null,
      ...extra,
    },
  };
}

const blocker: ActionApprovalBlocker = {
  actionId: 'act-1',
  processId: 'run-1',
  approvalSessionId: 'approval-1',
  toolRequestId: 'tool-request-1',
  toolId: 'bash',
  intentClass: 'process_exec_local',
  reviewReason: null,
  commandSummary: { kind: 'bash', command: 'pytest -q', timeout_ms: 600000 },
};

let listeners: Set<(update: ActionLiveUpdate) => void>;
const openConversation = vi.fn<Actions['openConversation']>();
const readConversationPage = vi.fn<Actions['readConversationPage']>();
const readFeedbackResult = vi.fn<Actions['readFeedbackResult']>();
const submitMessage = vi.fn<Actions['submitMessage']>();
const stopAction = vi.fn<NonNullable<NonNullable<Window['electron']>['actions']>['stopAction']>();
const submitApprovalDecision = vi.fn();
const writeText = vi.fn<(text: string) => Promise<void>>();
// The history → small window path, which opens or focuses the one that shows an Action.
const openSmall = vi.fn<(request: { actionId: string }) => Promise<void>>();
const onAddProject = vi.fn();
// Main's shared task drafts; the pane is one window of it.
let drafts = createTaskDraftBridge();

const emit = (next: ActionLiveUpdate) => act(() => listeners.forEach((listener) => listener(next)));

async function renderPane(props: Partial<Parameters<typeof ActionTaskPane>[0]> = {}) {
  const rendered = render(
    <UiLanguageProvider initialLanguage="en">
      <ActionTaskPane
        actionId="act-1"
        title="Rebuild the quote"
        onAddProject={onAddProject}
        {...props}
      />
    </UiLanguageProvider>
  );
  await screen.findByRole('textbox', { name: 'Message' });
  return rendered;
}

const primaryButton = (name: string) => screen.getByRole('button', { name });

// A pane whose composer an unresolved send holds.
const renderHeldPane = () =>
  render(
    <UiLanguageProvider initialLanguage="en">
      <ActionTaskPane actionId="act-1" title="Rebuild the quote" onAddProject={onAddProject} />
    </UiLanguageProvider>
  );

beforeEach(() => {
  drafts = createTaskDraftBridge();
  listeners = new Set();
  openConversation.mockReset().mockResolvedValue(undefined);
  readConversationPage.mockReset();
  readFeedbackResult.mockReset().mockResolvedValue(null);
  submitMessage.mockReset().mockReturnValue(new Promise(() => {}));
  stopAction.mockReset().mockReturnValue(new Promise(() => {}));
  submitApprovalDecision.mockReset().mockResolvedValue(undefined);
  writeText.mockReset().mockResolvedValue(undefined);
  onAddProject.mockReset();
  openSmall.mockReset().mockResolvedValue(undefined);
  Object.defineProperty(window, 'electron', {
    configurable: true,
    value: {
      actions: {
        openConversation,
        submitMessage: drafts.sending(submitMessage),
        resumeAction: vi.fn(() => new Promise(() => {})),
        stopAction,
        readConversationPage,
        readFeedbackResult,
        readToolOutputPage: vi.fn(),
        ...drafts.window(),
        discardAttachment: vi.fn(),
        onConversationUpdated: (callback: (update: ActionLiveUpdate) => void) => {
          listeners.add(callback);
          return () => listeners.delete(callback);
        },
      },
      history: { openConversation: openSmall },
      clipboard: { writeText },
      agentOverlay: {
        submitApprovalDecision,
      },
    },
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('ActionTaskPane', () => {
  it('shows the running step in plain text beside the title, and nothing once idle', async () => {
    await renderPane();
    const running = createActionPage('act-1', 'processing');
    running.runs[0].entries = [
      {
        step_kind: 'tool',
        step_id: 'tool-1',
        step_number: 1,
        label: 'read',
        status: 'processing',
        outcome: 'completed',
        subject: 'quote_v3.html',
        output_preview: null,
        output_available: false,
        images: [],
        file_edit: null,
        network_hosts: [],
        hook_id: null,
      },
    ];
    emit(update(running, 1));
    const state = () => document.querySelector('header .action-task__state');
    expect(state()?.textContent).toContain('quote_v3.html');

    emit(update(createActionPage('act-1', 'success'), 2));
    expect(state()).toBeNull();
  });

  it('names the task, and copies its conversation or its link', async () => {
    readConversationPage.mockResolvedValue(createActionPage('act-1', 'success'));
    await renderPane();
    expect(screen.getByRole('region', { name: 'Rebuild the quote' })).toBeTruthy();
    expect(screen.getByRole('heading', { level: 1, name: 'Rebuild the quote' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Copy conversation' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(readConversationPage).toHaveBeenCalledWith(
      expect.objectContaining({ actionId: 'act-1' })
    );
    expect(writeText.mock.calls[0][0]).toContain('answer of run-1');

    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }));
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith('pantaray://task/act-1'));
  });

  it.each([
    { notes: 'The current source does not include the final delivery date.' },
    { notes: undefined },
  ])('copies only the verified answer when notes are $notes', async ({ notes }) => {
    const answer = 'The revised estimate includes installation.';
    readFeedbackResult.mockResolvedValue({
      process_id: 'revision-1',
      feedback_step_id: 'feedback-1',
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      answer,
      ...(notes === undefined ? {} : { notes }),
      files: [],
    });
    await renderPane();
    emit(update(createActionPage('act-1', 'success'), 1));

    const revision = await screen.findByRole('region', { name: 'Verified revision' });
    const notesSection = within(revision).queryByRole('region', { name: 'Notes for you' });
    if (notes === undefined) {
      expect(notesSection).toBeNull();
    } else {
      expect(notesSection).toHaveTextContent(notes);
    }

    fireEvent.click(within(revision).getByRole('button', { name: 'Copy text' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledExactlyOnceWith(answer));
  });

  it('says so when the link could not be copied', async () => {
    readConversationPage.mockResolvedValue(createActionPage('act-1', 'success'));
    await renderPane();
    writeText.mockRejectedValueOnce(new Error('clipboard busy'));
    fireEvent.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t copy the link.');
  });

  it('opens the task small on request, and says so when it cannot', async () => {
    readConversationPage.mockResolvedValue(createActionPage('act-1', 'success'));
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = await renderPane();

    // The header's and the composer's icon buttons name themselves in the app's tooltip.
    expectIconButtonTooltips(container);
    const small = screen.getByRole('button', { name: 'Open small' });
    expectTooltipIsName(small);
    for (const name of ['Copy link', 'Copy conversation']) {
      expectTooltipIsName(screen.getByRole('button', { name }));
    }
    // Three header icons: the link, the small window, the copy.
    const header = within(screen.getByRole('banner'));
    expect(header.getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual([
      'Copy link',
      'Open small',
      'Copy conversation',
    ]);

    fireEvent.click(small);
    expect(openSmall).toHaveBeenCalledExactlyOnceWith({ actionId: 'act-1' });

    openSmall.mockRejectedValueOnce(new Error('Local runtime is unavailable.'));
    fireEvent.click(screen.getByRole('button', { name: 'Open small' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Could not open this task in a small window.'
    );
  });

  it("opens with the suggestion the Action started from, as Pantaray's message", async () => {
    await renderPane();
    const page = createActionPage('act-1', 'success');
    page.action.suggestion_id = 'sug-1';
    page.action.approved_suggestion = {
      suggestion_id: 'sug-1',
      content: 'Draft the **invoice** before month end?',
    };
    emit(update(page, 1));

    const suggestion = screen.getByRole('region', { name: 'Suggestion' });
    const conversation = document.querySelector('.action-task__conversation');
    expect(conversation?.firstElementChild).toBe(suggestion);
    expect(suggestion.querySelector('strong')?.textContent).toBe('invoice');
    expect(suggestion.textContent).toContain('before month end?');
    expect(screen.getByText('answer of run-1')).toBeInTheDocument();
  });

  it('turns the composer button into Stop, Resume and Send by the run and the draft', async () => {
    await renderPane();
    emit(update(createActionPage('act-1', 'processing', 'run-1'), 1));
    fireEvent.click(primaryButton('Stop'));
    expect(stopAction).toHaveBeenCalledWith({ actionId: 'act-1', processId: 'run-1' });
    expect(primaryButton('Stopping…')).toBeDisabled();
    expect(screen.getByText('Stopping…', { selector: '[role="status"]' })).toBeInTheDocument();

    emit(update(createActionPage('act-1', 'canceled', 'run-1'), 2));
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
    expect(primaryButton('Resume')).toBeTruthy();

    fireEvent.change(screen.getByRole('textbox', { name: 'Message' }), {
      target: { value: 'continue with the tests' },
    });
    fireEvent.click(primaryButton('Send'));
    expect(submitMessage).toHaveBeenCalledTimes(1);
    expect(submitMessage.mock.calls[0][0].target).toEqual({
      kind: 'existing',
      action_id: 'act-1',
      expected_process_id: null,
    });
  });

  it('asks for an approval and sends the decision for that pause', async () => {
    await renderPane();
    emit(update(createActionPage('act-1', 'processing'), 1));
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();

    emit(update(createActionPage('act-1', 'processing'), 1, { approvalBlockers: [blocker] }));
    expect(
      screen.getByText('Waiting for approval', { selector: 'header .action-task__state' })
    ).toBeTruthy();
    await act(async () => fireEvent.click(primaryButton('Approve')));
    expect(submitApprovalDecision).toHaveBeenCalledWith({
      actionId: 'act-1',
      processId: 'run-1',
      approvalSessionId: 'approval-1',
      toolRequestId: 'tool-request-1',
      decision: 'approved_once',
    });
  });

  // Catches: the wait not reaching the pane, the line not following the wait from debugging off to
  // allow, or a button that opens another browser, or the wrong page, than the one that asks.
  it("follows the wait in the user's browser from debugging off to allow, then takes it down", async () => {
    const openUserBrowser = vi.fn().mockResolvedValue(undefined);
    Object.assign(window.electron!.actions!, { openUserBrowser });
    await renderPane();
    const page = createActionPage('act-1', 'processing');
    emit(update(page, 1, { userBrowserWaits: [{ browser: 'edge', kind: 'debugging_off' }] }));
    expect(screen.getByText('Turn on remote debugging in Microsoft Edge')).toBeTruthy();
    await userEvent.click(primaryButton('Open settings'));
    expect(openUserBrowser).toHaveBeenCalledWith({ browser: 'edge', kind: 'debugging_off' });

    emit(update(page, 1, { userBrowserWaits: [{ browser: 'edge', kind: 'allow' }] }));
    expect(screen.getByText('Waiting for you to allow Pantaray in Microsoft Edge')).toBeTruthy();
    await userEvent.click(primaryButton('Open Microsoft Edge'));
    expect(openUserBrowser).toHaveBeenLastCalledWith({ browser: 'edge', kind: 'allow' });

    emit(update(page, 1));
    expect(screen.queryByRole('button', { name: 'Open Microsoft Edge' })).toBeNull();
  });

  it('loads the older part of a long conversation', async () => {
    const page = (runId: string, cursor: string) => ({
      ...createActionPage('act-1', 'success', runId),
      next_cursor: cursor,
    });
    // Opening reads two older pages by itself; the third waits for the user.
    readConversationPage
      .mockResolvedValueOnce(page('run-2', 'cursor-2'))
      .mockResolvedValueOnce(page('run-1', 'cursor-3'))
      .mockReturnValue(new Promise(() => {}));
    await renderPane();
    emit(update(page('run-3', 'cursor-1'), 1));

    fireEvent.click(await screen.findByRole('button', { name: 'Load older messages' }));
    expect(readConversationPage).toHaveBeenLastCalledWith(
      expect.objectContaining({ actionId: 'act-1', cursor: 'cursor-3' })
    );
    expect(primaryButton('Loading older messages').getAttribute('aria-disabled')).toBe('true');
  });

  it('offers to reopen a conversation whose open failed, and reopens it', async () => {
    openConversation.mockRejectedValueOnce(new Error('page read failed'));
    await renderPane();
    const reopen = await screen.findByRole('button', { name: 'Refresh failed. Try again.' });

    await act(async () => fireEvent.click(reopen));
    expect(openConversation).toHaveBeenCalledTimes(2);
    expect(openConversation).toHaveBeenLastCalledWith({ actionId: 'act-1' });
    expect(screen.queryByRole('button', { name: 'Refresh failed. Try again.' })).toBeNull();
  });

  it('keeps the conversation and the composer beside a preview', async () => {
    const { container } = await renderPane({
      renderPreview: () => <section aria-label="Preview" />,
    });
    expect(screen.getByText('Loading the conversation…')).toBeTruthy();
    emit(update(createActionPage('act-1', 'success'), 1));
    expect(screen.queryByText('Loading the conversation…')).toBeNull();
    expect(container.querySelector('.action-task--split')).not.toBeNull();
    expect(screen.getByRole('region', { name: 'Preview' })).toBeTruthy();
    expect(screen.getByRole('region', { name: 'Action conversation' })).toBeTruthy();
    expect(screen.getByText('answer of run-1')).toBeTruthy();
    expect(screen.getByRole('textbox', { name: 'Message' })).toBeTruthy();
  });

  it('puts the file chips under a finished answer only', async () => {
    const renderFileChips = vi.fn(() => <p>chips</p>);
    await renderPane({ renderFileChips });
    emit(update(createActionPage('act-1', 'processing'), 1));
    expect(screen.queryByText('chips')).toBeNull();

    emit(update(createActionPage('act-1', 'success'), 2));
    expect(screen.getByText('chips')).toBeTruthy();
    expect(renderFileChips).toHaveBeenLastCalledWith(
      expect.objectContaining({ action: expect.objectContaining({ action_id: 'act-1' }) })
    );
  });

  it('keeps the draft and its attachments for the next time it is shown', async () => {
    const actions = window.electron!.actions!;
    Object.assign(actions, {
      attachFile: vi.fn(async ({ name }: { name: string }) => ({
        attachmentId: '00000000-0000-4000-8000-000000000001',
        name,
        byteSize: 9,
      })),
    });
    const message = () => screen.getByRole('textbox', { name: 'Message' });
    const first = await renderPane();
    emit(update(createActionPage('act-1', 'success'), 1));
    fireEvent.change(message(), { target: { value: 'add the totals' } });
    await userEvent.upload(
      first.container.querySelector<HTMLInputElement>('input[type="file"]')!,
      new File(['%PDF-1.4\n'], 'quote.pdf', { type: 'application/pdf' })
    );
    await screen.findByText('quote.pdf');

    // Another row, the chat or Workspace takes the pane's place, and the user comes back.
    first.unmount();
    await renderPane();
    emit(update(createActionPage('act-1', 'success'), 1));
    await waitFor(() => expect(message()).toHaveValue('add the totals'));
    expect(screen.getByText('quote.pdf')).toBeInTheDocument();
    expect(actions.discardAttachment).not.toHaveBeenCalled();
  });

  it.each([
    [
      'a lost connection offers the retry again',
      () => Promise.reject(new Error('offline')),
      'Retry sending',
    ],
    [
      'an accepted send waits for the conversation',
      () =>
        Promise.resolve({
          kind: 'submitted' as const,
          response: {
            action_id: 'act-1',
            message_id: 'm',
            step_id: 'step-9',
            action_status: 'processing' as const,
            disposition: 'pending' as const,
            process_id: null,
          },
        }),
      'Refresh conversation',
    ],
    [
      'a conflict says the message was not sent',
      () => Promise.resolve({ kind: 'action_conflict' as const }),
      'This conversation cannot accept another message. Your message was not sent.',
    ],
  ])(
    'a send left out while the pane was away is retried as the same message: %s',
    async (_, answer, shown) => {
      const first = await renderPane();
      emit(update(createActionPage('act-1', 'success'), 1));
      fireEvent.change(screen.getByRole('textbox', { name: 'Message' }), {
        target: { value: 'add the totals' },
      });
      let lose!: (error: Error) => void;
      submitMessage.mockReturnValueOnce(new Promise((_, reject) => (lose = reject)));
      fireEvent.click(primaryButton('Send'));
      // Left while the send is out; its answer is then lost, so main keeps it as the retry.
      first.unmount();
      await act(async () => lose(new Error('connection lost')));
      renderHeldPane();
      submitMessage.mockImplementationOnce(answer as Actions['submitMessage']);
      fireEvent.click(await screen.findByRole('button', { name: 'Retry sending' }));
      expect(submitMessage.mock.calls[1][0]).toEqual(submitMessage.mock.calls[0][0]);
      expect(await screen.findByText(shown)).toBeInTheDocument();
      expect(screen.queryByText('Sending…')).toBeNull();
    }
  );
});
