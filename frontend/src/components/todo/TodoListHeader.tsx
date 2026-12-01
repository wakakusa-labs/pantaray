import { useI18n } from '@/context/useI18n';
import type { TodoListSort } from '@/todos/todoSelection';

const SORTS: readonly TodoListSort[] = ['added', 'due'];

/**
 * The TODO list's header: how much of what is in view is done, nothing while nothing is, then the
 * order the list is in. Drawn by the TODO screen's styles.
 */
export function TodoListHeader({
  doneCount,
  totalCount,
  sort,
  newestFirst,
  onSort,
}: {
  doneCount: number;
  totalCount: number;
  sort: TodoListSort;
  /** The list by date added shows the newest first, and its order is named so. */
  newestFirst: boolean;
  onSort: (sort: TodoListSort) => void;
}) {
  const { t } = useI18n();
  return (
    <header className="history-pane-header todo-screen__header">
      {totalCount > 0 ? (
        <span className="todo-screen__summary">
          {t('todo.list.doneCount', { done: doneCount, total: totalCount })}
          <span className="todo-screen__track" aria-hidden="true">
            <span style={{ width: `${(doneCount / totalCount) * 100}%` }} />
          </span>
        </span>
      ) : null}
      <select
        className="todo-screen__sort"
        aria-label={t('todo.list.sort')}
        value={sort}
        onChange={(event) => {
          const next = SORTS.find((candidate) => candidate === event.target.value);
          if (next) onSort(next);
        }}
      >
        <option value="added">
          {t(newestFirst ? 'todo.list.sortNewest' : 'todo.list.sortAdded')}
        </option>
        <option value="due">{t('todo.list.sortDue')}</option>
      </select>
    </header>
  );
}
