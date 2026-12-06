import { useState } from 'react';
import styled from 'styled-components';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import { todoRefusalMessage } from '@/todos/useTodoMutations';

import { ApprovalDecisionButton } from './ApprovalDecisionButton';

const Row = styled.div`
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-sm);
`;

// The approval panel's buttons; a delete in flight stays focusable, so it is dimmed, not disabled.
const ActionButton = styled(ApprovalDecisionButton)`
  &[aria-disabled='true'] {
    cursor: default;
    opacity: 0.62;
  }
`;

const Failure = styled.p`
  margin: var(--space-sm) 0 0;
  color: var(--danger-color);
  font-size: var(--text-meta-size);
`;

/**
 * Under the TODO of a suggestion Pantaray raised: its details open in the main window, and a
 * TODO the user does not need is deleted with no question, since the list's deleted TODOs bring
 * it back for 30 days. The panel closes once the TODO is deleted, and says so when it is not. A
 * TODO the suggestion was added to was not its own, so it offers no delete.
 */
export function SuggestionTodoActions({
  todoId,
  deletable,
  onViewDetails,
  onDeleted,
}: {
  todoId: string;
  deletable: boolean;
  onViewDetails: () => void;
  onDeleted: () => void;
}) {
  const { t } = useI18n();
  const [deleting, setDeleting] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);

  const deleteTodo = async () => {
    if (deleting) return;
    setDeleting(true);
    setFailure(null);
    try {
      const todos = window.electron?.todos;
      if (!todos) throw new Error('TODO bridge is unavailable.');
      const result = await todos.delete({ todo_id: todoId });
      if (result.kind === 'ok') onDeleted();
      else setFailure(todoRefusalMessage(result.code));
    } catch (error) {
      console.error("Failed to delete the suggestion's TODO:", error);
      setFailure('todo.error.generic');
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <Row>
        <ActionButton type="button" $variant="primary" onClick={onViewDetails}>
          {t('overlay.viewDetails')}
        </ActionButton>
        {deletable ? (
          <ActionButton
            type="button"
            $variant="secondary"
            aria-disabled={deleting}
            onClick={() => void deleteTodo()}
          >
            {t('todo.delete')}
          </ActionButton>
        ) : null}
      </Row>
      {failure ? <Failure role="alert">{t(failure)}</Failure> : null}
    </>
  );
}
