import { ArrowUp, ThumbsDown, ThumbsUp, X } from 'lucide-react';
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import styled from 'styled-components';

import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import { todoRefusalMessage } from '@/todos/useTodoMutations';

import type {
  SuggestionRateRequest,
  SuggestionRatingView,
} from '../../../electron/src/suggestions/suggestionRating';
import { ComposerActions, ComposerForm, ComposerPrimaryButton } from './OverlayComposer';

type Rating = SuggestionRateRequest['rating'];

const Root = styled.div`
  display: grid;
  gap: var(--space-sm);
  margin-top: var(--space-sm);
`;

const Buttons = styled.div`
  display: flex;
  gap: 2px;
`;

const RatingButton = styled.button`
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  color: var(--text-secondary);
  background: transparent;
  cursor: pointer;
  transition: background-color 120ms ease;

  svg {
    width: 16px;
    height: 16px;
  }

  &[aria-pressed='true'] {
    color: var(--text-primary);
  }

  &:hover {
    background: rgba(255, 255, 255, 0.08);
  }

  &:focus-visible {
    outline: 2px solid rgba(255, 255, 255, 0.7);
    outline-offset: 2px;
  }
`;

const ReasonField = styled.textarea`
  box-sizing: border-box;
  display: block;
  width: 100%;
  padding: 4px;
  border: 0;
  color: var(--text-primary);
  background: transparent;
  padding-right: 32px;
  font: inherit;
  field-sizing: content;
  min-height: calc(2lh + 8px);
  max-height: calc(8lh + 8px);
  resize: none;

  &::placeholder {
    color: #757575;
  }

  &:focus-visible {
    outline: none;
  }
`;

// The box is the only input while it is open; its × gives the reply field back.
const Box = styled(ComposerForm)`
  position: relative;
`;

const CloseBox = styled(RatingButton)`
  position: absolute;
  top: 6px;
  right: 6px;
`;

const DeleteTodo = styled.label`
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 4px;
  color: var(--text-secondary);
  font-size: var(--text-meta-size);
  cursor: pointer;
`;

const Quiet = styled.p`
  margin: 0;
  color: var(--text-secondary);
  font-size: var(--text-meta-size);
  white-space: pre-wrap;
`;

const Failure = styled.p`
  margin: 0;
  color: var(--danger-color);
  font-size: var(--text-meta-size);
`;

/**
 * Good and bad under a suggestion's text, wherever it shows. Pressing the pressed one takes it
 * back. Bad opens a box for what was not good, which can also delete the suggestion's TODO; a
 * rating by itself accepts, dismisses, checks or deletes nothing.
 */
