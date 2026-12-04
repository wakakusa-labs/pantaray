import { SuggestionArtifactChips } from '@/components/agent-overlay/SuggestionArtifactChips';
import { MarkdownBlock } from '@/components/agent-overlay/MarkdownRenderer';
import { SuggestionRating } from '@/components/agent-overlay/SuggestionRating';
import { useCompletionViewed } from '@/components/agent-overlay/useCompletionViewed';
import { useI18n } from '@/context/useI18n';

import type { TodoAppendedSuggestion } from '../../../electron/src/todos/todoContracts';
import './autoCompletionComment.css';

/**
 * A suggestion that continues the TODO's work, in the TODO's conversation as Pantaray's own
 * message, rated like any suggestion, with the files it made. The rating offers no delete: the
 * TODO is not this suggestion's own. The latest one keeps the TODO row unread until its end has
 * been in view, keyed by the suggestion (`todoFetch`).
 */
export function AddedSuggestion({
  added,
  latest,
  onRatingBoxOpenChange,
}: {
  added: TodoAppendedSuggestion;
  latest: boolean;
  /** Hears whether its rating's reason box is open, for a reply field that hides meanwhile. */
  onRatingBoxOpenChange?: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { endRef, failed } = useCompletionViewed(added.suggestion_id, added.suggestion_id, latest);
  return (
    <section className="todo-completion" aria-label={t('todo.added.label')}>
      <p className="todo-completion__speaker" aria-hidden="true">
        Pantaray
      </p>
      <MarkdownBlock text={added.text} isStreamFinished />
      <SuggestionRating
        suggestionId={added.suggestion_id}
        onBoxOpenChange={onRatingBoxOpenChange}
      />
      <SuggestionArtifactChips suggestionId={added.suggestion_id} artifacts={added.artifacts} />
      {failed ? (
        <p className="todo-completion__alert" role="alert">
          {t('history.failedToMarkCompletionViewed')}
        </p>
      ) : null}
      <div ref={endRef} aria-hidden="true" className="todo-completion__end" />
    </section>
  );
}
