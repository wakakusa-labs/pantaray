import { useEffect, useRef } from 'react';
import type { PointerEvent, ReactNode, RefObject } from 'react';
import overlayBackground from '@/assets/images/agentoverlay_back.png';
import { useI18n } from '@/context/useI18n';
import type { MessageKey } from '@/i18n/types';
import { OpenWorkContext } from '@/components/action-conversation/sentMessageRefs';
import { UserBrowserWaitLine } from '@/components/action-conversation/UserBrowserWaitLine';
import type { WorkKey } from '@/components/chat/chatTimeline';
import { splitWorkKey } from '@/history/historySelection';
import { useCopyWorkLink } from '@/history/useCopyWorkLink';
import type { WorkRefKind } from '@/history/workRefLink';
import type { OverlayOpenTaskRequest } from '../../../electron/src/ipc/schemas/overlay';
import { TodoPlace } from '@/components/todo/TodoPlace';
import type { TodoPlaceName } from '@/todos/groupTodosByProject';
import type { SuggestionTodoView } from '../../../electron/src/orchestration/eventContracts';
import { PopupContainer } from './OverlayBackground';
import { COLORS } from './Styled';
import HeaderRow, { HeaderButtonGroup } from './HeaderBar';
import { ApprovalPanel as ApprovalPanelView } from './ApprovalPanel';
import type { ApprovalDecision } from './approvalDisplayModel';
import {
  ContentFade,
  ScrollableContent,
  ContentInner,
  ContentWrapper,
  NotificationContent,
  AnswerArea,
  ComposerDock,
} from './ContentLayout';
import { MarkdownBlock } from './MarkdownRenderer';
import { DismissalReason } from './DismissalReason';
import { SuggestionArtifactChips } from './SuggestionArtifactChips';
import { SuggestionRating } from './SuggestionRating';
import { useRatingBoxOpen } from './useRatingBoxOpen';
import { HeaderIconButton } from './IconButton';
import {
  Check,
  ChevronDown,
  ChevronUp,
  CircleAlert,
  Clipboard,
  Maximize2,
  Minus,
} from 'lucide-react';
import styled, { keyframes } from 'styled-components';
import type {
  ActionApprovalBlocker,
  ActionUserBrowserWait,
} from '../../../electron/src/actions/actionLiveCore';
import { useCollapsedFocusBoundary } from './useCollapsedFocusBoundary';
import type { ClipboardCopyStatus } from './useClipboardCopy';

const SuggestionDecisionStatus = styled.span`
  display: flex;
  width: fit-content;
  align-items: center;
  gap: var(--space-xs);
  margin-top: var(--space-xs);
  margin-left: auto;
  color: var(--text-secondary);
  font-size: var(--text-meta-size);
`;

/** The suggestion's TODO, named above its text; how it stands follows, small and quiet. */
const TodoHeading = styled.div`
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: var(--space-sm);
  margin-bottom: var(--space-sm);

  h1 {
    margin: 0;
    color: ${COLORS.text};
    font-size: 15px;
    font-weight: var(--weight-semibold);
    line-height: 1.4;
    overflow-wrap: anywhere;
  }
`;

/** Its own line under the TODO, quiet as the list's organization names are. */
const TodoPlaceLine = styled(TodoPlace)`
  flex-basis: 100%;
  margin: 0;
  color: var(--fog-text-3);
  font-size: var(--text-meta-size);
  overflow-wrap: anywhere;
`;

const TodoState = styled.span<{ $waiting: boolean }>`
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-secondary);
  font-size: var(--text-meta-size);
  white-space: nowrap;

  /* Waiting on the user's reply: the one state that asks for something. */
  &::before {
    content: '';
    display: ${(props) => (props.$waiting ? 'block' : 'none')};
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: currentColor;
  }
`;

// A TODO handed over to the user has nothing to say, like an ordinary one.
const TODO_STATE_LABEL = {
  waiting: 'todo.state.waiting',
  partial: 'todo.state.partial',
  done: 'todo.state.done',
  handed_over: null,
} as const satisfies Record<NonNullable<SuggestionTodoView['state']>, MessageKey | null>;

