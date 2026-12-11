import { ReadyAdoptedFile } from './ReadyAdoptedFile';
import type { ActionCommentaryFileRequest } from '../../../electron/src/ipc/schemas/actionFiles';
import {
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react';

import { OpenWorkContext } from '@/components/action-conversation/sentMessageRefs';
import { OverlayComposer } from '@/components/agent-overlay/OverlayComposer';
import { useRatingBoxOpen } from '@/components/agent-overlay/useRatingBoxOpen';
import { useSchedules } from '@/components/schedules/useSchedules';
import { SuggestionTaskPane } from '@/components/task/SuggestionTaskPane';
import { TaskTitle } from '@/components/task/TaskTitle';
import { TaskWorkspace } from '@/components/task/TaskWorkspace';
import type { TaskPreview } from '@/components/task/taskFiles';
import { useI18n } from '@/context/useI18n';
import type { WorkspaceSettings } from '@/pages/settings/components/workspaceSettingsModel';
import { todoPlaceName, type TodoPlaceName } from '@/todos/groupTodosByProject';

import type { TodoView } from '../../../electron/src/todos/todoContracts';
import { AddedSuggestion } from './AddedSuggestion';
import { AutoCompletionComment } from './AutoCompletionComment';
import { DeletionRequestMessage } from './DeletionRequestMessage';

/**
 * A TODO's conversation in the list's place: its Action, its suggestion while no Action answers it
 * yet, or a short note while it has neither. The suggestions added to it because they continue its
 * work are Pantaray's messages in it, among the Action's turns by when they came, after its
 * suggestion, or alone with a composer whose reply opens the conversation. Pantaray's comment on a
 * TODO it marked done, then its pending question whether to delete the TODO, end the conversation,
 * whichever it is. The conversation itself is the task panes' to hold; the page's control (close)
 * sits at the end of whichever header it has.
 */
export function TodoConversationPane({
  todo,
  settings,
  pending,
  conversationFailure,
  onAnswerDeletion,
  onUndoCompletion,
  onReply,
  onAddProject,
  onPreviewOpenChange,
  requestedFile,
  requestedCommentaryFile,
  handedPreview,
  pageControls,
}: {
  todo: TodoView;
  /** The workspace the TODO's place is named from, under the conversation's title; null until read. */
  settings: WorkspaceSettings | null;
  /** A write on the TODO is waiting for its answer; the request's buttons wait with it. */
  pending: boolean;
  /** Why the last answer made in the conversation failed, told under what was answered. */
  conversationFailure: ReactNode;
  onAnswerDeletion: (requestId: string, answer: 'approve' | 'keep') => void;
  /** Marks the TODO not done, from Pantaray's comment. */
  onUndoCompletion: () => void;
  /** Opens the conversation of a TODO nothing has started with the reply; whether it did. */
  onReply: (content: string) => Promise<boolean>;
  onAddProject: () => void;
  /** Whether a file or page is open beside the conversation. */
  onPreviewOpenChange: (open: boolean) => void;
  /** One of its suggestion's files to preview, asked for by an Overlay chip. */
  requestedFile: string | null;
  requestedCommentaryFile?: ActionCommentaryFileRequest | null;
  /** The file a suggestion had open, handed to the Action that took its place. */
  handedPreview: { actionId: string; preview: TaskPreview } | null;
  pageControls: ReactNode;
}) {
  const request = todo.deletion_request;
  const completion = todo.auto_completion;
  // A failed answer is told under what was answered, the request when there is one.
  return (
    <>
      <Conversation
        todo={todo}
        end={
          completion || request ? (
            <>
              {completion ? (
                <AutoCompletionComment
                  todoId={todo.todo_id}
                  completion={completion}
                  pending={pending}
                  failure={request ? null : conversationFailure}
                  onUndo={onUndoCompletion}
                />
              ) : null}
              {request ? (
                <DeletionRequestMessage
                  reason={request.reason}
                  pending={pending}
                  failure={conversationFailure}
                  onAnswer={(answer) => onAnswerDeletion(request.request_id, answer)}
                />
              ) : null}
            </>
          ) : null
        }
        place={settings && todoPlaceName(settings, todo)}
        pending={pending}
        onReply={onReply}
        onAddProject={onAddProject}
        onPreviewOpenChange={onPreviewOpenChange}
        requestedFile={requestedFile}
        requestedCommentaryFile={requestedCommentaryFile}
        handedPreview={handedPreview}
        pageControls={pageControls}
      />
      {completion || request ? null : conversationFailure}
    </>
  );
}

function Conversation({
  todo,
  end,
  place,
  pending,
  onReply,
  onAddProject,
  onPreviewOpenChange,
  requestedFile,
  requestedCommentaryFile,
  handedPreview,
  pageControls,
}: {
  todo: TodoView;
  /** What ends the conversation: Pantaray's comment, when it has one. */
  end: ReactNode;
  place: TodoPlaceName | null;
  pending: boolean;
  onReply: (content: string) => Promise<boolean>;
  onAddProject: () => void;
  onPreviewOpenChange: (open: boolean) => void;
  requestedFile: string | null;
  requestedCommentaryFile?: ActionCommentaryFileRequest | null;
  handedPreview: { actionId: string; preview: TaskPreview } | null;
  pageControls: ReactNode;
}) {
  const added = todo.appended.map((entry, index) => ({
    beforeMessageId: entry.handed_message_id,
    key: entry.suggestion_id,
    node: <AddedSuggestion added={entry} latest={index === todo.appended.length - 1} />,
  }));
  // An accepted suggestion's Action shows at once; the list names it once it is read again.
  const [started, setStarted] = useState<{ actionId: string; preview: TaskPreview | null } | null>(
    null
  );
  const { conversation } = todo;
  const actionId =
    conversation.kind === 'action' ? conversation.action_id : (started?.actionId ?? null);
  if (actionId !== null)
    return (
      <TaskWorkspace
        key={actionId}
        actionId={actionId}
        title={todo.text}
        place={place}
        initialPreview={
          started?.actionId === actionId
            ? started.preview
            : handedPreview?.actionId === actionId
              ? handedPreview.preview
              : null
        }
        onAddProject={onAddProject}
        onPreviewOpenChange={onPreviewOpenChange}
        requestedCommentaryFile={requestedCommentaryFile}
        pageControls={pageControls}
        conversationStart={
          todo.origin.kind === 'hook' ? (
            <HookStartLine askedIn={todo.origin.origin_action_id} />
          ) : null
        }
        interludes={added}
        conversationEnd={
          <>
            {todo.origin.kind === 'written' ? (
              <ReadyAdoptedFile key={todo.todo_id} todoId={todo.todo_id} />
            ) : null}
            {end}
          </>
        }
      />
    );
  if (conversation.kind === 'suggestion')
    return (
      <SuggestionTaskPane
        key={conversation.suggestion_id}
        suggestionId={conversation.suggestion_id}
        title={todo.text}
        place={place}
        requestedFile={requestedFile}
        onStarted={(id, preview) => setStarted({ actionId: id, preview })}
        onAddProject={onAddProject}
        onPreviewOpenChange={onPreviewOpenChange}
        pageControls={pageControls}
        todoId={todo.todo_id}
        conversationEnd={
          <>
            {added.map(({ key, node }) => (
              <div key={key}>{node}</div>
            ))}
            {end}
          </>
        }
      />
    );
  return (
    <UnstartedConversation
      todo={todo}
      end={end}
      place={place}
      pending={pending}
      onReply={onReply}
      onAddProject={onAddProject}
      pageControls={pageControls}
    />
  );
}

/**
 * A TODO nothing has started: what Pantaray added to it, or a note, and the reply that opens its
 * conversation. While an added suggestion's reason box is open, the reply field is hidden with its
 * draft kept, as under a suggestion elsewhere.
 */
function UnstartedConversation({
  todo,
  end,
  place,
  pending,
  onReply,
  onAddProject,
  pageControls,
}: {
  todo: TodoView;
  end: ReactNode;
  place: TodoPlaceName | null;
  pending: boolean;
  onReply: (content: string) => Promise<boolean>;
  onAddProject: () => void;
  pageControls: ReactNode;
}) {
  const { t } = useI18n();
  const titleId = useId();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [, setBoxOpen] = useRatingBoxOpen(() => textareaRef.current);
  const [openBoxes, setOpenBoxes] = useState<ReadonlySet<string>>(new Set());
  useEffect(() => setBoxOpen(openBoxes.size > 0), [openBoxes, setBoxOpen]);
  const boxChange = (suggestionId: string) => (open: boolean) =>
    setOpenBoxes((current) => {
      const next = new Set(current);
      if (open) next.add(suggestionId);
      else next.delete(suggestionId);
      return next;
    });
  const { appended } = todo;
  return (
    <section className="todo-conversation-none" aria-labelledby={titleId}>
      <header className="action-task__header">
        <TaskTitle id={titleId} title={todo.text} place={place} />
        <div className="action-task__header-actions">{pageControls}</div>
      </header>
      {todo.origin.kind === 'written' ? (
        <ReadyAdoptedFile key={todo.todo_id} todoId={todo.todo_id} />
      ) : null}
      {end || appended.length > 0 ? (
        <div className="todo-conversation-none__thread">
          {appended.map((entry, index) => (
            <div key={entry.suggestion_id}>
              <AddedSuggestion
                added={entry}
                latest={index === appended.length - 1}
                onRatingBoxOpenChange={boxChange(entry.suggestion_id)}
              />
            </div>
          ))}
          {end}
        </div>
      ) : (
        <p className="todo-conversation-none__text">{t('todo.conversation.none')}</p>
      )}
      {appended.length > 0 ? (
        <div className="suggestion-task__dock" hidden={openBoxes.size > 0}>
          <ReplyComposer
            pending={pending}
            onReply={onReply}
            onAddProject={onAddProject}
            textareaRef={textareaRef}
          />
        </div>
      ) : null}
    </section>
  );
}

const noop = () => undefined;

/** The reply to what Pantaray added to a TODO nothing has started; it opens the conversation. */
function ReplyComposer({
  pending,
  onReply,
  onAddProject,
  textareaRef,
}: {
  pending: boolean;
  onReply: (content: string) => Promise<boolean>;
  onAddProject: () => void;
  textareaRef: RefObject<HTMLTextAreaElement>;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState('');
  const send = async () => {
    if (await onReply(draft)) setDraft('');
  };
  return (
    <OverlayComposer
      placeholder={t('overlay.composer.replyPlaceholder')}
      draft={draft}
      mentions={[]}
      submissionControls={null}
      retryAcceptance={false}
      attachments={[]}
      attachmentFailure={null}
      validationFailed={false}
      canAttach={false}
      action="send"
      canSend={!pending && draft.trim() !== ''}
      resumeFailed={false}
      canResume={false}
      textareaRef={textareaRef}
      onAddProject={onAddProject}
      onDraftChange={(value) => setDraft(value)}
      onAttachFiles={noop}
      onRemoveAttachment={noop}
      onSubmit={() => void send()}
      onStop={noop}
      onResume={noop}
    />
  );
}

/**
 * Why a schedule's conversation exists: the conversation the schedule was asked for in, named by
 * its TODO and opened from here. The schedules list names it while that conversation is there;
 * once it is gone, or has no TODO to name it, the line says only that a schedule started this.
 */
function HookStartLine({ askedIn }: { askedIn: string }) {
  const { t } = useI18n();
  const openWork = useContext(OpenWorkContext);
  const { list, loadFailed } = useSchedules();
  // Said once the list answers, so a name that arrives does not replace the plain line.
  if (list === null && !loadFailed) return null;
  const title =
    list?.hooks.find((hook) => hook.created_from_action_id === askedIn)?.created_from_title ?? null;
  if (title === null || openWork === null)
    return <p className="todo-hook-start">{t('todo.hookStart.untitled')}</p>;
  const [before, after] = t('todo.hookStart.askedIn').split('{title}');
  return (
    <p className="todo-hook-start">
      {before}
      <button
        type="button"
        className="todo-hook-start__open"
        aria-label={t('history.chat.workRef.open', { title })}
        onClick={() => openWork(`action:${askedIn}`)}
      >
        {title}
      </button>
      {after}
    </p>
  );
}
