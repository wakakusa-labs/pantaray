import { useEffect, useId, useRef, useState } from 'react';

import type { ActionConversationView } from '../../../electron/src/actions/actionConversationModel';
import type { ActionFeedbackResult as VerifiedResult } from '../../../electron/src/actions/actionFeedbackFetch';
import { useI18n } from '@/context/useI18n';

const PENDING_REFRESH_MS = 15_000;

type FeedbackStatus = 'copied' | 'saveFailed' | 'copyFailed' | 'discardFailed';

function adoptedUserSteps(view: ActionConversationView): string[] {
  return view.items.flatMap((item) =>
    item.kind === 'run'
      ? item.lines.flatMap((line) =>
          line.kind === 'user' &&
          line.source === 'canonical' &&
          line.entry.status === 'adopted' &&
          line.entry.message_id !== null
            ? [line.entry.step_id]
            : []
        )
      : []
  );
}

function saveFile(name: string, bytes: ArrayBuffer) {
  const url = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
}

export function ActionFeedbackResult({
  actionId,
  view,
  completionId,
  focusConversation,
}: {
  actionId: string;
  view: ActionConversationView;
  completionId: string | null;
  focusConversation: () => void;
}) {
  const { t } = useI18n();
  const headingId = useId();
  const [result, setResult] = useState<VerifiedResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<{ processId: string; kind: FeedbackStatus } | null>(null);
  const card = useRef<HTMLElement>(null);
  const live = useRef(false);
  const liveProcess = useRef<string | null>(null);
  const discardedProcess = useRef<string | null>(null);
  const settledStep = useRef<string | null>(null);
  const adopted = adoptedUserSteps(view);
  const couldHaveFeedback =
    adopted.length > 1 || view.action?.suggestion_id != null || view.nextCursor !== null;
  const stepId = couldHaveFeedback ? (adopted[adopted.length - 1] ?? null) : null;

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
      liveProcess.current = null;
    };
  }, []);

  useEffect(() => {
    const readResult = window.electron?.actions?.readFeedbackResult;
    if (!readResult) return;
    let request = 0;
    let timer = 0;
    let active = true;
    const stopPolling = () => window.clearTimeout(timer);
    const refresh = async () => {
      stopPolling();
      const current = ++request;
      const latest = await readResult({ actionId }).catch(() => null);
      if (!active || current !== request) return;
      const visible =
        latest &&
        latest.process_id !== discardedProcess.current &&
        (stepId === null || latest.feedback_step_id === stepId) &&
        Date.parse(latest.expires_at) > Date.now()
          ? latest
          : null;
      if (visible === null && card.current?.contains(document.activeElement)) focusConversation();
      liveProcess.current = visible?.process_id ?? null;
      setResult(visible);
      if (visible) settledStep.current = visible.feedback_step_id;
      // Behind the foreground Action, verification can take longer than the user run.
      if (stepId !== null && stepId !== settledStep.current && document.hasFocus()) {
        timer = window.setTimeout(() => void refresh(), PENDING_REFRESH_MS);
      }
    };
    const onFocus = () => void refresh();
    window.addEventListener('focus', onFocus);
    window.addEventListener('blur', stopPolling);
    void refresh();
    return () => {
      active = false;
      stopPolling();
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('blur', stopPolling);
    };
  }, [actionId, completionId, focusConversation, stepId]);

  useEffect(() => {
    if (!result) return;
    const timer = window.setTimeout(
      () => {
        if (card.current?.contains(document.activeElement)) focusConversation();
        liveProcess.current = null;
        setResult(null);
      },
      Math.max(0, Date.parse(result.expires_at) - Date.now())
    );
    return () => window.clearTimeout(timer);
  }, [focusConversation, result]);

  const actions = window.electron?.actions;
  if (!result || !actions || (stepId !== null && result.feedback_step_id !== stepId)) return null;
  const { answer, notes, process_id: processId } = result;
  const notesHeadingId = headingId + '-notes';
  const feedbackStatus = status?.processId === processId ? status.kind : null;
  const clipboard = window.electron?.clipboard;
  const revision = { actionId, processId };
  const isCurrent = () => live.current && liveProcess.current === processId;
  const hide = () => {
    if (card.current?.contains(document.activeElement)) focusConversation();
    liveProcess.current = null;
    setResult(null);
  };
  const perform = async (operation: () => Promise<void>, failure: FeedbackStatus) => {
    if (busy || !isCurrent()) return;
    setStatus(null);
    setBusy(true);
    try {
      await operation();
    } catch {
      if (isCurrent()) setStatus({ processId, kind: failure });
    } finally {
      if (live.current) setBusy(false);
    }
  };

  return (
    <section className="action-task__feedback" aria-labelledby={headingId} ref={card}>
      <h2 id={headingId}>{t('history.feedback.title')}</h2>
      {answer ? <p>{answer}</p> : null}
      {result.files.length > 0 ? (
        <ul>
          {result.files.map(({ file_index: fileIndex, name }) => (
            <li key={fileIndex}>
              <span>{name}</span>
              <button
                type="button"
                aria-disabled={busy}
                aria-label={t('history.feedback.saveFile', { name })}
                onClick={() =>
                  void perform(async () => {
                    const bytes = await actions.downloadFeedbackFile({ ...revision, fileIndex });
                    if (!isCurrent()) return;
                    if (!bytes || Date.parse(result.expires_at) <= Date.now()) {
                      hide();
                      return;
                    }
                    saveFile(name, bytes);
                  }, 'saveFailed')
                }
              >
                {t('common.save')}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      <footer>
        {answer && clipboard ? (
          <button
            type="button"
            aria-disabled={busy}
            onClick={() =>
              void perform(async () => {
                await clipboard.writeText(answer);
                if (isCurrent()) setStatus({ processId, kind: 'copied' });
              }, 'copyFailed')
            }
          >
            {t('history.feedback.copy')}
          </button>
        ) : null}
        <button
          type="button"
          aria-disabled={busy}
          onClick={() =>
            void perform(async () => {
              await actions.discardFeedbackResult(revision);
              discardedProcess.current = processId;
              if (isCurrent()) hide();
            }, 'discardFailed')
          }
        >
          {t('history.feedback.discard')}
        </button>
      </footer>
      {feedbackStatus ? (
        <p role={feedbackStatus === 'copied' ? 'status' : 'alert'}>
          {t(`history.feedback.${feedbackStatus}`)}
        </p>
      ) : null}
      {notes === undefined ? null : (
        <section className="action-task__feedback-notes" aria-labelledby={notesHeadingId}>
          <h3 id={notesHeadingId}>{t('history.feedback.notesTitle')}</h3>
          <p>{notes}</p>
        </section>
      )}
    </section>
  );
}
