import { useCallback, useMemo } from 'react';

import type { TodoListPage, TodoScopeQuery } from '../../electron/src/todos/todoContracts';
import type { TodoListSort, TodoProjectFilter } from './todoSelection';
import { useTodoRead, type TodosBridge } from './useTodoRead';

export type TodoListRead = {
  page: TodoListPage | null;
  /** The page's TODOs whose conversation has a final output the user has not seen. */
  unreadTodoIds: ReadonlySet<string>;
  error: boolean;
  reload: () => Promise<void>;
};

/**
 * Every TODO of the scope and project, open ones first in `sort` order, read again when the TODOs
 * change and when an Action starts, waits or ends, since a row's state follows its conversation,
 * and when a final output is seen, which main tells as a history change, so its mark goes.
 * Writes are not anticipated here: a row waits for its write (`useTodoMutations`) and then for
 * this read.
 */
export function useTodoList(
  scope: TodoScopeQuery,
  projectFilter: TodoProjectFilter,
  sort: TodoListSort
): TodoListRead {
  const { scope: scopeKind, organization_id: organizationId } = scope;
  const { project, project_id: projectId } = projectFilter;
  const read = useCallback(
    (todos: TodosBridge) =>
      todos.list({
        scope: scopeKind,
        ...(organizationId === undefined ? {} : { organization_id: organizationId }),
        project,
        ...(projectId === undefined ? {} : { project_id: projectId }),
        sort,
      }),
    [scopeKind, organizationId, project, projectId, sort]
  );
  const { data, error, reload } = useTodoRead(read, true);
  const unreadTodoIds = useMemo(() => new Set(data?.unreadTodoIds), [data]);
  return { page: data?.page ?? null, unreadTodoIds, error, reload };
}
