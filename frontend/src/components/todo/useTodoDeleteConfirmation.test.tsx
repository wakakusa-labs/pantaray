import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';

import { hook } from '@/components/schedules/scheduleFixtures';
import { UiLanguageProvider } from '@/context/UiLanguageContext';

import type { HookList } from '../../../electron/src/settings/hooksFetch';
import type { TodoView } from '../../../electron/src/todos/todoContracts';
import { useTodoDeleteConfirmation } from './useTodoDeleteConfirmation';

afterEach(() => {
  cleanup();
  delete window.electron;
});

const todo = (conversation: TodoView['conversation']): TodoView => ({
  todo_id: 'todo-1',
  project_id: null,
  organization_id: null,
  text: '発注チェック',
  author: 'user',
  origin: { kind: 'written' },
  starts_on: '2026-11-27',
  due: null,
  state: { kind: 'working', note: null },
  deletion_request: null,
  auto_completion: null,
  appended: [],
  conversation,
});

const IN_ACTION = todo({ kind: 'action', action_id: 'action-1', latest_completion_event_id: null });

function Harness({
  items,
  deleteTodo,
  onDeleted,
}: {
  items: TodoView[];
  deleteTodo: (todoId: string) => Promise<boolean>;
  onDeleted: () => void;
}) {
  const { requestDelete, dialog } = useTodoDeleteConfirmation({ deleteTodo, onDeleted });
  return (
    <>
      {items.map((item) => (
        <button key={item.todo_id} type="button" onClick={() => void requestDelete(item)}>
          削除: {item.text}
        </button>
      ))}
      {dialog}
    </>
  );
}

function renderHarness(
  item: TodoView | TodoView[],
  list: HookList | Error | (() => Promise<HookList>)
) {
  const hooks = {
    list: vi.fn(async () => {
      if (typeof list === 'function') return list();
      if (list instanceof Error) throw list;
      return list;
    }),
  };
  window.electron = { hooks } as unknown as Window['electron'];
  const deleteTodo = vi.fn(async () => true);
  const onDeleted = vi.fn();
  render(
    <UiLanguageProvider initialLanguage="ja">
      <Harness
        items={Array.isArray(item) ? item : [item]}
        deleteTodo={deleteTodo}
        onDeleted={onDeleted}
      />
    </UiLanguageProvider>
  );
  return {
    hooks,
    deleteTodo,
    onDeleted,
    trigger: screen.getAllByRole('button', { name: /^削除/ })[0],
  };
}

// Asked for here and continuing it, asked for here and starting a new one each time; one
// asked elsewhere does not go with this TODO.
const LIST: HookList = {
  hooks: [
    hook({ hook_id: 'task.here' }),
    hook({ hook_id: 'task.new', target_action_id: null, title: '会議メモ' }),
    hook({
      hook_id: 'task.other',
      created_from_action_id: 'action-9',
      target_action_id: 'action-9',
    }),
  ],
  recording_ready: true,
  watched_message_services: [],
};

// Catches a delete that drops the TODO's schedules without asking, or miscounts them.
it('asks before deleting a TODO whose conversation has schedules, and counts them', async () => {
  const { deleteTodo, onDeleted, trigger } = renderHarness(IN_ACTION, LIST);
  await userEvent.click(trigger);
  const dialog = await screen.findByRole('dialog', { name: '「発注チェック」を削除しますか？' });
  expect(dialog).toHaveAccessibleDescription(
    'この TODO の予定 2 件も消えます。TODO を戻しても、予定は戻りません。'
  );
  expect(screen.getByRole('button', { name: 'キャンセル' })).toHaveFocus();

  await userEvent.keyboard('{Enter}');
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(deleteTodo).not.toHaveBeenCalled();
  await waitFor(() => expect(trigger).toHaveFocus());

  await userEvent.click(trigger);
  await userEvent.click(await screen.findByRole('button', { name: '削除' }));
  expect(deleteTodo).toHaveBeenCalledExactlyOnceWith('todo-1');
  expect(onDeleted).toHaveBeenCalledOnce();
  expect(screen.queryByRole('dialog')).toBeNull();
});