export function SuggestionRating({
  suggestionId,
  onBoxOpenChange,
}: {
  suggestionId: string;
  /** Hears whether the reason box is open, for a view that hides its reply field meanwhile. */
  onBoxOpenChange?: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const [view, setView] = useState<SuggestionRatingView | null>(null);
  const [writing, setWriting] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);
  const [draft, setDraft] = useState('');
  const [deleteTodo, setDeleteTodo] = useState(false);
  // Sent with no words, the box closes until the rating changes.
  const [sent, setSent] = useState(false);
  // The reason may be saved while the TODO's delete was refused or failed: the box stays for it.
  const [deleteFailed, setDeleteFailed] = useState(false);
  // Closed with ×: the bad rating stays, and pressing bad again opens the box anew.
  const [closed, setClosed] = useState(false);
  const fieldRef = useRef<HTMLTextAreaElement>(null);
  const [focusField, setFocusField] = useState(false);

  useEffect(() => {
    let current = true;
    setView(null);
    const suggestions = window.electron?.suggestions;
    if (!suggestions) return;
    // A call that throws at once is a failed read too: the rating stays away and the view it
    // sits in keeps rendering.
    new Promise<SuggestionRatingView>((resolve) =>
      resolve(suggestions.readRating({ suggestionId }))
    )
      .then((read) => {
        if (current) setView(read);
      })
      .catch((error: unknown) => {
        // Without the rating as stored, a press could overwrite it: the buttons stay away.
        console.error('Failed to read the suggestion rating:', error);
      });
    return () => {
      current = false;
    };
  }, [suggestionId]);

  const rating = view?.rating ?? null;
  const boxOpen =
    rating?.kind === 'bad' && !closed && ((rating.reason === null && !sent) || deleteFailed);
  const onBoxOpenChangeRef = useRef(onBoxOpenChange);
  useEffect(() => {
    onBoxOpenChangeRef.current = onBoxOpenChange;
  });
  useEffect(() => {
    if (!boxOpen) return;
    onBoxOpenChangeRef.current?.(true);
    return () => onBoxOpenChangeRef.current?.(false);
  }, [boxOpen]);

  useEffect(() => {
    if (!focusField) return;
    fieldRef.current?.focus();
    setFocusField(false);
  }, [focusField]);

  const suggestions = window.electron?.suggestions;
  if (view === null || !suggestions) return null;

  const rate = async (next: Rating) => {
    if (writing) return;
    setWriting(true);
    setFailure(null);
    try {
      const written = await suggestions.rate({ suggestionId, rating: next });
      // A new rating starts the box afresh; until it is stored the box stays as it is.
      setDraft('');
      setDeleteTodo(false);
      setSent(false);
      setDeleteFailed(false);
      setClosed(false);
      setView(written);
      setFocusField(next?.kind === 'bad');
    } catch (error) {
      console.error('Failed to rate the suggestion:', error);
      setFailure('todo.error.generic');
    } finally {
      setWriting(false);
    }
  };

  const reason = draft.trim();
  const canSend = !writing && (reason !== '' || deleteTodo);
  const send = async () => {
    if (!canSend) return;
    setWriting(true);
    setFailure(null);
    let deleting = false;
    try {
      let next = view;
      if (reason !== '') {
        const written: Rating = { kind: 'bad', reason };
        next = await suggestions.rate({ suggestionId, rating: written });
        setView(next);
        setDraft('');
      }
      if (deleteTodo && next.deletableTodoId !== null) {
        deleting = true;
        const todos = window.electron?.todos;
        if (!todos) throw new Error('TODO bridge is unavailable.');
        const result = await todos.delete({ todo_id: next.deletableTodoId });
        if (result.kind !== 'ok') {
          setFailure(todoRefusalMessage(result.code));
          setDeleteFailed(true);
          return;
        }
        setView({ ...next, deletableTodoId: null });
      }
      setDeleteTodo(false);
      setDeleteFailed(false);
      setSent(true);
    } catch (error) {
      console.error('Failed to send the suggestion rating:', error);
      setFailure('todo.error.generic');
      if (deleting) setDeleteFailed(true);
    } finally {
      setWriting(false);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // An IME's Enter confirms the conversion; only a plain Enter sends.
    if (event.nativeEvent.isComposing || event.key !== 'Enter' || event.shiftKey) return;
    event.preventDefault();
    void send();
  };

  const box = boxOpen ? (
    <Box
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
    >
      <ReasonField
        ref={fieldRef}
        value={draft}
        rows={2}
        aria-label={t('overlay.rating.reasonPlaceholder')}
        placeholder={t('overlay.rating.reasonPlaceholder')}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={onKeyDown}
      />
      <ComposerActions>
        {view.deletableTodoId !== null ? (
          <DeleteTodo>
            <input
              type="checkbox"
              checked={deleteTodo}
              onChange={(event) => setDeleteTodo(event.target.checked)}
            />
            {t('overlay.rating.deleteTodo')}
          </DeleteTodo>
        ) : null}
        <ComposerPrimaryButton
          type="submit"
          disabled={!canSend}
          aria-label={t('overlay.composer.send')}
          data-tooltip={t('overlay.composer.send')}
        >
          <ArrowUp strokeWidth={2.25} aria-hidden />
        </ComposerPrimaryButton>
      </ComposerActions>
      <CloseBox
        type="button"
        aria-label={t('overlay.rating.closeBox')}
        data-tooltip={t('overlay.rating.closeBox')}
        onClick={() => {
          setClosed(true);
          setFailure(null);
        }}
      >
        <X strokeWidth={1.75} aria-hidden />
      </CloseBox>
    </Box>
  ) : null;

  return (
    <Root>
      <Buttons role="group" aria-label={t('overlay.rating.label')}>
        <RatingButton
          type="button"
          aria-pressed={rating?.kind === 'good'}
          aria-label={t('overlay.rating.good')}
          data-tooltip={t('overlay.rating.good')}
          onClick={() => void rate(rating?.kind === 'good' ? null : { kind: 'good' })}
        >
          <ThumbsUp
            strokeWidth={1.75}
            fill={rating?.kind === 'good' ? 'currentColor' : 'none'}
            aria-hidden
          />
        </RatingButton>
        <RatingButton
          type="button"
          aria-pressed={rating?.kind === 'bad'}
          aria-label={t('overlay.rating.bad')}
          data-tooltip={t('overlay.rating.bad')}
          onClick={() => void rate(rating?.kind === 'bad' ? null : { kind: 'bad', reason: null })}
        >
          <ThumbsDown
            strokeWidth={1.75}
            fill={rating?.kind === 'bad' ? 'currentColor' : 'none'}
            aria-hidden
          />
        </RatingButton>
      </Buttons>
      {rating?.kind === 'bad' && rating.reason !== null ? <Quiet>{rating.reason}</Quiet> : null}
      {box}
      {failure ? <Failure role="alert">{t(failure)}</Failure> : null}
    </Root>
  );
}
