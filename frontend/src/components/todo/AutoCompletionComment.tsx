import type { ReactNode } from 'react';

import { useCompletionViewed } from '@/components/agent-overlay/useCompletionViewed';
import { useI18n } from '@/context/useI18n';

import type { TodoAutoCompletion } from '../../../electron/src/todos/todoContracts';
import './autoCompletionComment.css';

/**
 * Pantaray's comment on a TODO it marked done, at the end of the TODO's conversation as its next
 * reply: why, what it saw on request, and the button that marks the TODO not done again. The TODO
 * row shows it unread until its end has been in view, keyed by the TODO as an Action's answer is
 * keyed by the Action (`todoFetch`).
 */
export function AutoCompletionComment({
  todoId,
  completion,
  pending,
  failure,
  onUndo,
}: {
  todoId: string;
  completion: TodoAutoCompletion;
  /** A write on the TODO is waiting for its answer; the button waits with it. */
  pending: boolean;
  /** Why the last undo failed, told under the button. */
  failure: ReactNode;
  onUndo: () => void;
}) {
  const { t } = useI18n();
  const { endRef, failed } = useCompletionViewed(todoId, completion.completion_id, true);
  return (
    <section className="todo-completion" aria-label={t('todo.autoCompletion.label')}>
      <p className="todo-completion__speaker" aria-hidden="true">
        Pantaray
      </p>
      <p className="todo-completion__text">
        {t('todo.autoCompletion.done')}
        {'\n'}
        {completion.reason}
      </p>
      <details className="todo-completion__evidence">
        <summary>{t('todo.autoCompletion.evidence')}</summary>
        <ul className="todo-completion__quotes">
          {completion.quotes.map((quote) => (
            <li key={quote}>{quote}</li>
          ))}
        </ul>
      </details>
      <div className="todo-completion__actions">
        <button type="button" className="history-filter-button" disabled={pending} onClick={onUndo}>
          {t('todo.autoCompletion.undo')}
        </button>
      </div>
      {failure}
      {failed ? (
        <p className="todo-completion__alert" role="alert">
          {t('history.failedToMarkCompletionViewed')}
        </p>
      ) : null}
      <div ref={endRef} aria-hidden="true" className="todo-completion__end" />
    </section>
  );
}
