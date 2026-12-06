import type { CaptureEditingRequest } from '../../electron/src/screenshot/captureEditing';
import type {
  CapturePrivacySettings,
  IdeFileRules,
} from '../../electron/src/privacy/capturePrivacy';
import type {
  CapturePrivacySettingsInput,
  IdeFileRulesInput,
} from '../../electron/src/ipc/schemas/privacy';
import type {
  AuthState,
  CaptureGateState,
  UpdateReadyNotice,
} from '../../electron/src/ipc/context';
import type {
  CapturePermission,
  CapturePermissionCheck,
} from '../../electron/src/context/zaneiProcess';
import type { OnboardingState } from '../../electron/src/ipc/schemas/onboarding';
import type {
  AgentsMdReadResult,
  AgentsMdWriteRequest,
  AgentsMdWriteResult,
} from '../../electron/src/ipc/schemas/agentsMd';
import type {
  ConnectionCommand,
  ConnectionStateResult,
  ConnectionUpdateResult,
} from '../../electron/src/ipc/schemas/aiConnection';
import type {
  AcceptActionRequest,
  RendererOrchestrationClientEvent,
  OrchestrationServerEvent,
  OrchestrationStatus,
} from './websocket';
import type { UiLanguage } from '../i18n/types';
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
import type {
  BrowserViewUpdate,
  BrowserViewWatchResult,
} from '../../electron/src/browser/pageViewer';
import type { ActionLiveUpdate } from '../../electron/src/actions/actionLiveCore';
import type { TaskDraftChange } from '../../electron/src/actions/taskDraftStore';
import type {
  SuggestionRateRequest,
  SuggestionRatingView,
} from '../../electron/src/suggestions/suggestionRating';
import type { TaskDraft, TaskDraftWork } from '../../electron/src/ipc/schemas/taskDrafts';
import type {
  ChatItem,
  ChatItemPage,
  ChatItemPageRequest,
  ChatMessageRequest,
  ChatMessageSendResult,
  ChatTurnRetryRequest,
  ChatTurnRetryResult,
  ChatTurnState,
} from '../../electron/src/chat/chatContracts';
import type {
  DeletedTodoView,
  GoalView,
  ProgressRecordCreateRequest,
  ProgressRecordRefRequest,
  ProgressRecordView,
  TodoChanged,
  TodoCheckRequest,
  TodoCheckResult,
  TodoCreateRequest,
  TodoActionRefRequest,
  TodoDeletionAnswerRequest,
  TodoDeletionRequest,
  TodoReplyRequest,
  TodoDueRequest,
  TodoGoalRequest,
  TodoListQuery,
  TodoListResult,
  TodoPlaceRequest,
  TodoProgressPage,
  TodoProgressQuery,
  TodoProjectRefRequest,
  TodoRefRequest,
  TodoScopeQuery,
  TodoStartRequest,
  TodoView,
  TodoWriteResult,
} from '../../electron/src/todos/todoContracts';
import type {
  OpenTodoImport,
  TodoImportRefRequest,
  TodoImportRegisterRequest,
  TodoImportResult,
  TodoImportStartRequest,
  TodoImportWriteRequest,
} from '../../electron/src/todos/todoImportContracts';
import type { ActionImageAttachResult } from '../../electron/src/ipc/schemas/actionImages';
import type { ActionAttachFileResult } from '../../electron/src/ipc/schemas/actionAttachments';
import type { OverlayOpenTaskRequest } from '../../electron/src/ipc/schemas/overlay';
import type { ActionImageMimeType } from '../../electron/src/protocol/imageStoragePath';
import type {
  ActionFileOpenResult,
  ActionFileOpenWithResult,
  ActionFileReadResult,
  TaskFileRequest,
} from '../../electron/src/actions/actionFileAccess';
import type { RecordingStartResult } from '../../electron/src/screenshot/screenshotSync';
import type {
  MeetingAvailability,
  MeetingCall,
  MeetingCommandResult,
  MeetingPermission,
  MeetingSettings,
  MeetingSettingsSaveResult,
} from '../../electron/src/context/meetingTranscript';
import type { HistoryFetchResult } from '../../electron/src/history/historyFetch';
import type { IntegrationSettingsApi } from '../../electron/src/settings/integrationSettingsFetch';
import type { HooksApi } from '../../electron/src/settings/hooksFetch';
import type { ActionCompletionViewedRequest } from '../../electron/src/history/actionReadState';
import type {
  ConversationHistoryListItem,
  ConversationHistoryRequest,
  HistoryItemKey,
} from '../../electron/src/history/historyContracts';
import type { HistoryItemDeleteResult } from '../../electron/src/history/historyItemDelete';
import type {
  OverlaySnapshot,
  OverlaySnapshotPayload,
} from '../../electron/src/orchestration/contracts';

