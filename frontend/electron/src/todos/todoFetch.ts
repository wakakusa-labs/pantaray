import {
  LocalBackendRequestError,
  type LocalBackendRequest,
  type createLocalBackendClient,
} from '../localBackend/client';
import type { ActionCompletion, ActionReadState } from '../history/actionReadState';

import {
  TODO_REFUSAL_CODES,
  type DeletedTodoView,
  type GoalView,
  type ProgressRecordCreateRequest,
  type ProgressRecordRefRequest,
  type ProgressRecordView,
  type TodoCheckRequest,
  type TodoCheckResult,
  type TodoActionRefRequest,
  type TodoCreateRequest,
  type TodoDeletionAnswerRequest,
  type TodoDeletionRequest,
  type TodoReplyRequest,
  type TodoDueRequest,
  type TodoGoalRequest,
  type TodoListQuery,
  type TodoListResult,
  type TodoPlaceRequest,
  type TodoProgressPage,
  type TodoProgressQuery,
  type TodoProjectRefRequest,
  type TodoRefRequest,
  type TodoRefusalCode,
  type TodoScopeQuery,
  type TodoStartRequest,
  type TodoView,
  type TodoWriteResult,
  parseActionTodoDeletionRequest,
  parseDeletedTodos,
  parseGoalView,
  parseProgressRecordView,
  parseTodoCheckResult,
  parseTodoListPage,
  parseTodoProgressPage,
  parseTodoView,
} from './todoContracts';

/** The chat's wait (`CHAT_REQUEST_TIMEOUT_MS`): each route is one store transaction. */
const TODO_REQUEST_TIMEOUT_MS = 30_000;
/** Every TODO not deleted, whatever the screen shows: what the read-state baseline covers. */
const EVERY_TODO: TodoListQuery = { scope: 'all', project: 'any' };

type RequestJson = ReturnType<typeof createLocalBackendClient>['requestJson'];

function refusalCode(error: unknown): TodoRefusalCode | null {
  if (!(error instanceof LocalBackendRequestError)) return null;
  return TODO_REFUSAL_CODES.find((code) => code === error.errorCode) ?? null;
}

/**
 * What a TODO row shows unread until the user has seen it: its Action's latest answer, keyed by the
 * Action, Pantaray's comment on the TODO, keyed by the TODO's own id in the same read state (the
 * ids are distinct UUIDs) and by the completion, so a newer one is unread again, and the latest
 * suggestion added to it, keyed by that suggestion.
 */
function completions(todo: TodoView): ActionCompletion[] {
  const { conversation, auto_completion: comment, appended } = todo;
  const added = appended[appended.length - 1];
  return [
    ...(added ? [{ actionId: added.suggestion_id, completionEventId: added.suggestion_id }] : []),
    ...(conversation.kind === 'action' && conversation.latest_completion_event_id !== null
      ? [
          {
            actionId: conversation.action_id,
            completionEventId: conversation.latest_completion_event_id,
          },
        ]
      : []),
    ...(comment ? [{ actionId: todo.todo_id, completionEventId: comment.completion_id }] : []),
  ];
}

