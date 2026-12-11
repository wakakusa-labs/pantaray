import type { ReadyBridge } from '../todos/readyFetch';
import type { CaptureEditingRequest } from '../screenshot/captureEditing';
import type { CapturePermissions } from '../windows/macosPermissions';
import type { CapturePermission, CapturePermissionCheck } from '../context/zaneiProcess';
import type {
  MeetingAvailability,
  MeetingCall,
  MeetingCommandResult,
  MeetingPermission,
  MeetingSettings,
} from '../context/meetingTranscript';
/**
 * MainContext for IPC handlers.
 *
 * Every payload-bearing entry point is typed against the canonical shape
 * the handler will pass to the SSOT after schema validation. Renderer
 * input is parsed in the handler layer (see `ipc/schemas/`), and what
 * crosses this contract is already trusted by the time the SSOT sees it.
 */

import type { LocalConnectionRuntime } from '../aiConnection/localConnectionRuntime';
import type { BrowserWindow } from 'electron';

import type { OnboardingState } from './schemas/onboarding';
import type { OverlayOpenTaskRequest } from './schemas/overlay';
import type { OverlayPlacements, OverlayPlacementUpdate } from './schemas/overlayPlacement';
import type { GlobalShortcutChangeResult, GlobalShortcutState } from './schemas/shortcut';

import type { LocalRuntimeState } from '../auth/localRuntimeState';
import type { CapturePrivacySettings, IdeFileRules } from '../privacy/capturePrivacy';
import type { InstalledAppOption } from '../privacy/installedApps';
import type { RecordingStartResult } from '../screenshot/screenshotSync';
import type { CapturePrivacySettingsInput, IdeFileRulesInput } from './schemas/privacy';
import type { SubmitApprovalDecisionPayload } from '../actions/actionApprovalDecisionFetch';
import type { HistoryFetchResult } from '../history/historyFetch';
import type { ConversationHistoryListItem, HistoryItemKey } from '../history/historyContracts';
import type { HistoryItemDeleteResult } from '../history/historyItemDelete';
import type { ActionCompletionViewedRequest } from '../history/actionReadState';
import type {
  ReadAccessScope,
  ReadAccessScopeSettings,
  CommandNetworkSettings,
  WorkspaceFolder,
  WorkspaceOrganization,
  WorkspaceOrganizationUpdateResult,
  WorkspaceProject,
  WorkspaceProjectCreateResult,
  WorkspaceSettings,
} from '../settings/workspaceSettingsFetch';
import type { IpcMainLike } from './registrar';
import type {
  AuxiliaryIpcWindowRole,
  IpcChannel,
  IpcSenderEvent,
  IpcSenderIdentity,
  IpcWindowRole,
} from './senderTrust';
import type {
  CreateFolderInput,
  CreateOrganizationInput,
  CreateProjectInput,
  RenameProjectInput,
  ReorderProjectsInput,
  UpdateFolderLinksInput,
  UpdateOrganizationInput,
  UpdateProjectLinksInput,
} from './schemas/workspaceSettings';
import type { ActionFileOpenInput } from './schemas/actionFiles';
import type { RunFile } from '../actions/actionDocumentHtml';
import type { HtmlPreviewPdfs } from '../render/htmlPreview';
import type { AppPageViewer } from '../browser/pageViewer';
import type { createActionFetcher } from '../actions/actionFetch';
import type { createActionFeedbackFetcher } from '../actions/actionFeedbackFetch';
import type { ActionLiveRefreshOutcome } from '../actions/actionLiveCore';
import type { UserBrowserId } from '../browser/browserContract';
import type { UserBrowserWaitKind } from '../browser/userBrowserConnection';
import type { ChatTurnState } from '../chat/chatContracts';
import type { TaskDraftStore } from '../actions/taskDraftStore';
import type { createChatFetcher } from '../chat/chatFetch';
import type { createTodoFetcher } from '../todos/todoFetch';
import type { createSuggestionRatingFetcher } from '../suggestions/suggestionRating';
import type { createTodoImportFetcher } from '../todos/todoImportFetch';
import type { IntegrationSettingsApi } from '../settings/integrationSettingsFetch';
import type { HooksApi } from '../settings/hooksFetch';
import type { AgentsMdFile } from '../settings/agentsMd';
import type {
  CreateNotificationIpcHandlers,
  AcceptActionRequest,
  OrchestrationClientEvent,
  OverlayBootstrapResponse,
  OverlaySnapshot,
  ResumeProcessRequest,
  UiLanguage,
} from '../orchestration/contracts';