// Catches a delete that drops the schedule a Suggestion set up with its TODO without asking, while
// the TODO has no conversation for the schedules to be counted by; another TODO's does not count.
it('asks before deleting a TODO whose own schedule has not opened its conversation yet', async () => {
  const list: HookList = {
    hooks: [
      hook({
        hook_id: 'task.todo',
        created_from_action_id: null,
        target_action_id: null,
        todo_id: 'todo-1',
      }),
      hook({
        hook_id: 'task.other-todo',
        created_from_action_id: null,
        target_action_id: null,
        todo_id: 'todo-9',
      }),
    ],
    recording_ready: true,
    watched_message_services: [],
  };
  const { deleteTodo, trigger } = renderHarness(
    todo({ kind: 'suggestion', suggestion_id: 's-1' }),
    list
  );
  await userEvent.click(trigger);
  const dialog = await screen.findByRole('dialog', { name: '「発注チェック」を削除しますか？' });
  expect(dialog).toHaveAccessibleDescription(
    'この TODO の予定 1 件も消えます。TODO を戻しても、予定は戻りません。'
  );
  expect(deleteTodo).not.toHaveBeenCalled();
});

// Catches a question added to every delete, where nothing else goes with the TODO: a TODO with no
// conversation has no schedules, even while they cannot be read.
it('deletes at once when the conversation has no schedules, or there is no conversation', async () => {
  const cases: [TodoView, HookList | Error][] = [
    [IN_ACTION, { hooks: [LIST.hooks[2]], recording_ready: true, watched_message_services: [] }],
    [todo({ kind: 'suggestion', suggestion_id: 's-1' }), LIST],
    [todo({ kind: 'none' }), LIST],
    [todo({ kind: 'none' }), new Error('backend down')],
  ];
  for (const [item, list] of cases) {
    cleanup();
    const { deleteTodo, trigger } = renderHarness(item, list);
    await userEvent.click(trigger);
    await waitFor(() => expect(deleteTodo).toHaveBeenCalledExactlyOnceWith('todo-1'));
    expect(screen.queryByRole('dialog')).toBeNull();
  }
});

// Catches a failed read taken for "no schedules", which would delete them unasked.
it('asks when the schedules cannot be read', async () => {
  const { deleteTodo, trigger } = renderHarness(IN_ACTION, new Error('backend down'));
  await userEvent.click(trigger);
  expect(await screen.findByRole('dialog')).toHaveAccessibleDescription(
    'この TODO の予定があれば、それも消えます。TODO を戻しても、予定は戻りません。'
  );
  expect(deleteTodo).not.toHaveBeenCalled();
});

// Catches a count that answers late taking the question over from the TODO pressed after it,
// so that 削除 deletes a TODO the question does not name.
it('keeps the question on the TODO pressed last when the counts answer in reverse order', async () => {
  const answers: ((list: HookList) => void)[] = [];
  const first = { ...IN_ACTION, todo_id: 'todo-a', text: '発注チェック' };
  const second = {
    ...todo({ kind: 'action', action_id: 'action-9', latest_completion_event_id: null }),
    todo_id: 'todo-b',
    text: '週次の振り返り',
  };
  const { deleteTodo } = renderHarness(
    [first, second],
    () => new Promise<HookList>((resolve) => answers.push(resolve))
  );
  await userEvent.click(screen.getByRole('button', { name: '削除: 発注チェック' }));
  await userEvent.click(screen.getByRole('button', { name: '削除: 週次の振り返り' }));
  await waitFor(() => expect(answers).toHaveLength(2));

  await act(async () => answers[1](LIST));
  expect(await screen.findByRole('dialog')).toHaveAccessibleName(
    '「週次の振り返り」を削除しますか？'
  );
  await act(async () => answers[0](LIST));
  const dialog = screen.getByRole('dialog');
  expect(dialog).toHaveAccessibleName('「週次の振り返り」を削除しますか？');
  expect(dialog).toHaveAccessibleDescription(
    'この TODO の予定 1 件も消えます。TODO を戻しても、予定は戻りません。'
  );

  await userEvent.click(screen.getByRole('button', { name: '削除' }));
  expect(deleteTodo).toHaveBeenCalledExactlyOnceWith('todo-b');
});