import type { CommandNetworkSettings } from '../../electron/src/settings/workspaceSettingsFetch';

export {};

type ElectronInstalledApp = {
  name: string;
  bundleId: string | null;
  iconDataUrl: string | null;
};

type ElectronWorkspaceOrganization = {
  organization_id: string;
  display_name: string;
  /** A data URL to show as is: a PNG, JPEG or WebP of at most 64 KiB. */
  icon_data_url: string | null;
};

type ElectronWorkspaceProject = {
  project_id: string;
  display_name: string;
  sort_order: number;
  organization_ids: string[];
};

type ElectronWorkspaceFolder = {
  folder_id: string;
  display_name: string;
  real_path: string;
  canonical_real_path: string;
  organization_ids: string[];
  project_ids: string[];
};

type ElectronWorkspaceSettings = {
  read_access_scope: 'workspace' | 'full_access';
  organizations: ElectronWorkspaceOrganization[];
  projects: ElectronWorkspaceProject[];
  folders: ElectronWorkspaceFolder[];
};

type ElectronGlobalShortcutFailure =
  | 'settings_unreadable'
  | 'registration_unavailable'
  | 'persistence_failed';

type ElectronGlobalShortcutState = {
  accelerator: string | null;
  failure: ElectronGlobalShortcutFailure | null;
};

type ElectronGlobalShortcutChangeResult =
  | { ok: true; state: ElectronGlobalShortcutState }
  | {
      ok: false;
      reason: 'registration_unavailable' | 'persistence_failed';
      state: ElectronGlobalShortcutState;
    };

/** Mirrors electron/src/ipc/schemas/overlayPlacement.ts: a cell of the 3 × 5 screen grid. */
type ElectronOverlayPlacementKind = 'suggestion' | 'started' | 'history';
type ElectronOverlayCell = { row: number; column: number };
type ElectronOverlayPlacements = Record<ElectronOverlayPlacementKind, ElectronOverlayCell>;

type ElectronOverlaySnapshot = OverlaySnapshot;
type ElectronOverlaySnapshotPayload = OverlaySnapshotPayload;

type ElectronOverlayDragPoint = {
  screenX: number;
  screenY: number;
};