export type { UiLanguage } from '../orchestration/contracts';

export type AuthStatus = 'initializing' | 'authenticated' | 'unauthenticated' | 'expired';

export type AuthState = {
  authStatus: AuthStatus;
  isLoggedIn: boolean;
  user: { id: string; email?: string | null } | null;
  runtimeState: LocalRuntimeState;
};

/**
 * What the recording screen reads: which of the permissions the recorder needs macOS
 * grants (the gate holds only with both), and whether a conversation is waiting on them,
 * which is what opens the screen. Nothing here is stored: the permissions are read live.
 */
export type CaptureGateState = {
  permissions: CapturePermissions;
  introRequested: boolean;
};

/**
 * The main window's "update ready" notice: a downloaded update waiting for a restart.
 * `version` is what electron-updater reported for it. Main holds the "later" answer
 * for this app run, so a dismissed notice reads as `null` in a reopened window too.
 */
export type UpdateReadyNotice = { version: string | null };

// Main-window pages that main opens on its own; each has a caller.
export type MainWindowRoute = '/login' | '/history?project=new';

export type MainContext = {
  aiConnection: Pick<
    LocalConnectionRuntime,
    | 'getSettings'
    | 'getStatus'
    | 'savePreferences'
    | 'saveApiKey'
    | 'removeApiKey'
    | 'saveWebSearchKey'
    | 'removeWebSearchKey'
    | 'saveIntegrationKey'
    | 'removeIntegrationKey'
    | 'signInToChatgpt'
    | 'cancelChatgptSignIn'
    | 'disconnectChatgpt'
  >;
  ipcMain: IpcMainLike;

  security: {
    authorize: (channel: IpcChannel, event: IpcSenderEvent) => IpcWindowRole;
    auditMutation: (operation: string, outcome: 'succeeded' | 'failed') => void;
    registerWindow: (role: AuxiliaryIpcWindowRole, sender: IpcSenderIdentity) => void;
    unregisterWindow: (sender: IpcSenderIdentity) => void;
  };

  windows: {
    getMainWindow: () => BrowserWindow | null;
    showMainRoute: (route: MainWindowRoute) => void;
    openNewConversationOverlay: () => void;
    openActionConversationOverlay: (actionId: string) => void;
    /**
     * Brings the main window forward on History with this Action or suggestion selected, creating
     * the window when there is none. Rejects when no main window could be shown or its load failed.
     */
    showTask: (task: OverlayOpenTaskRequest) => Promise<void>;
  };

  auth: {
    saveLoginState: (isLoggedIn: boolean) => void;
    getState: () => AuthState;
    signOut: () => Promise<{ ok: boolean; error?: string }>;
    startBrowserLogin: (route: unknown) => Promise<
      | {
          ok: true;
          attempt_id: string;
          code_challenge: string;
          route: string;
          loopback_redirect_url: string;
        }
      | { ok: false; error: string }
    >;
  };

  history: {
    fetch: (params: unknown) => Promise<HistoryFetchResult>;
    markCompletionViewed: (request: ActionCompletionViewedRequest) => void;
    deleteItem: (request: HistoryItemKey) => Promise<HistoryItemDeleteResult>;
    /** The row History shows for this item, or null when it holds none for this user. */
    readItem: (request: HistoryItemKey) => Promise<ConversationHistoryListItem | null>;
  };

  actionFiles: {
    /** Selects the path in Finder; never opens or executes it. */
    open: (params: ActionFileOpenInput) => void;
    /** `shell.openPath` for a vetted Action file: the error message, empty on success. */
    openInApp: (realPath: string) => Promise<string>;
    /** `execFile` without a shell, for `textutil`'s conversion and `open -a`. */
    runFile: RunFile;
    /** Asks for an app in /Applications over the main window: its path, or null if cancelled. */
    chooseApp: () => Promise<string | null>;
    /** Prints a vetted HTML file to PDF for the preview's frame. */
    renderHtml: HtmlPreviewPdfs['render'];
    readCommentary: ReturnType<
      typeof import('../actions/actionCommentaryPreview').createActionCommentaryPreview
    >;
  };

  clipboard: {
    writeText: (text: string) => void;
  };

  /** Each task's unsent draft, shared by the windows whose composers show it. */
  taskDrafts: TaskDraftStore;

  /** The app's page an Action works on, shown view only in the window that watches it. */
  browserView: Pick<AppPageViewer, 'watch' | 'unwatch'>;

  actionImages: {
    /** `LOCAL_ARTIFACT_ROOT`; images live under `{root}/generated/images`. */
    localArtifactRoot: string;
    /** `nativeImage` decode, injected so the handler stays testable outside Electron. */
    decodeImageDimensions: (bytes: Buffer) => { widthPx: number; heightPx: number } | null;
    revealInFolder: (absolutePath: string) => void;
  };

  chat: ReturnType<typeof createChatFetcher> & {
    /** The chat turn's state as the live session last sent it, for a window that loads mid-turn. */
    getTurnState: () => ChatTurnState | null;
  };

  todos: ReturnType<typeof createTodoFetcher> & ReadyBridge;

  suggestionRatings: ReturnType<typeof createSuggestionRatingFetcher>;

  todoImports: ReturnType<typeof createTodoImportFetcher>;

  actions: ReturnType<typeof createActionFetcher> &
    ReturnType<typeof createActionFeedbackFetcher> & {
      getCurrentSubjectId: () => string | null;
      resolveOverlayIdForSender: (sender: IpcSenderIdentity) => string | null;
      registerActionAssociation: (actionId: string, overlayId: string) => void;
      refreshActionConversation: (actionId: string) => void;
      /** Refreshes the Action's page and attaches its live run if one is unfinished. */
      refreshAndResumeActionConversation: (actionId: string) => Promise<ActionLiveRefreshOutcome>;
      /** Resolves once the Action's page no longer shows the run as its active one, or on reset. */
      whenRunEnds: (request: { actionId: string; processId: string }) => Promise<void>;
      /**
       * Brings the user's browser to the front, on its debugging settings while those are off;
       * rejects when macOS could not.
       */
      openUserBrowser: (browser: UserBrowserId, kind: UserBrowserWaitKind) => Promise<void>;
    };

  ui: {
    getLanguage: () => UiLanguage;
    setLanguage: (lang: unknown) => UiLanguage;
  };

  update: {
    getReadyNotice: () => UpdateReadyNotice | null;
    /** The same restart the app and tray menus' "Restart to update" makes. */
    restartToUpdate: () => void;
  };

  integrations: IntegrationSettingsApi;

  hooks: HooksApi;

  shortcut: {
    getState: () => GlobalShortcutState;
    setAccelerator: (accelerator: string) => GlobalShortcutChangeResult;
  };

  overlayPlacement: {
    get: () => OverlayPlacements;
    set: (update: OverlayPlacementUpdate) => OverlayPlacements;
  };

  /** `~/.pantaray/AGENTS.md`, the instructions every Action follows. */
  agentsMd: AgentsMdFile;

  workspaceSettings: {
    get: () => Promise<WorkspaceSettings>;
    getReadAccessScope: () => Promise<ReadAccessScopeSettings>;
    getCommandNetwork: () => Promise<CommandNetworkSettings>;
    updateCommandNetwork: (enabled: boolean) => Promise<CommandNetworkSettings>;
    createOrganization: (input: CreateOrganizationInput) => Promise<WorkspaceOrganization>;
    updateOrganization: (
      organizationId: string,
      input: UpdateOrganizationInput
    ) => Promise<WorkspaceOrganizationUpdateResult>;
    createProject: (input: CreateProjectInput) => Promise<WorkspaceProjectCreateResult>;
    renameProject: (projectId: string, input: RenameProjectInput) => Promise<WorkspaceProject>;
    createFolder: (input: CreateFolderInput) => Promise<WorkspaceFolder>;
    reorderProjects: (input: ReorderProjectsInput) => Promise<{ project_ids: string[] }>;
    deleteOrganization: (organizationId: string) => Promise<void>;
    deleteProject: (projectId: string) => Promise<void>;
    deleteFolder: (folderId: string) => Promise<void>;
    updateProjectLinks: (
      projectId: string,
      input: UpdateProjectLinksInput
    ) => Promise<WorkspaceProject>;
    updateFolderLinks: (
      folderId: string,
      input: UpdateFolderLinksInput
    ) => Promise<WorkspaceFolder>;
    updateReadAccessScope: (
      readAccessScope: ReadAccessScope
    ) => Promise<{ read_access_scope: ReadAccessScope }>;
    selectFolder: () => Promise<{ canceled: boolean; path: string | null }>;
    /** Opens a registered folder, named by id, in Finder. */
    openFolder: (folderId: string) => Promise<void>;
  };

  screenshot: {
    getStatus: () => boolean;
    start: () => Promise<RecordingStartResult>;
    stop: () => Promise<boolean>;
    getGateState: () => CaptureGateState;
    /**
     * Answers the recording screen with "later", dropping the conversation waiting on it,
     * in the name of the owner it was shown to. One gate is held for the whole app run, so
     * an answer that no longer names the current owner is not taken: it only reads the
     * gate, the same read the current owner's own screen makes.
     */
    dismissIntro: (ownerId: string) => CaptureGateState;
    /** What a recording start would wait on for the current owner. */
    getPermissions: () => Promise<CapturePermissionCheck[]>;
    /** Asks macOS for the permission; macOS's own popup lists the app and offers its pane. */
    askForPermission: (permission: CapturePermission) => Promise<void>;
    /** Opens the permission's System Settings pane, for when macOS shows no popup. */
    openPermissionSettings: (permission: CapturePermission | MeetingPermission) => Promise<void>;
    /** Whether the recorder cannot run until macOS grants it a permission, read again now. */
    getPermissionRequired: () => Promise<boolean>;
  };

  /** Call transcription; `meeting:callChanged` carries every change of the call. */
  meeting: {
    getCall: () => MeetingCall;
    /** Null while no recorder runs or it does not report transcription. */
    readAvailability: () => Promise<MeetingAvailability | null>;
    /** `supported`: this Mac and the bundled recorder can transcribe calls. */
    getSettings: () => { settings: MeetingSettings; supported: boolean };
    /** The answer arrives as `meeting:callChanged` (`recording`, or `not_recording` refused). */
    record: (callId: string) => Promise<MeetingCommandResult>;
    stop: (callId: string) => Promise<MeetingCommandResult>;
    /** "Not this time": the call stays recordable while it lasts. */
    decline: (callId: string) => void;
    /** Whether the sender is the consent chip main opened for this call. */
    isConsentChip: (sender: IpcSenderIdentity, callId: string) => boolean;
    /** Asks macOS for the microphone and system audio once, and fetches the speech model. */
    prepare: () => Promise<MeetingCommandResult>;
    updateSettings: (settings: MeetingSettings) => Promise<void>;
  };

  onboarding: {
    getState: () => OnboardingState;
    setState: (state: OnboardingState) => OnboardingState;
  };

  privacy: {
    getCaptureSettings: () => CapturePrivacySettings;
    // Input types are derived from the IPC schemas (permissive — partial
    // sections, omitted timestamps). Return types are the fully normalized
    // SSOT shape.
    updateCaptureSettings: (next: CapturePrivacySettingsInput) => Promise<CapturePrivacySettings>;
    listInstalledApps: () => Promise<InstalledAppOption[]>;
    getIdeFileRules: () => IdeFileRules;
    setCaptureEditing: (request: CaptureEditingRequest) => Promise<boolean>;
    updateIdeFileRules: (nextRules: IdeFileRulesInput) => Promise<IdeFileRules>;
  };

  externalUrl: {
    open: (rawUrl: unknown) => Promise<void>;
  };

  ws: {
    send: (message: OrchestrationClientEvent) => void | Promise<void>;
    acceptAction: (request: AcceptActionRequest) => Promise<OverlaySnapshot | null>;
    getStatus: () => { status: 'connected' | 'disconnected' };
  };

  overlay: {
    resumeLiveProcess: (payload: ResumeProcessRequest) => void;
    resolveOverlayBootstrap: (suggestionId: string) => Promise<OverlayBootstrapResponse | null>;
    /** Stores a persisted suggestion snapshot in main's record; returns what the record holds. */
    adoptSuggestionSnapshot: (snapshot: OverlaySnapshot) => OverlaySnapshot;
    /** Tells every window showing the suggestion which Action a reply to it opened. */
    recordSuggestionReply: (suggestionId: string, actionId: string) => void;
    submitApprovalDecision: (payload: SubmitApprovalDecisionPayload) => Promise<void>;
    createNotificationIpcHandlers?: CreateNotificationIpcHandlers;
  };
};
