import { useCallback, useId, useRef, useState, type ReactNode } from 'react';
import { Check, CircleAlert, Clipboard, PictureInPicture2 } from 'lucide-react';

import type { ActionConversationView as ActionConversationViewModel } from '../../../electron/src/actions/actionConversationModel';
import {
  ActionConversationView,
  type ConversationInterlude,
} from '@/components/action-conversation/ActionConversationView';
import { UserBrowserWaitLine } from '@/components/action-conversation/UserBrowserWaitLine';
import { lastScheduleSteps } from '@/components/action-conversation/scheduleSteps';
import { WatchBrowserContext } from '@/components/action-conversation/watchBrowserContext';
import { ApprovalPanel } from '@/components/agent-overlay/ApprovalPanel';
import { MarkdownBlock } from '@/components/agent-overlay/MarkdownRenderer';
import { SuggestionRating } from '@/components/agent-overlay/SuggestionRating';
import { useRatingBoxOpen } from '@/components/agent-overlay/useRatingBoxOpen';
import {
  ComposerSubmissionStatus,
  OverlayComposer,
} from '@/components/agent-overlay/OverlayComposer';
import { useConversationCopy } from '@/components/agent-overlay/conversationCopy';
import { useCompletionViewed } from '@/components/agent-overlay/useCompletionViewed';
import { useConversationScroll } from '@/components/agent-overlay/useConversationScroll';
import { useI18n } from '@/context/useI18n';
import type { TodoPlaceName } from '@/todos/groupTodosByProject';
import { useCopyWorkLink } from '@/history/useCopyWorkLink';
import { useLiveStageText } from '@/components/history/liveStageText';
import {
  ConversationSchedulesButton,
  ScheduleCards,
} from '@/components/schedules/ConversationSchedules';
import { conversationSchedules } from '@/components/schedules/scheduleSelection';
import { useHistoryLiveStages } from '@/hooks/useHistoryLiveStages';

import { ActionFeedbackResult } from './ActionFeedbackResult';
import { TaskTitle } from './TaskTitle';
import { useActionTask } from './useActionTask';
import { usePreviewScrollAnchor } from './usePreviewScrollAnchor';
import './actionTaskPane.css';

type ActionTaskPaneProps = {
  /** The pane holds one Action's state, so the page keys it by this id. */
  actionId: string;
  /** The history row's title for this Action. */
  title: string;
  /** Where the Action's TODO sits, named under the title; absent when it has no TODO. */
  place?: TodoPlaceName | null;
  /**
   * A file's preview, shown left of the conversation, which narrows to a column. It sits below
   * the header and beside the conversation, so opening and closing it keeps the conversation
   * mounted with its scroll position and draft. It gets the conversation so far, so a preview
   * can follow the Action's later edits.
   */
  renderPreview?: (view: ActionConversationViewModel | null) => ReactNode;
  /** Shows the app's page the Action works on in the preview; its browser rows offer it. */
  onWatchBrowser?: () => void;
  /** Where projects are added: the composer's @-mention option and an approval's folder hint. */
  onAddProject: () => void;
  /** Content under the latest answer, such as the files it produced. */
  renderFileChips?: (view: ActionConversationViewModel) => ReactNode;
  /**
   * Content under the conversation whatever its state, such as what the Action drafts for the
   * user to confirm; it is told whether a run is going (or waits on an approval).
   */
  renderUnderConversation?: (running: boolean) => ReactNode;
  /** The page's controls for the pane (close), last in its header. */
  pageControls?: ReactNode;
  /** What the conversation opens with, above its messages, such as what started it. */
  conversationStart?: ReactNode;
  /** Messages from outside the Action shown among its turns, such as what Pantaray added. */
  interludes?: readonly ConversationInterlude[];
};

/**
 * One Action in the main window's detail pane: its conversation (steps, diffs, answers, and the
 * schedules set in it), the approvals it waits on, and the composer that continues, stops or
 * resumes it. Its header opens all of its schedules.
 */
