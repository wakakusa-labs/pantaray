import { useEffect, type MutableRefObject, type RefObject } from 'react';

import type { ComposerState } from './useOverlayComposerController';

/**
 * Once a send or a refresh took the focus off the page (`restoreRef`), puts it back: on the sent
 * message's controls while it is being sent, else on the composer. A focus the user moved
 * elsewhere meanwhile stays where it is.
 */
export function useComposerFocusRestore({
  composer,
  canCompose,
  restoreRef,
  composerRef,
  submissionControlRef,
}: {
  composer: ComposerState;
  /** Whether the composer shows; a change may bring back the field to focus. */
  canCompose: boolean;
  restoreRef: MutableRefObject<boolean>;
  composerRef: RefObject<HTMLTextAreaElement>;
  submissionControlRef: RefObject<HTMLButtonElement>;
}) {
  const { submission, failureKind, refreshState } = composer;
  useEffect(() => {
    if (submission?.state === 'submitting' && document.activeElement === document.body) {
      restoreRef.current = true;
    }
    if (!restoreRef.current) return;
    if (document.activeElement !== document.body) {
      if (submissionControlRef.current?.contains(document.activeElement)) return;
      restoreRef.current = false;
      return;
    }
    const target =
      failureKind === 'action_conflict'
        ? composerRef.current
        : submission
          ? submissionControlRef.current
          : composerRef.current;
    if (!target) return;
    target.focus();
    restoreRef.current = false;
  }, [
    canCompose,
    failureKind,
    refreshState,
    submission,
    restoreRef,
    composerRef,
    submissionControlRef,
  ]);
}