export function createTodoFetcher(params: {
  requestJson: RequestJson;
  getUserId: () => string | null;
  readState: Pick<
    ActionReadState,
    'snapshotCompletionUnread' | 'todoBaselinePending' | 'recordTodoBaseline'
  >;
}): {
  list: (query: TodoListQuery) => Promise<TodoListResult>;
  create: (request: TodoCreateRequest) => Promise<TodoWriteResult<TodoView>>;
  setCheck: (request: TodoCheckRequest) => Promise<TodoWriteResult<TodoCheckResult>>;
  setDue: (request: TodoDueRequest) => Promise<TodoWriteResult<TodoView>>;
  setStart: (request: TodoStartRequest) => Promise<TodoWriteResult<TodoView>>;
  setPlace: (request: TodoPlaceRequest) => Promise<TodoWriteResult<TodoView>>;
  delete: (request: TodoRefRequest) => Promise<TodoWriteResult<TodoView>>;
  answerDeletion: (request: TodoDeletionAnswerRequest) => Promise<TodoWriteResult<TodoView>>;
  deletionRequestOf: (request: TodoActionRefRequest) => Promise<TodoDeletionRequest | null>;
  reply: (request: TodoReplyRequest) => Promise<TodoWriteResult<TodoView>>;
  restore: (request: TodoRefRequest) => Promise<TodoWriteResult<TodoView>>;
  listDeleted: (query: TodoScopeQuery) => Promise<DeletedTodoView[]>;
  progress: (query: TodoProgressQuery) => Promise<TodoProgressPage>;
  setGoal: (request: TodoGoalRequest) => Promise<TodoWriteResult<GoalView>>;
  clearGoal: (request: TodoProjectRefRequest) => Promise<TodoWriteResult<null>>;
  addProgressRecord: (
    request: ProgressRecordCreateRequest
  ) => Promise<TodoWriteResult<ProgressRecordView>>;
  deleteProgressRecord: (request: ProgressRecordRefRequest) => Promise<void>;
  openSuggestion: (suggestionId: string) => Promise<void>;
} {
  const userId = (): string => {
    const id = params.getUserId();
    if (!id) throw new Error('Missing authenticated user id.');
    return id;
  };
  const todosPathOf = (id: string): string => `/v1/agents/users/${encodeURIComponent(id)}/todos`;
  const todosPath = (): string => todosPathOf(userId());
  const todoPath = (todoId: string): string => `${todosPath()}/${encodeURIComponent(todoId)}`;
  const goalPath = (projectId: string): string =>
    `${todosPath()}/projects/${encodeURIComponent(projectId)}/goal`;

  const read = (request: Omit<LocalBackendRequest, 'timeoutMs'>): Promise<unknown> =>
    params.requestJson<unknown>({ ...request, timeoutMs: TODO_REQUEST_TIMEOUT_MS });

  const write = async <T>(
    request: Omit<LocalBackendRequest, 'timeoutMs'>,
    parse: (payload: unknown) => T
  ): Promise<TodoWriteResult<T>> => {
    let payload: unknown;
    try {
      payload = await read(request);
    } catch (error) {
      const code = refusalCode(error);
      if (code) return { kind: 'refused', code };
      throw error;
    }
    return { kind: 'ok', result: parse(payload) };
  };

  return {
    list: async (query) => {
      const subjectId = userId();
      const path = todosPathOf(subjectId);
      const { readState } = params;
      if (readState.todoBaselinePending(subjectId)) {
        const every = parseTodoListPage(await read({ path, method: 'GET', query: EVERY_TODO }));
        readState.recordTodoBaseline(subjectId, every.items.flatMap(completions));
      }
      const isCompletionUnread = readState.snapshotCompletionUnread();
      const page = parseTodoListPage(await read({ path, method: 'GET', query }));
      return {
        page,
        unreadTodoIds: page.items.flatMap((todo) =>
          completions(todo).some(({ actionId, completionEventId }) =>
            isCompletionUnread(actionId, completionEventId)
          )
            ? [todo.todo_id]
            : []
        ),
      };
    },
    create: (request) => write({ path: todosPath(), method: 'POST', body: request }, parseTodoView),
    setCheck: ({ todo_id, checked }) =>
      write(
        { path: `${todoPath(todo_id)}/check`, method: 'PUT', body: { checked } },
        parseTodoCheckResult
      ),
    setDue: ({ todo_id, due }) =>
      write({ path: `${todoPath(todo_id)}/due`, method: 'PUT', body: { due } }, parseTodoView),
    setStart: ({ todo_id, starts_on }) =>
      write(
        { path: `${todoPath(todo_id)}/start`, method: 'PUT', body: { starts_on } },
        parseTodoView
      ),
    setPlace: ({ todo_id, ...place }) =>
      write({ path: `${todoPath(todo_id)}/place`, method: 'PUT', body: place }, parseTodoView),
    delete: ({ todo_id }) => write({ path: todoPath(todo_id), method: 'DELETE' }, parseTodoView),
    reply: ({ todo_id, content }) =>
      write(
        { path: `${todoPath(todo_id)}/reply`, method: 'POST', body: { content } },
        parseTodoView
      ),
    answerDeletion: ({ todo_id, request_id, answer }) =>
      write(
        {
          path: `${todoPath(todo_id)}/deletion-requests/${encodeURIComponent(request_id)}/answer`,
          method: 'POST',
          body: { answer },
        },
        parseTodoView
      ),
    // Found by the backend from the Action, as the Action's own request names its TODO, so a TODO
    // the list no longer shows (checked over 7 days ago) is found too.
    deletionRequestOf: async ({ action_id }) =>
      parseActionTodoDeletionRequest(
        await read({
          path: `${todosPath()}/actions/${encodeURIComponent(action_id)}/deletion-request`,
          method: 'GET',
        })
      ),
    restore: ({ todo_id }) =>
      write({ path: `${todoPath(todo_id)}/restore`, method: 'POST' }, parseTodoView),
    listDeleted: async (query) =>
      parseDeletedTodos(await read({ path: `${todosPath()}/deleted`, method: 'GET', query })),
    progress: async (query) =>
      parseTodoProgressPage(await read({ path: `${todosPath()}/progress`, method: 'GET', query })),
    setGoal: ({ project_id, ...goal }) =>
      write({ path: goalPath(project_id), method: 'PUT', body: goal }, parseGoalView),
    // 204 also when the project has no goal.
    clearGoal: ({ project_id }) =>
      write({ path: goalPath(project_id), method: 'DELETE' }, () => null),
    addProgressRecord: ({ todo_id, ...record }) =>
      write(
        { path: `${todoPath(todo_id)}/progress-records`, method: 'POST', body: record },
        parseProgressRecordView
      ),
    // The backend never refuses it: 204 also when the record is gone.
    deleteProgressRecord: async ({ record_id }) => {
      await read({
        path: `${todosPath()}/progress-records/${encodeURIComponent(record_id)}`,
        method: 'DELETE',
      });
    },
    // 204 whether or not the suggestion has a TODO that opening checks off.
    openSuggestion: async (suggestionId) => {
      await read({
        path: `${todosPath()}/suggestions/${encodeURIComponent(suggestionId)}/opened`,
        method: 'POST',
      });
    },
  };
}
