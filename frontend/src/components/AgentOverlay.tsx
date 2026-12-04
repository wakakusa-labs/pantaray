import {
  initialComposerState,
  reconcileCanonicalSubmission,
  useOverlayComposerController,
} from './agent-overlay/useOverlayComposerController';
import {
  createConversationPaging,
  EMPTY_CONVERSATION_PAGING,
} from './agent-overlay/conversationPaging';
import { useConversationScroll } from './agent-overlay/useConversationScroll';
import { useConversationCopy } from './agent-overlay/conversationCopy';
import React, { useEffect, useMemo, useRef, useState } from 'react';
import AgentOverlayShell from './agent-overlay/AgentOverlayShell';
import { useAgentOverlayController } from './agent-overlay/useAgentOverlayController';
import { useI18n } from '@/context/useI18n';
import { useOverlayHeaderDrag } from './agent-overlay/useOverlayHeaderDrag';
import { ActionConversationView } from './action-conversation/ActionConversationView';
import { projectActionConversationView } from '../../electron/src/actions/actionConversationModel';
import type {
  ActionLiveSnapshot,
  ActionTransientToolStep,
} from '../../electron/src/actions/actionLiveCore';
import { createActionToolOutputLoader } from '../../electron/src/actions/actionToolOutputLoader';
import { useActionApprovalDecisionController } from './agent-overlay/useActionApprovalDecisionController';
import { actionStopTarget, useActionStop } from './agent-overlay/useActionStop';
import { useCompletionViewed } from './agent-overlay/useCompletionViewed';
import { useStandaloneComposerFocus } from './agent-overlay/useStandaloneComposerFocus';
import {
  ComposerStopButton,
  ComposerSubmissionRow,
  ComposerSubmissionStatus,
  OverlayComposer,
} from './agent-overlay/OverlayComposer';
import { QuickTodoPanel } from './agent-overlay/QuickTodoPanel';
import { SuggestionTodoActions } from './agent-overlay/SuggestionTodoActions';
import { useTodoPlaceName } from './agent-overlay/useTodoPlaceName';
type AgentOverlayProps = {
  entryMode?: 'overlay' | 'standalone';
  /** Existing Action this standalone Overlay continues, or null for the panel that adds a TODO. */
  initialActionId?: string | null;
};
/** A suggestion's panel, an Action's, or (standalone with no Action) the one that adds a TODO. */
const AgentOverlay: React.FC<AgentOverlayProps> = ({
  entryMode = 'overlay',
  initialActionId = null,
}) =>
  entryMode === 'standalone' && initialActionId === null ? (
    <QuickTodoPanel />
  ) : (
    <ConversationOverlay entryMode={entryMode} initialActionId={initialActionId} />
  );
