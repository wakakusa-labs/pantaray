import type {
  ActionMessageRequest,
  ActionMessageSubmitResult,
  ActionResumeRequest,
  ActionStopRequest,
  ActionToolOutputDetail,
  ActionWithdrawMessageRequest,
  ActionWithdrawMessageResult,
} from '../../electron/src/actions/actionContracts';
import type {
  ActionConversationPageReadResult,
  ActionConversationPageRequest,
  ActionToolOutputRequest,
} from '../../electron/src/actions/actionFetch';
import type { UserBrowserId } from '../../electron/src/browser/browserContract';
import type { ActionLiveUpdate } from '../../electron/src/actions/actionLiveCore';
import type { TaskDraftChange } from '../../electron/src/actions/taskDraftStore';
import type { TaskDraft, TaskDraftWork } from '../../electron/src/ipc/schemas/taskDrafts';
import type { ActionImageAttachResult } from '../../electron/src/ipc/schemas/actionImages';
import type { ActionAttachFileResult } from '../../electron/src/ipc/schemas/actionAttachments';
import type { ActionImageMimeType } from '../../electron/src/protocol/imageStoragePath';
import type {
  ActionFeedbackAction,
  ActionFeedbackFile,
  ActionFeedbackResult,
  ActionFeedbackRevision,
} from '../../electron/src/actions/actionFeedbackFetch';

export type ElectronActions = {
  submitMessage: (request: ActionMessageRequest) => Promise<ActionMessageSubmitResult>;
  resumeAction: (request: ActionResumeRequest) => Promise<ActionMessageSubmitResult>;
  withdrawMessage: (request: ActionWithdrawMessageRequest) => Promise<ActionWithdrawMessageResult>;
  /** Main window only: shows the Action in place; updates arrive on onConversationUpdated. */
  openConversation: (request: { actionId: string }) => Promise<void>;
  /** Stops the run the window shows; rejects when the Stop was not accepted. */
  stopAction: (request: ActionStopRequest) => Promise<void>;
  /**
   * Brings the browser the Action waits on to the front, on its debugging settings while
   * those are off; a failure is only logged.
   */
  openUserBrowser: (request: {
    browser: UserBrowserId;
    kind: 'debugging_off' | 'allow';
  }) => Promise<void>;
  /**
   * Stops that run and, once it has ended, resumes it with the messages waiting for it.
   * Rejects when the Stop was not accepted.
   */
  sendNow: (request: ActionStopRequest) => Promise<void>;
  attachImage: (request: {
    bytes: ArrayBuffer;
    declaredMimeType: ActionImageMimeType;
  }) => Promise<ActionImageAttachResult>;
  revealImage: (request: { storagePath: string }) => Promise<{ revealed: boolean }>;
  /** Stages a document; the returned id goes into the next message's `files`. */
  attachFile: (request: { bytes: ArrayBuffer; name: string }) => Promise<ActionAttachFileResult>;
  discardAttachment: (request: { attachmentId: string }) => Promise<void>;
  /** Subscribes this composer to a task's shared draft and returns it. */
  openDraft: (request: { work: TaskDraftWork }) => Promise<TaskDraft | null>;
  updateDraft: (request: { work: TaskDraftWork; draft: TaskDraft }) => Promise<void>;
  closeDraft: (request: { work: TaskDraftWork }) => Promise<void>;
  /** Another window changed a task's draft; `draft` is null once it is cleared. */
  onDraftChanged: (callback: (change: TaskDraftChange) => void) => () => void;
  readConversationPage: (
    request: ActionConversationPageRequest
  ) => Promise<ActionConversationPageReadResult>;
  readToolOutputPage: (request: ActionToolOutputRequest) => Promise<ActionToolOutputDetail>;
  readFeedbackResult: (request: ActionFeedbackAction) => Promise<ActionFeedbackResult | null>;
  downloadFeedbackFile: (request: ActionFeedbackFile) => Promise<ArrayBuffer | null>;
  discardFeedbackResult: (request: ActionFeedbackRevision) => Promise<void>;
  onConversationUpdated: (callback: (update: ActionLiveUpdate) => void) => () => void;
};
