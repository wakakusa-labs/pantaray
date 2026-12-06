import { act, cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { afterEach, expect, it, vi } from 'vitest';

import { OpenWorkContext } from '@/components/action-conversation/sentMessageRefs';
import { hook } from '@/components/schedules/scheduleFixtures';
import { UiLanguageProvider } from '@/context/UiLanguageContext';

import type { HookList } from '../../../electron/src/settings/hooksFetch';
import type { TodoView } from '../../../electron/src/todos/todoContracts';
import { TodoConversationPane } from './TodoConversationPane';

// The conversation itself is the task panes'; only what it opens and ends with is drawn here.
vi.mock('@/components/task/TaskWorkspace', () => ({
  TaskWorkspace: ({
    conversationStart,
    conversationEnd,
  }: {
    conversationStart?: ReactNode;
    conversationEnd?: ReactNode;
  }) => (
    <section aria-label="conversation">
      {conversationStart}
      {conversationEnd}
    </section>
  ),
}));
vi.mock('@/components/task/SuggestionTaskPane', () => ({
  SuggestionTaskPane: ({
    conversationEnd,
    schedules,
  }: {
    conversationEnd?: ReactNode;
    schedules?: ReactNode;
  }) => (
    <section aria-label="suggestion">
      {conversationEnd}
      {schedules}
    </section>
  ),
}));

afterEach(() => {
  cleanup();
  delete window.electron;
});

const scheduled = (overrides: Partial<TodoView> = {}): TodoView => ({
  todo_id: 'todo-fired',
  project_id: null,
  organization_id: null,
  text: '会議メモ',
  author: 'ai',
  origin: { kind: 'hook', origin_action_id: 'action-asked' },
  starts_on: '2026-11-27',
  due: null,
  state: { kind: 'working', note: null },
  deletion_request: null,
  auto_completion: null,
  appended: [],
  conversation: { kind: 'action', action_id: 'action-fired', latest_completion_event_id: null },
  ...overrides,
});

function renderPane(
  todo: TodoView,
  list: HookList | Error,
  onUndoCompletion: () => void = vi.fn(),
  onReply: (content: string) => Promise<boolean> = vi.fn(async () => true),
  bridges: object = {}
) {
  const hooks = {
    list: vi.fn(async () => {
      if (list instanceof Error) throw list;
      return list;
    }),
  };
  window.electron = { hooks, ...bridges } as unknown as Window['electron'];
  const openWork = vi.fn();
  render(
    <UiLanguageProvider initialLanguage="ja">
      <OpenWorkContext.Provider value={openWork}>
        <TodoConversationPane
          todo={todo}
          settings={null}
          pending={false}
          conversationFailure={null}
          onUndoCompletion={onUndoCompletion}
          onReply={onReply}
          onAnswerDeletion={vi.fn()}
          onAddProject={vi.fn()}
          onPreviewOpenChange={vi.fn()}
          requestedFile={null}
          handedPreview={null}
          pageControls={null}
        />
      </OpenWorkContext.Provider>
    </UiLanguageProvider>
  );
  return { hooks, openWork };
}

// The asking conversation's schedule starts a new conversation each time; another
// conversation's schedule is listed too, under its own title.
const LIST: HookList = {
  hooks: [
    hook({
      hook_id: 'task.other',
      created_from_action_id: 'action-other',
      created_from_title: '別件',
    }),
    hook({
      hook_id: 'task.meeting',
      created_from_action_id: 'action-asked',
      created_from_title: '会議の段取り',
      target_action_id: null,
      title: '会議メモ',
    }),
  ],
  recording_ready: true,
  watched_message_services: [],
};

// Catches a line that names another conversation, or opens the wrong one.
it('names the conversation a schedule was asked for in, and opens that conversation', async () => {
  const { openWork } = renderPane(scheduled(), LIST);
  const open = await screen.findByRole('button', { name: '「会議の段取り」を開く' });
  expect(open.closest('p')).toHaveTextContent('「会議の段取り」で頼んだ予定で始まりました');
  await userEvent.click(open);
  expect(openWork).toHaveBeenCalledExactlyOnceWith('action:action-asked');
});

// Catches a name or a dead link once the asking conversation, and its schedules, are gone.
it('says only that a schedule started it once the asking conversation is gone', async () => {
  renderPane(scheduled(), {
    hooks: [LIST.hooks[0]],
    recording_ready: true,
    watched_message_services: [],
  });
  expect(await screen.findByText('会話で頼んだ予定で始まりました')).toBeInTheDocument();
  expect(screen.queryByRole('button')).toBeNull();
});

// Catches the line on a conversation no schedule started, and a read made for it.
it('shows no line on a conversation the user or a suggestion started', async () => {
  for (const origin of [{ kind: 'written' }, { kind: 'suggestion' }] as const) {
    cleanup();
    const { hooks } = renderPane(scheduled({ origin }), LIST);
    expect(await screen.findByRole('region', { name: 'conversation' })).toBeEmptyDOMElement();
    expect(hooks.list).not.toHaveBeenCalled();
  }
});

// Catches a TODO whose conversation is still its suggestion hiding the schedule set up with it,
// so it cannot be switched off there, showing another TODO's, or saying it starts a new
// conversation each time.
it('shows the schedules of a TODO whose conversation is still its suggestion', async () => {
  const own = hook({
    hook_id: 'task.own',
    created_from_action_id: null,
    created_from_title: '会議メモ',
    target_action_id: null,
    todo_id: 'todo-fired',
  });
  const other = { ...own, hook_id: 'task.other-todo', todo_id: 'todo-other' };
  renderPane(
    scheduled({
      origin: { kind: 'suggestion' },
      conversation: { kind: 'suggestion', suggestion_id: 'suggestion-1' },
    }),
    { hooks: [own, other], recording_ready: true, watched_message_services: [] }
  );
  const strip = await screen.findByRole('list', { name: 'この会話の予定' });
  expect(within(strip).getAllByRole('listitem')).toHaveLength(1);
  expect(strip).toHaveTextContent('毎日 0:00、この会話を続けます。');
  expect(within(strip).getByRole('switch')).toBeChecked();
});

const COMPLETED: Partial<TodoView> = {
  state: { kind: 'done', by: 'ai', at: '2026-12-04T01:00:00.000Z' },
  origin: { kind: 'written' },
  auto_completion: {
    completion_id: 'completion-1',
    reason: '先方に見積書を送っています。',
    quotes: ['見積書を送付しました。'],
    completed_at: '2026-12-04T01:00:00.000Z',
  },
};

// Catches the comment missing from one kind of conversation, a button that does not undo, and
// the note that the TODO has no conversation shown over Pantaray's reply.
it('ends every kind of conversation with Pantaray’s comment, whose button marks it not done', async () => {
  const conversations = [
    { kind: 'action', action_id: 'action-1', latest_completion_event_id: null },
    { kind: 'suggestion', suggestion_id: 'suggestion-1' },
    { kind: 'none' },
  ] as const;
  for (const conversation of conversations) {
    cleanup();
    const onUndo = vi.fn();
    renderPane(scheduled({ ...COMPLETED, conversation }), LIST, onUndo);
    const comment = screen.getByRole('region', { name: 'Pantaray のコメント' });
    expect(comment).toHaveTextContent('完了にしました。');
    expect(comment).toHaveTextContent('先方に見積書を送っています。');
    // The excerpts wait behind 根拠 until asked for.
    const quote = within(comment).getByText('見積書を送付しました。');
    expect(quote).not.toBeVisible();
    await userEvent.click(within(comment).getByText('根拠'));
    expect(quote).toBeVisible();
    await userEvent.click(within(comment).getByRole('button', { name: '未完了に戻す' }));
    expect(onUndo).toHaveBeenCalledOnce();
    expect(screen.queryByText(/まだ会話はありません/)).toBeNull();
  }
});

// Catches the question shown outside one kind of conversation, as the old box under the composer
// was, out of order with the comment, or a failed answer told away from it.
it('ends every kind of conversation with Pantaray’s question whether to delete the TODO', () => {
  // Each kind of conversation, and the region the pane draws it in.
  const conversations = [
    [{ kind: 'action', action_id: 'action-1', latest_completion_event_id: null }, 'conversation'],
    [{ kind: 'suggestion', suggestion_id: 'suggestion-1' }, 'suggestion'],
    [{ kind: 'none' }, '会議メモ'],
  ] as const;
  for (const [conversation, paneName] of conversations) {
    cleanup();
    window.electron = { hooks: { list: vi.fn(async () => LIST) } } as unknown as Window['electron'];
    render(
      <UiLanguageProvider initialLanguage="ja">
        <TodoConversationPane
          todo={scheduled({
            ...COMPLETED,
            conversation,
            deletion_request: { request_id: 'r1', reason: '高橋さんの担当とのことです。' },
          })}
          settings={null}
          pending={false}
          conversationFailure={<p role="alert">うまくいきませんでした。</p>}
          onAnswerDeletion={vi.fn()}
          onUndoCompletion={vi.fn()}
          onReply={vi.fn(async () => true)}
          onAddProject={vi.fn()}
          onPreviewOpenChange={vi.fn()}
          requestedFile={null}
          handedPreview={null}
          pageControls={null}
        />
      </UiLanguageProvider>
    );
    const question = screen.getByRole('region', { name: 'Pantaray からの確認' });
    expect(question).toHaveTextContent('高橋さんの担当とのことです。 この TODO は削除しますか？');
    const comment = screen.getByRole('region', { name: 'Pantaray のコメント' });
    expect(comment.compareDocumentPosition(question)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.getByRole('region', { name: paneName })).toContainElement(question);
    expect(within(question).getByRole('alert')).toHaveTextContent('うまくいきませんでした。');
    expect(screen.getAllByRole('alert')).toHaveLength(1);
  }
});

// Catches the comment read under another key than the one the row's unread mark is read by.
it('marks the comment seen by its TODO and completion once its end is in view', async () => {
  let intersect: IntersectionObserverCallback = () => undefined;
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: IntersectionObserverCallback) {
        intersect = callback;
      }
      observe() {}
      disconnect() {}
    }
  );
  vi.spyOn(document, 'hasFocus').mockReturnValue(true);
  const markCompletionViewed = vi.fn(async () => undefined);
  const owner = { kind: 'account', id: 'user-a' };
  window.electron = {
    hooks: { list: vi.fn(async () => LIST) },
    auth: {
      getState: vi.fn(async () => ({ runtimeState: { status: 'ready', owner } })),
    },
    history: { markCompletionViewed },
  } as unknown as Window['electron'];
  render(
    <UiLanguageProvider initialLanguage="ja">
      <TodoConversationPane
        todo={scheduled({ ...COMPLETED, conversation: { kind: 'none' } })}
        settings={null}
        pending={false}
        conversationFailure={null}
        onAnswerDeletion={vi.fn()}
        onUndoCompletion={vi.fn()}
        onReply={vi.fn(async () => true)}
        onAddProject={vi.fn()}
        onPreviewOpenChange={vi.fn()}
        requestedFile={null}
        handedPreview={null}
        pageControls={null}
      />
    </UiLanguageProvider>
  );
  await act(async () => undefined);
  act(() =>
    intersect(
      [{ isIntersecting: true, intersectionRatio: 1 } as IntersectionObserverEntry],
      {} as IntersectionObserver
    )
  );
  expect(markCompletionViewed).toHaveBeenCalledExactlyOnceWith({
    subjectId: 'user-a',
    actionId: 'todo-fired',
    completionEventId: 'completion-1',
  });
  vi.unstubAllGlobals();
});