const ConversationOverlay = ({
  entryMode,
  initialActionId,
}: {
  entryMode: 'overlay' | 'standalone';
  initialActionId: string | null;
}) => {
  const ctrl = useAgentOverlayController(entryMode === 'standalone');
  const headerDrag = useOverlayHeaderDrag();
  const { state, setContentReady } = ctrl;
  const { language, t } = useI18n();
  const actions = window.electron?.actions;
  if (window.electron && !actions) throw new Error('Missing Actions bridge.');
  const [liveState, setLiveState] = useState<Pick<
    ActionLiveSnapshot,
    'actionId' | 'lifecycle'
  > | null>(null);
  const [paging, setPaging] = useState(EMPTY_CONVERSATION_PAGING);
  const livePageRef = useRef<{ actionId: string; version: number } | null>(null);
  const { pages, olderPageState, boundPageState } = paging;
  const conversation = useMemo(
    () => (actions ? createConversationPaging(actions, setPaging) : null),
    [actions]
  );
  useEffect(() => () => conversation?.dispose(), [conversation]);
  const [transientToolSteps, setTransientToolSteps] = useState<readonly ActionTransientToolStep[]>(
    []
  );
  // Kept with its Action, so a panel that moves on to another Action shows none of these.
  const [userBrowserWaits, setUserBrowserWaits] = useState<Pick<
    ActionLiveSnapshot,
    'actionId' | 'userBrowserWaits'
  > | null>(null);
  const {
    composer,
    conversationActionId,
    images,
    files,
    canAttach,
    refs: supplementRefs,
    supplement,
    supplementInvalid,
    setComposer,
    composerGenerationRef,
    submissionRefreshScopeRef,
    restoreComposerFocusRef,
    submitDraft,
    requestResume,
    changeDraft,
    quoting,
    hasMessage: hasWords,
    attachFiles,
    removeAttachment,
    refreshSubmission,
    retrySubmission,
  } = useOverlayComposerController({
    actions,
    initialActionId,
    suggestionId: entryMode === 'overlay' ? state.suggestionId : null,
    suggestionAccepted: entryMode === 'overlay' && state.reactionState === 'accepted',
    language,
    onRefreshedPage: (page) => {
      conversation?.update(page);
      setLiveState((current) => (current === liveState ? null : current));
    },
    fallbackActionId: entryMode === 'overlay' ? state.currentActionId : null,
  });
  const standaloneComposerRef = useRef<HTMLTextAreaElement>(null);
  const submissionControlRef = useRef<HTMLButtonElement>(null);
  const toolOutputLoader = useMemo(
    () => (actions ? createActionToolOutputLoader(actions.readToolOutputPage) : null),
    [actions]
  );
  const approval = useActionApprovalDecisionController({ t });
  const { approvalBlockers, approvalUiState, setApprovalBlockers } = approval;
  useStandaloneComposerFocus(entryMode === 'standalone', standaloneComposerRef);
  useEffect(() => {
    submissionRefreshScopeRef.current += 1;
    setApprovalBlockers([]);
    if (!actions || !toolOutputLoader) return;
    return actions.onConversationUpdated((update) => {
      if (update.kind === 'reset') {
        livePageRef.current = null;
        submissionRefreshScopeRef.current += 1;
        restoreComposerFocusRef.current = false;
        toolOutputLoader.clear();
        conversation?.reset();
        setLiveState(null);
        setTransientToolSteps([]);
        setApprovalBlockers([]);
        setUserBrowserWaits(null);
        composerGenerationRef.current += 1;
        setComposer(initialComposerState(initialActionId));
      } else if (
        conversationActionId !== null &&
        update.snapshot.actionId === conversationActionId
      ) {
        const { actionId, pageVersion, page, lifecycle } = update.snapshot;
        setLiveState({ actionId, lifecycle });
        if (
          livePageRef.current?.actionId !== actionId ||
          livePageRef.current.version !== pageVersion
        ) {
          livePageRef.current = { actionId, version: pageVersion };
          conversation?.update(page);
        }
        setTransientToolSteps(update.snapshot.transientToolSteps);
        setApprovalBlockers(update.snapshot.approvalBlockers);
        setUserBrowserWaits({ actionId, userBrowserWaits: update.snapshot.userBrowserWaits });
        if (update.snapshot.page) {
          const page = update.snapshot.page;
          if (submissionControlRef.current?.contains(document.activeElement)) {
            restoreComposerFocusRef.current = true;
          }
          setComposer((current) => reconcileCanonicalSubmission(current, page));
        }
      }
    });
  }, [
    actions,
    conversationActionId,
    conversation,
    composerGenerationRef,
    restoreComposerFocusRef,
    setComposer,
    submissionRefreshScopeRef,
    initialActionId,
    setApprovalBlockers,
    toolOutputLoader,
  ]);

  const visiblePages =
    conversationActionId !== null && pages?.[0].action.action_id === conversationActionId
      ? pages
      : null;
  const view = projectActionConversationView(
    visiblePages,
    composer.submission ? [composer.submission] : [],
    visiblePages ? transientToolSteps : []
  );
  const currentView = view.action !== null || composer.submission !== null ? view : null;
  // A message-only suggestion has no start of its own, and a dismissed offer has none left: a
  // reply to either starts a new conversation that opens with the suggestion.
  const repliesToSuggestion =
    state.interactionContract === 'message_only' || state.reactionState === 'rejected';
  const approvedSuggestion = currentView?.action?.approved_suggestion ?? null;
  const todoPlace = useTodoPlaceName(state.todo);
  // A raised suggestion shows only its TODO, to open or delete, until an Action takes it over (a
  // delete would then take the Action too); one the main window opens keeps its text and reply.
  // One added to a TODO shows its text too, and opens that TODO, which is not its to delete.
  const added = state.todo?.appended != null;
  const todoCard =
    entryMode === 'overlay' &&
    !state.openedFromMainWindow &&
    state.todo !== null &&
    state.suggestionId !== null &&
    state.currentActionId === null &&
    state.requestState === 'idle' &&
    state.reactionState !== 'accepted'
      ? { suggestionId: state.suggestionId, todoId: state.todo.todo_id }
      : null;
  const suggestionDisplay = {
    suggestionText:
      approvedSuggestion?.content ??
      ((todoCard !== null && !added) || (repliesToSuggestion && currentView?.action)
        ? ''
        : state.suggestionText),
    isSuggestionStreamFinished: approvedSuggestion !== null || state.isSuggestionStreamFinished,
    isSuggestionAccepted:
      approvedSuggestion !== null ||
      (state.interactionContract === 'action_offer' && state.reactionState === 'accepted'),
    // How the TODO stands shows until a reply carries the work on; the conversation shows it then.
    todo: state.todo && {
      ...state.todo,
      state: currentView?.action || state.reactionState === 'accepted' ? null : state.todo.state,
    },
    todoPlace,
    dismissal:
      state.interactionContract === 'action_offer' && state.reactionState === 'rejected'
        ? { reason: state.dismissReason }
        : null,
    artifacts: currentView?.action ? [] : state.artifacts,
  };
  const canonicalPage =
    paging.currentPage?.action.action_id === conversationActionId ? paging.currentPage : null;
  const lifecycle = liveState?.actionId === conversationActionId ? liveState.lifecycle : null;
  useConversationScroll({
    actionId: conversationActionId,
    userTurnId:
      composer.submission?.request.message.message_id ?? composer.resume?.messageId ?? null,
    liveUpdate: liveState,
    paging,
    scrollRef: ctrl.scrollableContentRef,
    contentRef: ctrl.contentInnerRef,
    answerRef: ctrl.answerAreaRef,
  });
  const canonicalStatus = canonicalPage?.action.status;
  const isTerminal = lifecycle
    ? lifecycle.status !== 'processing'
    : canonicalStatus && !['queued', 'processing'].includes(canonicalStatus);
  const isStartedSubmissionCurrent = Boolean(
    composer.submissionStartFence?.processId &&
    composer.submissionStartFence.sequence === state.lastSequence &&
    composer.submissionStartFence.processId === currentView?.action?.latest_run_id
  );
  const pageStatus =
    state.isActionStreamFinished && !isTerminal && !isStartedSubmissionCurrent
      ? null
      : canonicalStatus;
  const actionStatus =
    lifecycle?.status ??
    (pageStatus === 'queued' ? 'processing' : (pageStatus ?? state.actionStatusState));
  const operationalError =
    !lifecycle &&
    !isTerminal &&
    !isStartedSubmissionCurrent &&
    (state.actionFailureStage === 'start_failed' ||
      state.actionFailureStage === 'persist_final_state_failed')
      ? (state.actionFailureMessagePublic ?? '')
      : '';
  // 実行が失敗して終わったのに canonical な結果行がまだ会話に現れていない間（会話の更新前、
  // または更新に失敗したとき）は、オーバーレイに失敗の手掛かりが何も残らない。
  // 終了状態のラベルは持たない方針なので、結果行が届くまでの間だけ地の文で非成功を伝える。
  const currentRunId =
    lifecycle?.processId ?? canonicalPage?.action.latest_run_id ?? state.currentProcessId;
  const currentRunLines =
    currentView?.items.flatMap((item) =>
      item.kind === 'run' && item.runId === currentRunId ? item.lines : []
    ) ?? [];
  const latestRunOutcomeShown = currentRunLines.some(
    (line) => line.kind === 'final_output' || line.kind === 'terminal_outcome'
  );
  const completionEventId =
    latestRunOutcomeShown && !operationalError
      ? (canonicalPage?.runs.find((run) => run.run_id === canonicalPage.action.latest_run_id)
          ?.completion_event_id ?? null)
      : null;
  const { endRef: completionEndRef, failed: completionReadFailed } = useCompletionViewed(
    conversationActionId,
    completionEventId,
    (entryMode === 'standalone' || state.isOverlayVisible) &&
      (state.historyExpandOverride ?? state.isExpanded)
  );
  const failureFallbackText =
    !operationalError &&
    (actionStatus === 'error' || actionStatus === 'timeout') &&
    !latestRunOutcomeShown
      ? lifecycle
        ? t('overlay.executionStoppedWithError')
        : state.actionFailureMessagePublic || t('common.unexpectedError')
      : null;
  // Main pushes the bound conversation when the Overlay opens; this is the
  // recovery path for a failed push, so the window is never a dead blank.
  const loadBoundConversation = async (focusOwner: HTMLButtonElement) => {
    if (conversationActionId === null) return;
    const restoreFocus = focusOwner.contains(document.activeElement);
    const page = await conversation?.loadBound(conversationActionId);
    if (!page) return;
    setLiveState((current) => (current === liveState ? null : current));
    window.requestAnimationFrame(() => {
      if (restoreFocus && !focusOwner.isConnected && document.activeElement === document.body)
        standaloneComposerRef.current?.focus();
    });
  };
  const loadOlder = async (focusOwner: HTMLButtonElement) => {
    const page = await conversation?.loadOlder();
    if (!page) return;
    if (page.next_cursor === null && document.activeElement === focusOwner)
      ctrl.answerAreaRef.current?.focus();
    setComposer((current) => reconcileCanonicalSubmission(current, page));
  };
  useEffect(() => {
    if (visiblePages !== null)
      setComposer((current) => visiblePages.reduce(reconcileCanonicalSubmission, current));
  }, [visiblePages, setComposer]);
  const conversationCopy = useConversationCopy(actions, currentView?.action?.action_id ?? null);
  // A reply to an unanswered offer goes the way the TODO list sends it: it accepts the offer, with
  // the reply as what to do next, and so continues the work it began.
  const repliesToOffer =
    state.interactionContract === 'action_offer' &&
    state.reactionState === null &&
    Boolean(state.suggestionId) &&
    Boolean(state.suggestionText);
  const showBusyIndicator =
    approvalUiState === 'hidden' &&
    (lifecycle
      ? lifecycle.status === 'processing'
      : state.requestState === 'requesting' ||
        state.requestState === 'accepted_pending_start' ||
        actionStatus === 'processing');
  const showThinking =
    showBusyIndicator &&
    !latestRunOutcomeShown &&
    !currentRunLines.some((line) => line.kind === 'tool');
  const stopProcessId = actionStopTarget(lifecycle, canonicalPage, state.currentProcessId);
  const { stopShown, stopState, stop } = useActionStop({
    actionId: conversationActionId,
    stopTarget: stopProcessId,
    running: approvalUiState === 'hidden' && actionStatus === 'processing',
  });
  // 提案オーバーレイから新規会話を始められるのは、開始経路を持たないコメントのみの提案か
  // 見送った提案で、まだアクションも要求も存在しないときだけ。どちらも execute_action では
  // 始まらないため、提案を最初のアシスタント発言とする新規会話として開始する。
  // アクションが既にある場合（採用直後の accepted_pending_start / processing / 終了直後で
  // 会話ページがまだ届いていない間を含む）は入力欄を出さない。別アクションを作ってしまうため、
  // ページが届いてから既存会話への追記として送る。
  const canStartConversation =
    composer.initialActionId === null &&
    visiblePages === null &&
    repliesToSuggestion &&
    Boolean(state.suggestionId) &&
    state.isSuggestionStreamFinished &&
    state.currentActionId === null &&
    state.requestState === 'idle';
  const canCompose = Boolean(
    actions &&
    composer.submission === null &&
    ((visiblePages !== null && canonicalPage !== null) || canStartConversation)
  );
  // 入力欄の主ボタンが今どの操作なのか。書きかけがあれば送信、なければ動いている
  // ものを止めるか、直前に止めたものを再開する。
  const composerAction: 'send' | 'stop' | 'resume' = hasWords
    ? 'send'
    : stopShown
      ? 'stop'
      : !lifecycle && canonicalPage?.action.resumable === true
        ? 'resume'
        : 'send';
  const awaitsBoundConversation =
    conversationActionId !== null && canonicalPage === null && composer.submission === null;
  // An Action's window is shown once its conversation is laid out, not as a bare header first.
  useEffect(() => setContentReady(!awaitsBoundConversation));
  useEffect(() => {
    if (composer.submission?.state === 'submitting' && document.activeElement === document.body) {
      restoreComposerFocusRef.current = true;
    }
    if (!restoreComposerFocusRef.current) return;
    if (document.activeElement !== document.body) {
      if (submissionControlRef.current?.contains(document.activeElement)) return;
      restoreComposerFocusRef.current = false;
      return;
    }
    const target =
      composer.failureKind === 'action_conflict'
        ? standaloneComposerRef.current
        : composer.submission
          ? submissionControlRef.current
          : standaloneComposerRef.current;
    if (!target) return;
    target.focus();
    restoreComposerFocusRef.current = false;
  }, [
    canCompose,
    composer.failureKind,
    composer.refreshState,
    composer.submission,
    restoreComposerFocusRef,
    ctrl.answerAreaRef,
  ]);
  const conversationContent =
    toolOutputLoader &&
    !operationalError &&
    (currentView || awaitsBoundConversation || failureFallbackText) ? (
      <>
        {currentView?.action && (currentView.nextCursor !== null || olderPageState === 'failed') ? (
          <button
            className="action-conversation__disclosure"
            type="button"
            aria-disabled={olderPageState === 'loading'}
            aria-live={olderPageState === 'failed' ? 'assertive' : undefined}
            onClick={(event) => {
              if (olderPageState === 'loading') return;
              void loadOlder(event.currentTarget);
            }}
          >
            {t(`overlay.conversation.${olderPageState}`)}
          </button>
        ) : null}
        {currentView ? (
          <ActionConversationView
            view={currentView}
            lifecycle={lifecycle}
            toolOutputLoader={toolOutputLoader}
          />
        ) : null}
        {completionEventId ? (
          // Keep the 1px marker inside the result, including scrollIntoView's pixel rounding.
          <div
            ref={completionEndRef}
            aria-hidden="true"
            style={{ height: 1, position: 'relative', top: -2 }}
          />
        ) : null}
        {completionReadFailed ? (
          <p role="alert">{t('history.failedToMarkCompletionViewed')}</p>
        ) : null}
        {failureFallbackText ? (
          <section className="action-conversation__outcome" role="status">
            <p>{failureFallbackText}</p>
          </section>
        ) : null}
        {awaitsBoundConversation || (lifecycle && lifecycle.status !== 'processing') ? (
          <button
            className="action-conversation__retry"
            type="button"
            aria-disabled={boundPageState === 'loading'}
            aria-live={boundPageState === 'failed' ? 'assertive' : undefined}
            onClick={(event) => void loadBoundConversation(event.currentTarget)}
          >
            {t(`overlay.composer.refresh.${boundPageState}`)}
          </button>
        ) : null}
      </>
    ) : null;
  const submissionControls = composer.submission ? (
    <ComposerSubmissionStatus
      composer={composer}
      controlRef={submissionControlRef}
      onRetry={retrySubmission}
      onRefresh={(button) => void refreshSubmission(button)}
      onStop={stopShown ? stop : undefined}
      stopState={stopState}
    />
  ) : null;
  const canSend =
    !composer.submission &&
    hasWords &&
    composer.attachmentsInFlight === 0 &&
    (!repliesToOffer || (!state.decisionLocked && !supplementInvalid));
  const sendDraft = () => {
    if (!canSend) return;
    if (repliesToOffer) {
      ctrl.onAccept({
        supplement,
        supplementProjectRefs: supplementRefs.project_refs,
        supplementWorkRefs: supplementRefs.work_refs,
        images,
        files,
      });
      return;
    }
    submitDraft(
      visiblePages,
      canStartConversation,
      stopProcessId,
      state.lastSequence,
      entryMode === 'overlay' && repliesToSuggestion ? state.suggestionId : null
    );
  };
  const composerContent =
    toolOutputLoader &&
    (!operationalError || composer.submission) &&
    (canCompose || repliesToOffer || composer.submission) ? (
      <OverlayComposer
        placeholder={entryMode === 'overlay' ? t('overlay.composer.replyPlaceholder') : undefined}
        draft={composer.draft}
        mentions={composer.mentions}
        quoting={{ ...quoting, sourceRef: ctrl.contentInnerRef }}
        submissionControls={submissionControls}
        retryAcceptance={repliesToOffer && ctrl.acceptFailed}
        attachments={composer.attachments}
        attachmentFailure={composer.attachmentFailure}
        validationFailed={repliesToOffer ? supplementInvalid : composer.validationFailed}
        canAttach={canAttach}
        action={composerAction}
        canSend={canSend}
        resumeFailed={composer.resume?.state === 'failed'}
        stopState={stopState}
        sendSuperseded={composer.failureKind === 'superseded'}
        canResume={composer.resume === null || composer.resume.state === 'failed'}
        textareaRef={standaloneComposerRef}
        onAddProject={() => window.electron?.agentOverlay?.openWorkspaceSettings?.()}
        onDraftChange={changeDraft}
        onAttachFiles={(files) => void attachFiles(files)}
        onRemoveAttachment={removeAttachment}
        onSubmit={sendDraft}
        onStop={stop}
        onResume={() => requestResume(visiblePages)}
      />
    ) : toolOutputLoader && !operationalError && stopShown ? (
      <ComposerSubmissionRow>
        <ComposerStopButton onStop={stop} stopping={stopState === 'stopping'} />
      </ComposerSubmissionRow>
    ) : null;

  return (
    <AgentOverlayShell
      isVisible={entryMode === 'standalone' || state.isOverlayVisible}
      isContentVisible={entryMode === 'standalone' || state.isOverlayVisible}
      isExpanded={state.historyExpandOverride ?? state.isExpanded}
      content={state.content}
      {...suggestionDisplay}
      actionText={operationalError}
      conversationContent={conversationContent}
      composer={
        todoCard !== null ? (
          <SuggestionTodoActions
            key={todoCard.todoId}
            todoId={todoCard.todoId}
            deletable={!added}
            onViewDetails={() =>
              ctrl.openTask(
                added
                  ? { kind: 'todo', id: todoCard.todoId }
                  : { kind: 'suggestion', id: todoCard.suggestionId }
              )
            }
            onDeleted={ctrl.onClose}
          />
        ) : repliesToOffer && ctrl.acceptFailed ? (
          <>
            <p role="alert">{t('overlay.replyFailed')}</p>
            {composerContent}
          </>
        ) : (
          composerContent
        )
      }
      isActionStreamFinished={state.isActionStreamFinished}
      approvalUiState={approvalUiState}
      approvalBlockers={approvalBlockers}
      userBrowserWaits={
        userBrowserWaits?.actionId === conversationActionId
          ? userBrowserWaits.userBrowserWaits
          : undefined
      }
      isSubmittingApproval={approval.isSubmittingApproval}
      approvalErrorMessage={approval.approvalErrorMessage}
      showBusyIndicator={showBusyIndicator}
      showThinking={showThinking}
      onToggleExpand={todoCard === null ? ctrl.onToggleExpand : undefined}
      onClose={ctrl.onClose}
      onDecideApproval={
        approvalUiState === 'approval_pending'
          ? (decision, blocker) => void approval.submitApprovalDecision(decision, blocker)
          : undefined
      }
      onOpenWorkspaceSettings={window.electron?.agentOverlay?.openWorkspaceSettings}
      actionId={currentView?.action?.action_id ?? null}
      suggestionId={state.suggestionId}
      onOpenInMainWindow={todoCard === null ? ctrl.openTask : undefined}
      openTaskFailed={ctrl.openTaskFailed}
      conversationCopy={conversationCopy}
      onHeaderPointerDown={headerDrag.onHeaderPointerDown}
      onHeaderPointerMove={headerDrag.onHeaderPointerMove}
      onHeaderPointerUp={headerDrag.onHeaderPointerUp}
      onHeaderPointerCancel={headerDrag.onHeaderPointerCancel}
      headerRef={ctrl.headerRef}
      scrollableRef={ctrl.scrollableContentRef}
      contentInnerRef={ctrl.contentInnerRef}
      answerAreaRef={ctrl.answerAreaRef}
      composerRef={ctrl.composerRef}
      containerRef={ctrl.containerRef}
    />
  );
};
export default AgentOverlay;
