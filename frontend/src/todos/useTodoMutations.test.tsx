import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, expect, it, vi } from 'vitest';

import { UiLanguageProvider } from '@/context/UiLanguageContext';

import type {
  TodoCreateRequest,
  TodoView,
  TodoWriteResult,
} from '../../electron/src/todos/todoContracts';
import { useTodoMutations } from './useTodoMutations';

const reloadList = vi.fn<() => Promise<void>>();
const reloadDeleted = vi.fn<() => Promise<void>>();
const create = vi.fn<(request: TodoCreateRequest) => Promise<TodoWriteResult<TodoView>>>();
const remove = vi.fn();
const restore = vi.fn();
const setStart = vi.fn();
const setDue = vi.fn();

beforeEach(() => {
  create.mockReset();
  remove.mockReset();
  restore.mockReset();
  setStart.mockReset();
  setDue.mockReset();
  reloadList.mockReset().mockResolvedValue(undefined);
  reloadDeleted.mockReset().mockResolvedValue(undefined);
  window.electron = {
    todos: { create, delete: remove, restore, setStart, setDue },
  } as unknown as Window['electron'];
});

const wrapper = ({ children }: { children: ReactNode }) => (
  <UiLanguageProvider initialLanguage="ja">{children}</UiLanguageProvider>
);
const ok = { kind: 'ok', result: {} } as TodoWriteResult<TodoView>;
const P1 = { projectId: 'p1', organizationId: null };
const NOWHERE = { projectId: null, organizationId: null };

it('holds a row pending while its write is in flight, and lets it go when the write fails', async () => {
  let answer: (result: unknown) => void = () => undefined;
  remove.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });

  let deleted: Promise<boolean> = Promise.resolve(true);
  act(() => {
    deleted = result.current.deleteTodo('t1');
  });
  expect(result.current.pending.has('t1')).toBe(true);

  await act(async () => answer({ kind: 'refused', code: 'TODO_BUSY' }));
  expect(await deleted).toBe(false);
  expect(result.current.pending.size).toBe(0);
  expect(result.current.failure).toEqual({
    target: { kind: 'todo', todoId: 't1' },
    message:
      'この TODO の会話が進んでいるあいだは消せません。終わってから、または止めてから消してください。',
  });

  remove.mockRejectedValueOnce(new Error('timeout'));
  await act(() => result.current.deleteTodo('t2'));
  expect(result.current.pending.size).toBe(0);
  expect(result.current.failure?.message).toBe('うまくいきませんでした。もう一度お試しください。');
});

it('tells what the user can act on, and only a generic message for the rest', async () => {
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });
  restore.mockResolvedValueOnce({ kind: 'refused', code: 'TODO_RESTORE_EXPIRED' });
  await act(() => result.current.restore('t1'));
  expect(result.current.failure?.message).toBe('30 日を過ぎたので戻せません。');

  restore.mockResolvedValueOnce({ kind: 'refused', code: 'TODO_NOT_FOUND' });
  await act(() => result.current.restore('t1'));
  expect(result.current.failure?.message).toBe('うまくいきませんでした。もう一度お試しください。');

  // A write that goes through clears the last failure.
  restore.mockResolvedValueOnce(ok);
  await act(() => result.current.restore('t1'));
  expect(result.current.failure).toBeNull();
});

it('resends an unanswered add with the same id, so the same line is added once', async () => {
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });
  const due = { date: '2026-11-06', repeat: 'none' } as const;
  create.mockRejectedValueOnce(new Error('timeout'));
  await act(async () => {
    expect(await result.current.create(P1, '2026-11-02', '見積書を送る', due)).toBe(false);
  });
  expect(result.current.failure?.target).toEqual({ kind: 'add' });

  create.mockRejectedValueOnce(new Error('timeout'));
  await act(() => result.current.create(P1, '2026-11-02', '見積書を送る', due));
  // The same line with another due is another TODO: the backend would answer with the first.
  create.mockRejectedValueOnce(new Error('timeout'));
  await act(() => result.current.create(P1, '2026-11-02', '見積書を送る', null));
  create.mockResolvedValue(ok);
  await act(async () => {
    expect(await result.current.create(P1, '2026-11-02', '見積書を送る', null)).toBe(true);
  });
  await act(() => result.current.create(P1, '2026-11-02', '見積書を送る', null));
  const [first, second, otherDue, otherDueAgain, afterAnswer] = create.mock.calls.map(
    ([request]) => request.client_todo_id
  );
  expect(second).toBe(first);
  expect(otherDue).not.toBe(first);
  expect(otherDueAgain).toBe(otherDue);
  // Once answered, the next add is a new TODO.
  expect(afterAnswer).not.toBe(otherDue);
  expect(create.mock.calls[0][0]).toEqual({
    client_todo_id: first,
    project_id: 'p1',
    organization_id: null,
    text: '見積書を送る',
    starts_on: '2026-11-02',
    due,
  });
});