const SCROLL_INDICATOR_HIDE_DELAY_MS = 700;

const VisuallyHidden = styled.span`
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
`;

/**
 * Pending approvals sit above the composer, outside the scrolling conversation: the
 * run is stopped at the newest line, so that is where the user is looking. A long
 * command scrolls inside the dock instead of pushing the conversation away.
 */
const ApprovalDock = styled.div`
  display: grid;
  gap: var(--space-sm);
  max-height: 45vh;
  margin-bottom: var(--space-sm);
  overflow-y: auto;
`;

const thinkingPulse = keyframes`
  0%, 100% { opacity: 0.55; }
  50% { opacity: 1; }
`;

/**
 * 依頼の直後、その実行の最初のツールが出るまでだけ会話の末尾に出す。履歴には残さない。
 * ツールは一瞬で終わり、以降は作業の件数が進みを示すので、ツールの合間には出さない。
 * 実行中であることはヘッダーと会話がすでに読み上げるので、画面にだけ出す。
 */
const ThinkingLine = styled.p`
  margin: var(--space-md) 0 0;
  color: var(--text-secondary);
  animation: ${thinkingPulse} 1.6s ease-in-out infinite;

  &:first-child {
    margin-top: 0;
  }

  @media (prefers-reduced-motion: reduce) {
    animation: none;
  }
`;

type AgentOverlayShellProps = {
  isVisible: boolean;
  isContentVisible: boolean;
  isExpanded: boolean;
  content: string | null;
  suggestionText: string;
  isSuggestionStreamFinished: boolean;
  isSuggestionAccepted?: boolean;
  /** The TODO the suggestion became; `state` is null while it is not shown. */
  todo?: SuggestionTodoView | null;
  /** Where that TODO sits, named under it; null until the workspace is read. */
  todoPlace?: TodoPlaceName | null;
  /** A dismissed offer, with the reason the user gave, if any. */
  dismissal?: { reason: string | null } | null;
  /** The suggestion's files, until an Action takes the suggestion over. */
  artifacts?: readonly string[];
  actionText: string;
  conversationContent?: ReactNode;
  /** パネル下端に固定する入力欄。会話履歴と一緒にはスクロールしない。 */
  composer?: ReactNode;
  isActionStreamFinished: boolean;
  approvalUiState: 'hidden' | 'approval_pending';
  approvalBlockers?: readonly ActionApprovalBlocker[];
  /** What the run waits on the user for in their browsers. */
  userBrowserWaits?: readonly ActionUserBrowserWait[];
  isSubmittingApproval?: boolean;
  approvalErrorMessage?: string | null;
  /**
   * Only announces that the Action is running; on screen the conversation's shimmer and
   * the thinking line show it.
   */
  showBusyIndicator: boolean;
  showThinking?: boolean;
  /** The Action shown; null until one exists. */
  actionId?: string | null;
  /** The suggestion shown, whose link is copied until an Action takes its place. */
  suggestionId?: string | null;
  /**
   * Moves the Action, or the suggestion until an Action takes it up, to the main window, which
   * then closes this panel.
   */
  onOpenInMainWindow?: (work: OverlayOpenTaskRequest) => void;
  /** The main window could not be shown with this panel's task. */
  openTaskFailed?: boolean;
  fadeDurationMs?: number;
  onToggleExpand?: () => void;
  onClose?: () => void;
  onDecideApproval?: (decision: ApprovalDecision, blocker: ActionApprovalBlocker) => void;
  onOpenWorkspaceSettings?: () => void;
  /** Present while a conversation is shown; copies the whole conversation. */
  conversationCopy?: Readonly<{ status: ClipboardCopyStatus; copy: () => void }>;
  onHeaderPointerDown?: (event: PointerEvent<HTMLDivElement>) => void;
  onHeaderPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
  onHeaderPointerUp?: (event: PointerEvent<HTMLDivElement>) => void;
  onHeaderPointerCancel?: (event: PointerEvent<HTMLDivElement>) => void;
  headerRef?: RefObject<HTMLDivElement>;
  scrollableRef?: RefObject<HTMLDivElement>;
  contentInnerRef?: RefObject<HTMLDivElement>;
  answerAreaRef?: RefObject<HTMLDivElement>;
  composerRef?: RefObject<HTMLDivElement>;
  containerRef?: RefObject<HTMLDivElement>;
};

