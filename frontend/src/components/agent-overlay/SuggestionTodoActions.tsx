import { useState } from 'react';
import styled from 'styled-components';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import { todoRefusalMessage } from '@/todos/useTodoMutations';

const Row = styled.div`
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-sm);
`;

// Neutral faces on the overlay's glass: the details read as the way on, the delete stays quiet.
const ActionButton = styled.button<{ $quiet?: boolean }>`
  min-height: 32px;
  padding: 0 14px;
  border: 1px solid ${({ $quiet }) => ($quiet ? 'transparent' : 'var(--control-border)')};
  border-radius: var(--radius-control);
  background: ${({ $quiet }) => ($quiet ? 'transparent' : 'var(--button-fill)')};
  box-shadow: ${({ $quiet }) => ($quiet ? 'none' : 'var(--button-face-highlight)')};
  color: ${({ $quiet }) => ($quiet ? 'var(--text-secondary)' : 'var(--text-primary)')};
  font-family: var(--font-sans);
  font-size: var(--text-ui-size-sm);
  font-weight: var(--weight-medium);
  cursor: pointer;

  &:hover:not([aria-disabled='true']) {
    background: var(--button-fill-hover);
    color: var(--text-primary);
  }

  &:focus-visible {
    outline: 2px solid rgba(255, 255, 255, 0.7);
    outline-offset: 2px;
  }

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
 * it back for 30 days. The panel closes once the TODO is deleted, and says so when it is not.
 */
export function SuggestionTodoActions({
  suggestionId,
  onViewDetails,
  onDeleted,
}: {
  suggestionId: string;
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
      const result = await todos.deleteForSuggestion({ suggestion_id: suggestionId });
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
        <ActionButton type="button" onClick={onViewDetails}>
          {t('overlay.viewDetails')}
        </ActionButton>
        <ActionButton
          type="button"
          $quiet
          aria-disabled={deleting}
          onClick={() => void deleteTodo()}
        >
          {t('todo.delete')}
        </ActionButton>
      </Row>
      {failure ? <Failure role="alert">{t(failure)}</Failure> : null}
    </>
  );
}