it('adds to an organization’s own no project, apart from the same line in another', async () => {
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });
  create.mockRejectedValue(new Error('timeout'));
  for (const organizationId of ['org-a', 'org-b'])
    await act(() =>
      result.current.create({ projectId: null, organizationId }, '2026-11-02', '請求書', null)
    );
  const [inA, inB] = create.mock.calls.map(([request]) => request);
  expect(inA).toMatchObject({ project_id: null, organization_id: 'org-a' });
  // An unanswered add is resent with its id only to the same place.
  expect(inB.client_todo_id).not.toBe(inA.client_todo_id);
});

it('adds nothing for an empty line', async () => {
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });
  await act(async () => {
    expect(await result.current.create(NOWHERE, '2026-11-02', '   ', null)).toBe(false);
  });
  expect(create).not.toHaveBeenCalled();
  expect(result.current.failure).toBeNull();
});

it('keeps a row pending until the lists showing its write have been read again', async () => {
  let listRead: () => void = () => undefined;
  reloadList.mockReturnValueOnce(new Promise((resolve) => (listRead = resolve)));
  remove.mockResolvedValueOnce(ok);
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), {
    wrapper,
  });

  let deleted: Promise<boolean> = Promise.resolve(false);
  await act(async () => {
    deleted = result.current.deleteTodo('t1');
  });
  expect(reloadList).toHaveBeenCalledOnce();
  expect(reloadDeleted).toHaveBeenCalledOnce();
  expect(result.current.pending.has('t1')).toBe(true);

  await act(async () => listRead());
  expect(await deleted).toBe(true);
  expect(result.current.pending.size).toBe(0);
});

it('writes a row’s start, then its due day, in one pending span, and stops at a refused start', async () => {
  let started: (result: unknown) => void = () => undefined;
  setStart.mockReturnValueOnce(new Promise((resolve) => (started = resolve)));
  setDue.mockResolvedValueOnce(ok);
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });
  const due = { date: '2026-11-20', repeat: 'none' } as const;

  let written: Promise<boolean> = Promise.resolve(false);
  act(() => {
    written = result.current.setDates('t1', { startsOn: '2026-11-10', due });
  });
  expect(result.current.pending.has('t1')).toBe(true);
  // The due day waits for the start's answer, and the row stays pending between the two.
  expect(setDue).not.toHaveBeenCalled();
  await act(async () => started(ok));
  expect(setDue).toHaveBeenCalledWith({ todo_id: 't1', due });
  expect(await written).toBe(true);
  expect(result.current.pending.size).toBe(0);
  expect(reloadList).toHaveBeenCalledOnce();

  setStart.mockResolvedValueOnce({ kind: 'refused', code: 'TODO_NOT_FOUND' });
  await act(async () => {
    expect(await result.current.setDates('t1', { startsOn: null, due: null })).toBe(false);
  });
  expect(setDue).toHaveBeenCalledOnce();
  expect(result.current.pending.size).toBe(0);
});

// Catches the comment's button checking instead of unchecking, or telling its failure on a row a
// narrow window hides rather than in the conversation where it was pressed.
it('undoes Pantaray’s completion as an uncheck, and tells a failure in the conversation', async () => {
  const setCheck = vi.fn().mockResolvedValue({ kind: 'refused', code: 'TODO_DELETED' });
  window.electron = { todos: { setCheck } } as unknown as Window['electron'];
  const { result } = renderHook(() => useTodoMutations({ reloadList, reloadDeleted }), { wrapper });

  await act(async () => {
    await result.current.undoCompletion('t1');
  });

  expect(setCheck).toHaveBeenCalledExactlyOnceWith({ todo_id: 't1', checked: false });
  expect(result.current.failure?.target).toEqual({ kind: 'conversation', todoId: 't1' });
});
