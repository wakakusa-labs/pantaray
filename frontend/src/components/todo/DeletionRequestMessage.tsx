import { useCallback, useState, type ReactNode } from 'react';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import { todoRefusalMessage } from '@/todos/useTodoMutations';
import { useTodoRead, type TodosBridge } from '@/todos/useTodoRead';

import './autoCompletionComment.css';

type Answer = 'approve' | 'keep';

/**
 * Pantaray's pending request to delete a TODO, at the end of the TODO's conversation as its own
 * question to the user: why, then whether to delete it. Nothing is deleted unless the user presses
 * Delete; Keep keeps the TODO, and Pantaray cannot ask again.
 */
export function DeletionRequestMessage({
  reason,
  pending,
  failure,
  onAnswer,
}: {
  reason: string;
  /** A write on the TODO is waiting for its answer; the buttons wait with it. */
  pending: boolean;
  /** Why the last answer failed, told under the buttons. */
  failure: ReactNode;
  onAnswer: (answer: Answer) => void;
}) {
  const { t } = useI18n();
  return (
    <section className="todo-completion" aria-label={t('todo.deletionRequest.label')}>
      <p className="todo-completion__speaker" aria-hidden="true">
        Pantaray
      </p>
      <p className="todo-completion__text">
        {reason}
        {'\n'}
        {t('todo.deletionRequest.ask')}
      </p>
      <div className="todo-completion__actions">
        <button
          type="button"
          className="history-filter-button todo-completion__delete"
          disabled={pending}
          onClick={() => onAnswer('approve')}
        >
          {t('todo.deletionRequest.approve')}
        </button>
        <button
          type="button"
          className="history-filter-button"
          disabled={pending}
          onClick={() => onAnswer('keep')}
        >
          {t('todo.deletionRequest.keep')}
        </button>
      </div>
      {failure}
    </section>
  );
}

/**
 * The same question at the end of an Action's conversation in an Overlay, which holds no TODO
 * list: the TODO whose conversation the Action is says whether it has one, read again whenever the
 * TODOs change, and the answer goes as the TODO screen sends it.
 */
export function ActionDeletionRequest({ actionId }: { actionId: string }) {
  const { t } = useI18n();
  const read = useCallback(
    (todos: TodosBridge) => todos.readDeletionRequest({ action_id: actionId }),
    [actionId]
  );
  const { data: request, reload } = useTodoRead(read, false);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);
  if (!request) return null;

  const answer = async (choice: Answer) => {
    setPending(true);
    setFailure(null);
    try {
      const todos = window.electron?.todos;
      if (!todos) throw new Error('TODO bridge is unavailable.');
      const result = await todos.answerDeletion({
        todo_id: request.todo_id,
        request_id: request.request_id,
        answer: choice,
      });
      if (result.kind === 'ok') await reload();
      else setFailure(todoRefusalMessage(result.code));
    } catch (error) {
      console.error("Failed to answer the TODO's deletion request:", error);
      setFailure('todo.error.generic');
    } finally {
      setPending(false);
    }
  };

  return (
    <DeletionRequestMessage
      reason={request.reason}
      pending={pending}
      failure={
        failure ? (
          <p className="todo-completion__alert" role="alert">
            {t(failure)}
          </p>
        ) : null
      }
      onAnswer={(choice) => void answer(choice)}
    />
  );
}