declare global {
  interface Window {
    electron?: {
      ipcRenderer: {
        invoke: <T = unknown>(channel: string, ...args: unknown[]) => Promise<T>;
        send: (channel: string, ...args: unknown[]) => void;
        on: (channel: string, func: (...args: unknown[]) => void) => () => void;
      };
      screenshot?: {
        /** OS 権限（アクセシビリティと画面収録）それぞれの付与状況と、それを待っている会話の有無 */
        getGateState: () => Promise<CaptureGateState>;
        /** 記録画面を「あとで」で閉じ、待っている会話を取り下げる。main は表示されていた owner の答えだけを受ける */
        dismissIntro: (ownerId: string) => Promise<CaptureGateState>;
        /** 記録の開始が待つ権限の一覧（今の owner、開始と同じ読み方） */
        getPermissions: () => Promise<CapturePermissionCheck[]>;
        /** macOS に指定した権限を求める（macOS 自身の案内がシステム設定へ誘導する） */
        askForPermission: (permission: CapturePermission) => Promise<void>;
        /** 指定した権限のシステム設定のパネルを開く（macOS の案内が出ないとき用） */
        openPermissionSettings: (
          permission: CapturePermission | MeetingPermission
        ) => Promise<void>;
        /** 権限が足りず記録できない状態か（記録係の状態を今読み直す。メインウィンドウ用） */
        getPermissionRequired?: () => Promise<boolean>;
        onPermissionRequiredChanged?: (callback: (isRequired: boolean) => void) => () => void;
        start: () => Promise<RecordingStartResult>;
        stop: () => Promise<boolean>;
        getStatus: () => Promise<boolean>;
        onStatusChanged?: (callback: (isEnabled: boolean) => void) => () => void;
        /** OS 権限を今すぐ読み直す合図（main がこのウィンドウを前面に出したとき） */
        onGateStateChanged?: (callback: () => void) => () => void;
      };
      /** Call transcription (main window only); `MainContext['meeting']` documents each call. */
      meeting?: {
        getCall: () => Promise<MeetingCall>;
        onCallChanged: (callback: (call: MeetingCall) => void) => () => void;
        getAvailability: () => Promise<MeetingAvailability | null>;
        getSettings: () => Promise<{ settings: MeetingSettings; supported: boolean }>;
        updateSettings: (settings: MeetingSettings) => Promise<MeetingSettingsSaveResult>;
        record: (callId: string) => Promise<MeetingCommandResult>;
        stop: (callId: string) => Promise<MeetingCommandResult>;
        decline: (callId: string) => Promise<void>;
        prepare: () => Promise<MeetingCommandResult>;
      };
      window: {
        getPosition: () => Promise<{ x: number; y: number }>;
        move: (position: { x: number; y: number }) => void;
        toggleBubble: () => void;
        close: () => void;
        closeBubble: () => void;
        adjustSize?: (route: string) => void;
      };
      process: {
        platform: string;
        env: {
          NODE_ENV: string;
        };
      };
      auth: {
        saveLoginState: (isLoggedIn: boolean) => Promise<{ success: boolean }>;
        confirmationComplete?: () => Promise<boolean>;
        /** main の認証状態を取得（トークンは返さない） */
        getState: () => Promise<AuthState>;
        /** main に保持されたセッションを破棄し、永続化ファイルも削除する */
        signOut: () => Promise<{ ok: boolean; error?: string }>;
        /** 外部ブラウザログイン開始用（PKCE attempt を作る。verifier は main が保持） */
        startBrowserLogin: (route: string) => Promise<{
          ok: boolean;
          attempt_id?: string;
          code_challenge?: string;
          loopback_redirect_url?: string;
          route?: string;
          error?: string;
        }>;
        /** 認証状態の変更通知 */
        onStateChanged?: (cb: (state: AuthState) => void) => () => void;
      };
      history?: {
        fetch: (params: ConversationHistoryRequest) => Promise<HistoryFetchResult>;
        markCompletionViewed: (request: ActionCompletionViewedRequest) => Promise<void>;
        deleteItem: (request: HistoryItemKey) => Promise<HistoryItemDeleteResult>;
        /** The row History shows for this item, or null when it holds none for this user. */
        readItem: (request: HistoryItemKey) => Promise<ConversationHistoryListItem | null>;
        openNewConversation: () => Promise<void>;
        /** Resolves to how the Overlay was shown, or why it was not (sign-in or recording). */
        openConversation: (request: {
          actionId: string;
        }) => Promise<
          'created' | 'loading' | 'focused' | 'initializing' | 'login' | 'recording_intro'
        >;
        onChanged?: (cb: (payload: unknown) => void) => () => void;
        /** Main asked to select this work in History; the payload is checked where it lands. */
        onShowItem?: (cb: (payload: unknown) => void) => () => void;
      };
      /** The single chat; main accepts these from the main window only. */
      chat?: {
        sendMessage: (request: ChatMessageRequest) => Promise<ChatMessageSendResult>;
        /** Newest first; pass the page's `next_cursor` as `before` for older items. */
        listItems: (request: ChatItemPageRequest) => Promise<ChatItemPage>;
        onItemAppended: (callback: (item: ChatItem) => void) => () => void;
        /** Runs the turn that ended in this failure again (the chat's 「もう一度」). */
        retryTurn: (request: ChatTurnRetryRequest) => Promise<ChatTurnRetryResult>;
        /** The turn's state as main last heard it; null before the live session has said. */
        getTurnState: () => Promise<ChatTurnState | null>;
        /** Whether a turn is answering: the typing bubble. */
        onTurnState: (callback: (state: ChatTurnState) => void) => () => void;
      };
      /**
       * The TODO list and its progress; main accepts these from the main window only, but for
       * `create`, `delete` and `answerDeletion`, which the panels use too, and
       * `readDeletionRequest`, which only a panel uses.
       */
      todos?: {
        /** In the order asked for, checked ones in their places. */
        list: (query: TodoListQuery) => Promise<TodoListResult>;
        /** Resending the same `client_todo_id` returns the same TODO. */
        create: (request: TodoCreateRequest) => Promise<TodoWriteResult<TodoView>>;
        setCheck: (request: TodoCheckRequest) => Promise<TodoWriteResult<TodoCheckResult>>;
        setDue: (request: TodoDueRequest) => Promise<TodoWriteResult<TodoView>>;
        setStart: (request: TodoStartRequest) => Promise<TodoWriteResult<TodoView>>;
        /** A project, an organization with no project, or neither; not both. */
        setPlace: (request: TodoPlaceRequest) => Promise<TodoWriteResult<TodoView>>;
        delete: (request: TodoRefRequest) => Promise<TodoWriteResult<TodoView>>;
        answerDeletion: (request: TodoDeletionAnswerRequest) => Promise<TodoWriteResult<TodoView>>;
        /** The pending deletion request of the TODO whose conversation the Action is; else null. */
        readDeletionRequest: (request: TodoActionRefRequest) => Promise<TodoDeletionRequest | null>;
        /** Opens the conversation of a TODO nothing has started with the user's reply. */
        reply: (request: TodoReplyRequest) => Promise<TodoWriteResult<TodoView>>;
        restore: (request: TodoRefRequest) => Promise<TodoWriteResult<TodoView>>;
        listDeleted: (query: TodoScopeQuery) => Promise<DeletedTodoView[]>;
        progress: (query: TodoProgressQuery) => Promise<TodoProgressPage>;
        /** Editing keeps when the goal was first set, so records keep counting toward it. */
        setGoal: (request: TodoGoalRequest) => Promise<TodoWriteResult<GoalView>>;
        /** Succeeds also when the project has no goal. */
        clearGoal: (request: TodoProjectRefRequest) => Promise<TodoWriteResult<null>>;
        /** Resending the same `client_record_id` with the same record returns it. */
        addProgressRecord: (
          request: ProgressRecordCreateRequest
        ) => Promise<TodoWriteResult<ProgressRecordView>>;
        /** Succeeds also when the record is gone. */
        deleteProgressRecord: (request: ProgressRecordRefRequest) => Promise<void>;
        /** The TODOs or their progress changed: read them again. */
        onChanged: (callback: (change: TodoChanged) => void) => () => void;
      };
      /** A TODO import's draft; main accepts these from the main window only. */
      todoImports?: {
        /** Opens the import and starts the Action that drafts it; resending `import_id` returns it. */
        start: (request: TodoImportStartRequest) => Promise<TodoImportResult>;
        /** The imports neither registered nor canceled, newest first: those started in the scope, or every one for `all`. */
        listOpen: (query: TodoScopeQuery) => Promise<OpenTodoImport[]>;
        read: (request: TodoImportRefRequest) => Promise<TodoImportResult>;
        /** Replaces the whole draft; refused as `stale_revision` once it changed since. */
        write: (request: TodoImportWriteRequest) => Promise<TodoImportResult>;
        /** Creates what the draft names; registering again returns the same import. */
        register: (request: TodoImportRegisterRequest) => Promise<TodoImportResult>;
        /** Closes it without registering; canceling again returns it. */
        cancel: (request: TodoImportRefRequest) => Promise<TodoImportResult>;
      };
      /** Suggestions read into main's record; main accepts these from the main window only. */
      suggestions?: {
        /** Reads a suggestion without opening a panel; changes arrive on onSnapshot. */
        read: (request: { suggestionId: string }) => Promise<ElectronOverlaySnapshot>;
        /** The user's rating of the suggestion; either window reads and sets it. */
        readRating: (request: { suggestionId: string }) => Promise<SuggestionRatingView>;
        /** Holds this rating, or none to take it back; returns the rating as stored. */
        rate: (request: SuggestionRateRequest) => Promise<SuggestionRatingView>;
        /** Each change to a suggestion record main holds, and a dismissal before it is cleared. */
        onSnapshot: (callback: (payload: ElectronOverlaySnapshotPayload) => void) => () => void;
      };
      actionFiles?: {
        /** Selects the file in Finder. */
        open: (params: { path: string }) => Promise<void>;
        /** Main window only: a file its Action names or its Suggestion made, as text or an image. */
        read: (request: TaskFileRequest) => Promise<ActionFileReadResult>;
        /** Opens a file its Action names or its Suggestion made in its default app. */
        openInApp: (request: TaskFileRequest) => Promise<ActionFileOpenResult>;
        /** Main window only: asks for an app in /Applications and opens the file in it. */
        openWithApp: (request: TaskFileRequest) => Promise<ActionFileOpenWithResult>;
        /** Main window only: selects the file in Finder. */
        reveal: (
          request: TaskFileRequest
        ) => Promise<{ kind: 'revealed' } | { kind: 'unavailable'; reason: 'not_found' }>;
        /** Main window only: shows the file in macOS Quick Look over the main window. */
        quickLook: (
          request: TaskFileRequest
        ) => Promise<{ kind: 'shown' } | { kind: 'unavailable'; reason: 'not_found' }>;
      };
      clipboard?: {
        writeText: (text: string) => Promise<void>;
      };
      actions?: {
        submitMessage: (request: ActionMessageRequest) => Promise<ActionMessageSubmitResult>;
        resumeAction: (request: ActionResumeRequest) => Promise<ActionMessageSubmitResult>;
        withdrawMessage: (
          request: ActionWithdrawMessageRequest
        ) => Promise<ActionWithdrawMessageResult>;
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
        attachFile: (request: {
          bytes: ArrayBuffer;
          name: string;
        }) => Promise<ActionAttachFileResult>;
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
        onConversationUpdated: (callback: (update: ActionLiveUpdate) => void) => () => void;
      };
      /**
       * Main window only: the app's page an Action works on, view only. A watch shows the page the
       * Action touched last and follows it; a new watch replaces the window's earlier one.
       */
      browserView?: {
        watch: (request: { actionId: string }) => Promise<BrowserViewWatchResult>;
        unwatch: (request: { watchId: string }) => Promise<void>;
        onUpdate: (callback: (update: BrowserViewUpdate) => void) => () => void;
      };
      ui?: {
        initialLanguage: UiLanguage | null;
        getLanguage: () => Promise<UiLanguage>;
        setLanguage: (lang: UiLanguage) => Promise<UiLanguage>;
        onLanguageChanged?: (cb: (lang: UiLanguage) => void) => () => void;
      };
      update?: {
        /** A downloaded update waiting for a restart; `null` when none, or after "later". */
        getReadyNotice: () => Promise<UpdateReadyNotice | null>;
        restartToUpdate: () => Promise<void>;
        onReadyNoticeChanged: (callback: () => void) => () => void;
      };
      /** Connected external apps' permissions; main accepts these from the main window only. */
      integrations?: IntegrationSettingsApi;
      /** The schedules Actions set up (main window only) */
      hooks?: HooksApi;
      aiConnection?: {
        getState: () => Promise<ConnectionStateResult>;
        update: (command: ConnectionCommand) => Promise<ConnectionUpdateResult>;
        onChanged: (callback: () => void) => () => void;
      };
      /** 初回設定の進み具合（端末ごと、main ウィンドウからだけ） */
      onboarding?: {
        getState: () => Promise<OnboardingState>;
        setState: (state: OnboardingState) => Promise<OnboardingState>;
      };
      shortcut?: {
        getState: () => Promise<ElectronGlobalShortcutState>;
        setAccelerator: (accelerator: string) => Promise<ElectronGlobalShortcutChangeResult>;
      };
      overlayPlacement?: {
        get: () => Promise<ElectronOverlayPlacements>;
        set: (update: {
          kind: ElectronOverlayPlacementKind;
          cell: ElectronOverlayCell;
        }) => Promise<ElectronOverlayPlacements>;
      };
      /**
       * `~/.pantaray/AGENTS.md`; main fixes the path, refuses text over the Action's budget, and
       * refuses a write when the file is no longer the revision it was read at.
       */
      agentsMd?: {
        read: () => Promise<AgentsMdReadResult>;
        write: (request: AgentsMdWriteRequest) => Promise<AgentsMdWriteResult>;
      };
      workspaceSettings?: {
        get: () => Promise<ElectronWorkspaceSettings>;
        getCommandNetwork: () => Promise<CommandNetworkSettings>;
        updateCommandNetwork: (enabled: boolean) => Promise<CommandNetworkSettings>;
        getReadAccessScope: () => Promise<{
          read_access_scope: 'workspace' | 'full_access';
        }>;
        /**
         * The icon is a data URL of a PNG, JPEG or WebP the renderer has already made small
         * (at most 64 KiB); anything else is refused. A taken name answers with that
         * organization as it is.
         */
        createOrganization: (input: {
          displayName: string;
          iconDataUrl: string | null;
        }) => Promise<ElectronWorkspaceOrganization>;
        /** Replaces the name and icon; a null icon clears it. A taken name is refused. */
        updateOrganization: (
          organizationId: string,
          input: { displayName: string; iconDataUrl: string | null }
        ) => Promise<ElectronWorkspaceOrganization | { errorCode: 'ORGANIZATION_NAME_TAKEN' }>;
        /** A name another project has is refused with `PROJECT_NAME_TAKEN`. */
        createProject: (input: {
          displayName: string;
          organizationIds: string[];
        }) => Promise<ElectronWorkspaceProject | { errorCode: 'PROJECT_NAME_TAKEN' }>;
        renameProject: (
          projectId: string,
          input: { displayName: string }
        ) => Promise<ElectronWorkspaceProject>;
        createFolder: (input: {
          displayName: string;
          realPath: string;
          organizationIds: string[];
          projectIds: string[];
        }) => Promise<ElectronWorkspaceFolder>;
        reorderProjects: (input: { projectIds: string[] }) => Promise<{ project_ids: string[] }>;
        deleteOrganization: (organizationId: string) => Promise<void>;
        deleteProject: (projectId: string) => Promise<void>;
        deleteFolder: (folderId: string) => Promise<void>;
        updateProjectLinks: (
          projectId: string,
          input: { organizationIds: string[] }
        ) => Promise<ElectronWorkspaceProject>;
        updateFolderLinks: (
          folderId: string,
          input: { organizationIds: string[]; projectIds: string[] }
        ) => Promise<ElectronWorkspaceFolder>;
        updateReadAccessScope: (
          readAccessScope: 'workspace' | 'full_access'
        ) => Promise<{ read_access_scope: 'workspace' | 'full_access' }>;
        selectFolder: () => Promise<{ canceled: boolean; path: string | null }>;
        openFolder: (folderId: string) => Promise<void>;
      };
      privacy?: {
        getCaptureSettings: () => Promise<CapturePrivacySettings>;
        updateCaptureSettings: (
          settings: CapturePrivacySettingsInput
        ) => Promise<CapturePrivacySettings>;
        /** アクティブウィンドウの完全情報を取得（appName + title） */
        /** 記録フィルタのアプリ候補（インストール済みアプリ + アイコン） */
        listInstalledApps: () => Promise<ElectronInstalledApp[]>;
        /** IDE file rules（VSCode/Cursor） */
        getIdeFileRules: () => Promise<IdeFileRules>;
        updateIdeFileRules: (rules: IdeFileRulesInput) => Promise<IdeFileRules>;
        /** Chrome/Safari のアクティブタブURL（取得できない場合は url=null + error） */
        /** 編集モード（フィルタ編集中は全アプリのキャプチャを一時停止） */
        setCaptureEditing: (request: CaptureEditingRequest) => Promise<boolean>;
        onCaptureSettingsUpdated?: (cb: (settings: CapturePrivacySettings) => void) => () => void;
      };
      agentOverlay?: {
        /** Opens this suggestion in a panel; rejects when it was not opened. */
        showHistory?: (request: {
          suggestionId: string;
          initialUiState?: { expand?: boolean } | null;
          fromStart?: boolean;
        }) => Promise<void>;
        close: () => Promise<unknown>;
        /** `settled`: the content is laid out at this height, so a window waiting for it may show. */
        resize: (height: number, options: { settled: boolean }) => void;
        onSnapshot?: (
          func: (payload: ElectronOverlaySnapshotPayload) => void
        ) => (() => void) | undefined;
        /** The approval calls below serve the main window too. */
        submitApprovalDecision?: (payload: {
          actionId: string;
          processId: string;
          approvalSessionId: string;
          toolRequestId: string;
          decision: 'approved_once' | 'approved_for_conversation' | 'denied';
        }) => Promise<void>;
        dragStart?: (payload: ElectronOverlayDragPoint) => void;
        dragMove?: (payload: ElectronOverlayDragPoint) => void;
        dragEnd?: () => void;
        /** Brings the main window forward on the workspace settings page. */
        openWorkspaceSettings?: () => void;
        /** Closes this panel and brings the main window forward with its work selected. */
        openTask?: (request: OverlayOpenTaskRequest) => Promise<void>;
        acceptAction: (data: unknown) => void;
        hide: () => void;
      };
      orchestration?: {
        send: (message: RendererOrchestrationClientEvent) => void;
        acceptAction: (request: AcceptActionRequest) => Promise<ElectronOverlaySnapshot | null>;
        getStatus?: () => Promise<{ status: 'connected' | 'disconnected' }>;
        onEvent?: (cb: (ev: OrchestrationServerEvent) => void) => () => void;
        onStatus?: (cb: (st: OrchestrationStatus) => void) => () => void;
      };
    };
  }
}