export function ActionTaskPane({
  actionId,
  title,
  place,
  renderPreview,
  onWatchBrowser,
  onAddProject,
  renderFileChips,
  renderUnderConversation,
  pageControls,
  conversationStart,
  interludes,
}: ActionTaskPaneProps) {
  const { t, language } = useI18n();
  const titleId = useId();
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const answerRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const focusConversation = useCallback(
    () => answerRef.current?.focus({ preventScroll: true }),
    []
  );
  const submissionControlRef = useRef<HTMLButtonElement>(null);
  const [reopenRequested, setReopenRequested] = useState(false);
  const [openSmallFailed, setOpenSmallFailed] = useState(false);
  const openSmall = () => {
    setOpenSmallFailed(false);
    window.electron?.history?.openConversation({ actionId }).catch((error: unknown) => {
      console.error('Failed to open the task in a small window:', error);
      setOpenSmallFailed(true);
    });
  };

  const task = useActionTask(actionId);
  const { view, lifecycle, status, conversation, approval, composer } = task;
  const draft = composer.state;
  const conversationCopy = useConversationCopy(window.electron?.actions, actionId);
  const link = useCopyWorkLink('action', actionId);
  const copyFailed =
    conversationCopy?.status === 'failed' ? t('overlay.copyConversationFailed') : null;
  useConversationScroll({
    actionId,
    userTurnId: draft.submission?.request.message.message_id ?? draft.resume?.messageId ?? null,
    liveUpdate: conversation.liveUpdate,
    paging: conversation.paging,
    scrollRef,
    contentRef,
    answerRef,
  });
  // The hook itself waits for a focused window with the answer's end in view.
  const { endRef: completionEndRef, failed: completionReadFailed } = useCompletionViewed(
    actionId,
    status.completionEventId,
    true
  );

  const liveText = useLiveStageText(useHistoryLiveStages().get(actionId) ?? null);
  // A run that ended but whose page read failed leaves no answer; reopening reads it again.
  const runEndedUnread = lifecycle !== null && lifecycle.status !== 'processing';
  const showReopen =
    conversation.openState === 'failed' ||
    (conversation.openState === 'opening' && reopenRequested) ||
    runEndedUnread;
  const reopenLabel = t(
    `overlay.composer.refresh.${
      conversation.openState === 'failed'
        ? 'failed'
        : conversation.openState === 'opening'
          ? 'loading'
          : 'idle'
    }`
  );

  const reopen = async (button: HTMLButtonElement) => {
    if (conversation.openState === 'opening') return;
    setReopenRequested(true);
    await conversation.reopen();
    window.requestAnimationFrame(() => {
      if (!button.isConnected && document.activeElement === document.body)
        textareaRef.current?.focus();
    });
  };
  const loadOlder = async (button: HTMLButtonElement) => {
    if (conversation.olderPageState === 'loading') return;
    const page = await conversation.loadOlder();
    if (page?.next_cursor === null && document.activeElement === button) answerRef.current?.focus();
  };

  const [ratingBoxOpen, showRatingBox] = useRatingBoxOpen(() => textareaRef.current);
  const preview = renderPreview?.(view) ?? null;
  const capturePreviewAnchor = usePreviewScrollAnchor(preview !== null);
  // An Action started from a suggestion opens with it, as the Overlay does.
  const approvedSuggestion = view?.action?.approved_suggestion ?? null;
  const suggestionLabel = t('history.status.suggestion');
  // The schedules a suggestion set up with its TODO, which this conversation continues, open it
  // under the suggestion; one a later step changed shows there instead.
  const scheduleSteps = lastScheduleSteps(view?.items ?? []);
  const todoCards = (
    <ScheduleCards
      select={(hook) =>
        hook.todo_id !== null &&
        hook.target_action_id === actionId &&
        !scheduleSteps.has(hook.hook_id)
      }
    />
  );

  return (
    <section
      className={preview ? 'action-task action-task--split' : 'action-task'}
      aria-labelledby={titleId}
    >
      <header className="action-task__header">
        <TaskTitle id={titleId} title={title} place={place} />
        {status.kind === 'approval_pending' ? (
          <p className="action-task__state">{t('history.status.approvalPending')}</p>
        ) : liveText !== null ? (
          // Visual only: it changes on every step, and the conversation announces the run.
          <p className="action-task__state" aria-hidden="true">
            {liveText}
          </p>
        ) : null}
        <div className="action-task__header-actions">
          <ConversationSchedulesButton select={conversationSchedules(actionId)} />
          <button
            type="button"
            className="action-task__icon-button"
            aria-label={link.label}
            data-tooltip={link.title}
            onClick={link.copy}
          >
            <link.Icon size={17} strokeWidth={1.8} aria-hidden />
          </button>
          {link.failed ? (
            <span className="action-task__sr-only" role="alert">
              {link.failed}
            </span>
          ) : null}
          {/* The small window follows the task while the user works elsewhere; this one stays. */}
          <button
            type="button"
            className="action-task__icon-button"
            aria-label={t('history.openSmall')}
            data-tooltip={t('history.openSmall')}
            onClick={openSmall}
          >
            <PictureInPicture2 size={17} strokeWidth={1.8} aria-hidden />
          </button>
          {conversationCopy ? (
            <button
              type="button"
              className="action-task__icon-button"
              aria-label={t('overlay.copyConversation')}
              data-tooltip={copyFailed ?? t('overlay.copyConversation')}
              onClick={conversationCopy.copy}
            >
              {conversationCopy.status === 'copied' ? (
                <Check size={17} strokeWidth={1.8} aria-hidden />
              ) : conversationCopy.status === 'failed' ? (
                <CircleAlert size={17} strokeWidth={1.8} aria-hidden />
              ) : (
                <Clipboard size={17} strokeWidth={1.8} aria-hidden />
              )}
            </button>
          ) : null}
          {copyFailed ? (
            <span className="action-task__sr-only" role="alert">
              {copyFailed}
            </span>
          ) : null}
          {openSmallFailed ? (
            <p className="action-task__state" role="alert">
              {t('history.openSmallFailed')}
            </p>
          ) : null}
          {pageControls}
        </div>
      </header>
      {preview}
      <div className="action-task__scroll" ref={scrollRef} onClickCapture={capturePreviewAnchor}>
        <div className="action-task__column" ref={contentRef}>
          <div className="action-task__conversation" ref={answerRef} tabIndex={-1}>
            {conversationStart}
            {/* A conversation a schedule or a reply opened has no suggestion shown above it. */}
            {approvedSuggestion ? null : todoCards}
            {approvedSuggestion ? (
              <section className="action-task__suggestion" aria-label={suggestionLabel}>
                <span className="action-task__suggestion-label" aria-hidden="true">
                  {suggestionLabel}
                </span>
                <MarkdownBlock text={approvedSuggestion.content} isStreamFinished />
                {/* Under its text, before its rating, which closes the suggestion. */}
                {todoCards}
                <SuggestionRating
                  suggestionId={approvedSuggestion.suggestion_id}
                  onBoxOpenChange={showRatingBox}
                />
              </section>
            ) : null}
            {view?.action &&
            (view.nextCursor !== null || conversation.olderPageState === 'failed') ? (
              <button
                className="action-conversation__disclosure"
                type="button"
                aria-disabled={conversation.olderPageState === 'loading'}
                aria-live={conversation.olderPageState === 'failed' ? 'assertive' : undefined}
                onClick={(event) => void loadOlder(event.currentTarget)}
              >
                {t(`overlay.conversation.${conversation.olderPageState}`)}
              </button>
            ) : null}
            {conversation.awaitingPage && !showReopen ? (
              <p className="action-task__status" role="status">
                {t('history.task.loading')}
              </p>
            ) : null}
            {view ? (
              <WatchBrowserContext.Provider
                value={task.appBrowserLive && onWatchBrowser ? onWatchBrowser : null}
              >
                <ActionConversationView
                  view={view}
                  lifecycle={lifecycle}
                  toolOutputLoader={task.toolOutputLoader}
                  interludes={interludes}
                />
              </WatchBrowserContext.Provider>
            ) : null}
            {status.thinking ? (
              // Screen readers already hear "Running" from the conversation.
              <p className="action-task__thinking" aria-hidden>
                {t('overlay.thinking')}
              </p>
            ) : null}
            {status.failedWithoutOutcome ? (
              <section className="action-conversation__outcome" role="status">
                <p>
                  {lifecycle ? t('overlay.executionStoppedWithError') : t('common.unexpectedError')}
                </p>
              </section>
            ) : null}
            {status.completionEventId !== null ? (
              <>
                <div ref={completionEndRef} aria-hidden="true" className="action-task__end" />
                {view && renderFileChips ? renderFileChips(view) : null}
              </>
            ) : null}
            {view?.action ? (
              <ActionFeedbackResult
                actionId={actionId}
                view={view}
                completionId={status.completionEventId}
                focusConversation={focusConversation}
              />
            ) : null}
            {renderUnderConversation?.(
              status.kind === 'running' || status.kind === 'approval_pending'
            )}
            {completionReadFailed ? (
              <p className="action-task__alert" role="alert">
                {t('history.failedToMarkCompletionViewed')}
              </p>
            ) : null}
            {showReopen ? (
              <button
                className="action-conversation__retry"
                type="button"
                aria-disabled={conversation.openState === 'opening'}
                aria-live={conversation.openState === 'failed' ? 'assertive' : undefined}
                onClick={(event) => void reopen(event.currentTarget)}
              >
                {reopenLabel}
              </button>
            ) : null}
          </div>
        </div>
      </div>
      <div className="action-task__dock">
        <UserBrowserWaitLine waits={task.userBrowserWaits} />
        {status.kind === 'approval_pending' && approval.blockers.length > 0 ? (
          <div className="action-task__approvals">
            {approval.blockers.map((blocker) => (
              <ApprovalPanel
                key={`${blocker.approvalSessionId}:${blocker.toolRequestId}`}
                approvalPanel={blocker}
                approvalErrorMessage={approval.errorMessage}
                isSubmittingApproval={approval.isSubmitting}
                onDecide={(decision) => void approval.decide(decision, blocker)}
                onOpenWorkspaceSettings={onAddProject}
                t={t}
                language={language}
              />
            ))}
          </div>
        ) : null}
        {/* The suggestion's reason box is the only input while it is open. */}
        {ratingBoxOpen ? null : (
          <OverlayComposer
            draft={draft.draft}
            mentions={draft.mentions}
            quoting={{ ...composer.quoting, sourceRef: contentRef }}
            submissionControls={
              draft.submission ? (
                <ComposerSubmissionStatus
                  composer={draft}
                  controlRef={submissionControlRef}
                  onRetry={composer.retrySubmission}
                  onRefresh={(button) => void composer.refreshSubmission(button)}
                  onStop={composer.stopShown ? task.stop : undefined}
                  stopState={composer.stopState}
                />
              ) : null
            }
            retryAcceptance={false}
            attachments={draft.attachments}
            attachmentFailure={draft.attachmentFailure}
            validationFailed={draft.validationFailed}
            canAttach={composer.canAttach}
            action={composer.action}
            canSend={composer.canSend}
            resumeFailed={draft.resume?.state === 'failed'}
            stopState={composer.stopState}
            sendSuperseded={draft.failureKind === 'superseded'}
            canResume={composer.canResume}
            textareaRef={textareaRef}
            onAddProject={onAddProject}
            onDraftChange={composer.changeDraft}
            onAttachFiles={(files) => void composer.attachFiles(files)}
            onRemoveAttachment={composer.removeAttachment}
            onSubmit={task.send}
            onStop={task.stop}
            onResume={task.resume}
          />
        )}
      </div>
    </section>
  );
}