function CopyLinkButton({
  visible,
  kind,
  id,
}: {
  visible: boolean;
  kind: WorkRefKind;
  id: string;
}) {
  const link = useCopyWorkLink(kind, id);
  return (
    <>
      <HeaderIconButton
        $visible={visible}
        onClick={link.copy}
        aria-label={link.label}
        data-tooltip={link.title}
      >
        <link.Icon strokeWidth={1.75} />
      </HeaderIconButton>
      {link.failed ? <VisuallyHidden role="alert">{link.failed}</VisuallyHidden> : null}
    </>
  );
}

/** Electron通知とWebモーダルで共有するAgentOverlayの表示・操作シェル。 */
const AgentOverlayShell = ({
  isVisible,
  isContentVisible,
  isExpanded,
  content,
  suggestionText,
  isSuggestionStreamFinished,
  isSuggestionAccepted = false,
  todo = null,
  todoPlace = null,
  dismissal = null,
  artifacts = [],
  actionText,
  conversationContent = null,
  composer = null,
  isActionStreamFinished,
  approvalUiState,
  approvalBlockers = [],
  userBrowserWaits = [],
  isSubmittingApproval = false,
  approvalErrorMessage = null,
  showBusyIndicator,
  showThinking = false,
  actionId = null,
  suggestionId = null,
  onOpenInMainWindow,
  openTaskFailed = false,
  fadeDurationMs = 600,
  onToggleExpand,
  onClose,
  onDecideApproval,
  onOpenWorkspaceSettings,
  conversationCopy,
  onHeaderPointerDown,
  onHeaderPointerMove,
  onHeaderPointerUp,
  onHeaderPointerCancel,
  headerRef,
  scrollableRef,
  contentInnerRef,
  answerAreaRef,
  composerRef,
  containerRef,
}: AgentOverlayShellProps) => {
  const internalScrollableRef = useRef<HTMLDivElement>(null);
  const resolvedScrollableRef = scrollableRef ?? internalScrollableRef;
  const expandButtonRef = useRef<HTMLButtonElement>(null);
  useCollapsedFocusBoundary(resolvedScrollableRef, !isExpanded, expandButtonRef);
  const { t, language } = useI18n();
  const todoStateLabel = todo?.state ? TODO_STATE_LABEL[todo.state] : null;
  // The work this panel stands for: its Action, or the suggestion until one exists.
  const work: { kind: WorkRefKind; id: string } | null =
    actionId !== null
      ? { kind: 'action', id: actionId }
      : suggestionId !== null
        ? { kind: 'suggestion', id: suggestionId }
        : null;
  const openWork = onOpenInMainWindow
    ? (key: WorkKey) => onOpenInMainWindow(splitWorkKey(key))
    : null;
  const showApprovalPanel = approvalUiState === 'approval_pending' && approvalBlockers.length > 0;
  const [ratingBoxOpen, showRatingBox] = useRatingBoxOpen(() =>
    composerRef?.current?.querySelector('textarea')
  );
  const copyConversationFailed =
    conversationCopy?.status === 'failed' ? t('overlay.copyConversationFailed') : null;
  const suppressNextCloseClickRef = useRef(false);
  const scrollIndicatorHideTimeoutRef = useRef<number | null>(null);
  const handleCloseMouseDown = (event: React.MouseEvent<HTMLButtonElement>) => {
    if (!onClose) return;
    suppressNextCloseClickRef.current = true;
    event.preventDefault();
    event.stopPropagation();
    onClose();
  };
  const handleCloseClick = (event: React.MouseEvent<HTMLButtonElement>) => {
    if (!onClose) return;
    // Mouse path is handled on mousedown so the overlay can hide before macOS/Electron
    // reassigns key window focus. Keep keyboard activation via click when no preceding
    // mousedown was observed.
    if (suppressNextCloseClickRef.current) {
      suppressNextCloseClickRef.current = false;
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    onClose();
  };

  useEffect(() => {
    return () => {
      if (scrollIndicatorHideTimeoutRef.current !== null) {
        window.clearTimeout(scrollIndicatorHideTimeoutRef.current);
      }
    };
  }, []);

  const handleScrollableContentScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const target = event.currentTarget;
    target.dataset.scrolling = 'true';

    if (scrollIndicatorHideTimeoutRef.current !== null) {
      window.clearTimeout(scrollIndicatorHideTimeoutRef.current);
    }

    scrollIndicatorHideTimeoutRef.current = window.setTimeout(() => {
      delete target.dataset.scrolling;
      scrollIndicatorHideTimeoutRef.current = null;
    }, SCROLL_INDICATOR_HIDE_DELAY_MS);
  };

  return (
    <PopupContainer
      ref={containerRef}
      $bg={overlayBackground}
      $isVisible={isVisible}
      $fadeMs={fadeDurationMs}
      data-overlay-panel="true"
    >
      <HeaderRow
        ref={headerRef}
        onPointerDown={onHeaderPointerDown}
        onPointerMove={onHeaderPointerMove}
        onPointerUp={onHeaderPointerUp}
        onPointerCancel={onHeaderPointerCancel}
      >
        {showBusyIndicator && (
          <VisuallyHidden role="status">{t('overlay.actioning')}</VisuallyHidden>
        )}
        <HeaderButtonGroup>
          {work !== null ? (
            <CopyLinkButton visible={isVisible} kind={work.kind} id={work.id} />
          ) : null}
          {work !== null && onOpenInMainWindow && (
            <HeaderIconButton
              $visible={isVisible}
              onClick={() => onOpenInMainWindow(work)}
              aria-label={t('overlay.openInMainWindow')}
              data-tooltip={t('overlay.openInMainWindow')}
            >
              {/* The pair of the main window's PictureInPicture2, which opens a task here. */}
              <Maximize2 strokeWidth={1.75} aria-hidden />
            </HeaderIconButton>
          )}
          {conversationCopy && (
            <>
              <HeaderIconButton
                $visible={isVisible}
                onClick={conversationCopy.copy}
                aria-label={t('overlay.copyConversation')}
                data-tooltip={copyConversationFailed ?? t('overlay.copyConversation')}
              >
                {conversationCopy.status === 'copied' ? (
                  <Check strokeWidth={1.75} />
                ) : conversationCopy.status === 'failed' ? (
                  <CircleAlert strokeWidth={1.75} />
                ) : (
                  <Clipboard strokeWidth={1.75} />
                )}
              </HeaderIconButton>
              {copyConversationFailed ? (
                <VisuallyHidden role="alert">{copyConversationFailed}</VisuallyHidden>
              ) : null}
            </>
          )}
          {onToggleExpand && (
            <HeaderIconButton
              ref={expandButtonRef}
              $visible={isVisible}
              onClick={onToggleExpand}
              aria-label={isExpanded ? t('overlay.collapse') : t('overlay.expand')}
              data-tooltip={isExpanded ? t('overlay.collapse') : t('overlay.expand')}
            >
              {isExpanded ? <ChevronUp strokeWidth={1.75} /> : <ChevronDown strokeWidth={1.75} />}
            </HeaderIconButton>
          )}
          {onClose && (
            <HeaderIconButton
              $visible={isVisible}
              onMouseDown={handleCloseMouseDown}
              onClick={handleCloseClick}
              aria-label={t('overlay.hideNotification')}
              data-tooltip={t('overlay.hideNotification')}
            >
              <Minus strokeWidth={1.75} />
            </HeaderIconButton>
          )}
        </HeaderButtonGroup>
      </HeaderRow>

      <ContentFade $visible={isContentVisible}>
        <ScrollableContent
          ref={resolvedScrollableRef}
          $collapsed={!isExpanded}
          onScroll={handleScrollableContentScroll}
          data-overlay-scroll="true"
        >
          <ContentInner ref={contentInnerRef}>
            {todo ? (
              <TodoHeading>
                <h1>{todo.text}</h1>
                {todoStateLabel ? (
                  <TodoState $waiting={todo.state === 'waiting'}>{t(todoStateLabel)}</TodoState>
                ) : null}
                {todoPlace ? <TodoPlaceLine place={todoPlace} /> : null}
              </TodoHeading>
            ) : null}
            {typeof content === 'string' && content.trim().length > 0 ? (
              <ContentWrapper>
                <NotificationContent>
                  <MarkdownBlock text={content} isStreamFinished={true} />
                </NotificationContent>
              </ContentWrapper>
            ) : null}

            {suggestionText && (
              <ContentWrapper>
                <NotificationContent>
                  <MarkdownBlock
                    text={suggestionText}
                    isStreamFinished={isSuggestionStreamFinished}
                  />
                  {suggestionId !== null && isSuggestionStreamFinished ? (
                    <SuggestionRating suggestionId={suggestionId} onBoxOpenChange={showRatingBox} />
                  ) : null}
                  {suggestionId !== null && onOpenInMainWindow && artifacts.length > 0 ? (
                    <SuggestionArtifactChips
                      suggestionId={suggestionId}
                      artifacts={artifacts}
                      onOpenInMainWindow={onOpenInMainWindow}
                    />
                  ) : null}
                  {isSuggestionAccepted ? (
                    <SuggestionDecisionStatus>
                      <Check size={14} aria-hidden="true" />
                      {t('overlay.suggestionAccepted')}
                    </SuggestionDecisionStatus>
                  ) : null}
                  {dismissal ? (
                    <>
                      {dismissal.reason !== null ? (
                        <DismissalReason reason={dismissal.reason} />
                      ) : null}
                      <SuggestionDecisionStatus>
                        {t('overlay.suggestionDismissed')}
                      </SuggestionDecisionStatus>
                    </>
                  ) : null}
                </NotificationContent>
              </ContentWrapper>
            )}

            {(conversationContent || actionText || showThinking) && (
              <ContentWrapper>
                <AnswerArea ref={answerAreaRef} tabIndex={-1}>
                  {/* A task or suggestion named in a sent message opens in the main window, as
                      Open in main window does. */}
                  <OpenWorkContext.Provider value={openWork}>
                    {conversationContent ??
                      (actionText ? (
                        <MarkdownBlock
                          text={actionText}
                          isStreamFinished={isActionStreamFinished}
                        />
                      ) : null)}
                  </OpenWorkContext.Provider>
                  {showThinking ? (
                    <ThinkingLine aria-hidden>{t('overlay.thinking')}</ThinkingLine>
                  ) : null}
                </AnswerArea>
              </ContentWrapper>
            )}
          </ContentInner>
        </ScrollableContent>
      </ContentFade>

      <ComposerDock ref={composerRef}>
        <UserBrowserWaitLine waits={userBrowserWaits} />
        {showApprovalPanel ? (
          <ApprovalDock>
            {approvalBlockers.map((blocker) => (
              <ApprovalPanelView
                key={`${blocker.approvalSessionId}:${blocker.toolRequestId}`}
                approvalPanel={blocker}
                approvalErrorMessage={approvalErrorMessage}
                isSubmittingApproval={isSubmittingApproval}
                onDecide={
                  onDecideApproval ? (decision) => onDecideApproval(decision, blocker) : undefined
                }
                onOpenWorkspaceSettings={onOpenWorkspaceSettings}
                t={t}
                language={language}
              />
            ))}
          </ApprovalDock>
        ) : null}
        {openTaskFailed ? (
          <p role="alert">
            {t(
              work?.kind === 'suggestion'
                ? 'overlay.openSuggestionFailed'
                : 'overlay.openTaskFailed'
            )}
          </p>
        ) : null}
        {/* The suggestion's reason box is the only input while it is open. */}
        {ratingBoxOpen ? null : composer}
      </ComposerDock>
    </PopupContainer>
  );
};

export default AgentOverlayShell;