// Catches what Pantaray added to a TODO nothing has started staying out of sight, or a reply to it
// going nowhere.
it('a TODO nothing has started shows what Pantaray added and takes the reply', async () => {
  const onReply = vi.fn(async () => true);
  const unrated = { rating: null, deletableTodoId: null };
  const rate = vi.fn(async () => ({
    rating: { kind: 'bad', reason: null },
    deletableTodoId: null,
  }));
  renderPane(
    scheduled({
      conversation: { kind: 'none' },
      appended: [
        {
          suggestion_id: 's-added',
          text: '先方がレビューを金曜に移しました。',
          artifacts: [],
          appended_at: '2026-11-28T01:00:00.000Z',
          handed_message_id: null,
        },
      ],
    }),
    LIST,
    vi.fn(),
    onReply,
    { suggestions: { readRating: vi.fn(async () => unrated), rate } }
  );

  const message = screen.getByRole('region', { name: 'Pantaray からのメッセージ' });
  expect(message).toHaveTextContent('先方がレビューを金曜に移しました。');
  // Rated like any suggestion, with no TODO of its own to delete.
  expect(await within(message).findByRole('button', { name: '良い' })).toBeInTheDocument();
  // The reply field keeps its draft while a reason box is open, hidden under it.
  await userEvent.type(screen.getByPlaceholderText('返信を入力'), '金曜で進めて');
  await userEvent.click(within(message).getByRole('button', { name: '良くない' }));
  expect(rate).toHaveBeenCalledWith({
    suggestionId: 's-added',
    rating: { kind: 'bad', reason: null },
  });
  expect(within(message).queryByText('TODO を削除する')).toBeNull();
  expect(screen.queryByPlaceholderText('返信を入力')).not.toBeVisible();
  await userEvent.click(within(message).getByRole('button', { name: '閉じる' }));
  expect(screen.getByPlaceholderText('返信を入力')).toBeVisible();
  await userEvent.click(screen.getByPlaceholderText('返信を入力'));
  await userEvent.keyboard('{Enter}');
  expect(onReply).toHaveBeenCalledExactlyOnceWith('金曜で進めて');
});
