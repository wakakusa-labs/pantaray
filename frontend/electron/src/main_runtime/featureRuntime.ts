import {
  BrowserWindow,
  app,
  clipboard,
  dialog,
  globalShortcut,
  ipcMain,
  nativeImage,
  shell,
} from 'electron';
import { execFile } from 'node:child_process';
import { realpath } from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';
import type { createAuthCoordinator } from '../auth/authCoordinator';
import type { createLocalBackendAuthContextController } from '../auth/localBackendAuthContextController';
import type { LocalOwner } from '../auth/localRuntimeState';
import type { createSupabaseWiring } from '../auth/supabaseWiring';
import { saveUserState } from '../auth/userState';
import { createScreenCaptureResponder } from '../capture/screenCaptureRuntime';
import { clearBrowserArtifacts } from '../browser/capture';
import { createDesktopBrowsers } from './desktopBrowsers';
import { runCommand } from '../browser/userBrowserConnection';
import { openUserBrowser } from '../browser/userBrowserForward';
import { createActionCommentaryPreview } from '../actions/actionCommentaryPreview';
import { createActionFetcher } from '../actions/actionFetch';
import { createActionFeedbackFetcher } from '../actions/actionFeedbackFetch';
import { createChatFetcher } from '../chat/chatFetch';
import { createTodoFetcher } from '../todos/todoFetch';
import { createSuggestionRatingFetcher } from '../suggestions/suggestionRating';
import { createTodoImportFetcher } from '../todos/todoImportFetch';
import { createActionLatestPageReader } from '../actions/actionLatestPageReader';
import { createActionApprovalDecisionFetcher } from '../actions/actionApprovalDecisionFetch';
import { submitActionApprovalDecision } from '../actions/actionApprovalSubmission';
import { createActionReadState } from '../history/actionReadState';
import { broadcastHistoryChanged } from '../orchestration/historyNotifications';
import { createHistoryFetcher } from '../history/historyFetch';
import { createHistoryItemDeleter } from '../history/historyItemDelete';
import { createHistoryItemReader } from '../history/historyItemRead';
import type { MainContext } from '../ipc/context';
import { createOverlayBootstrapFetcher } from '../history/overlayBootstrapFetch';
import { startMainIpcRuntime, type MainIpcRuntime } from './ipcBootstrap';
import { createLocalBackendClient } from '../localBackend/client';
import type { NotificationWindowApi, UiLanguage } from '../orchestration/contracts';
import {
  createOrchestrationManager,
  type CreateOrchestrationWS,
} from '../orchestration/orchestrationManager';
import { readAppIconDataUrl } from '../privacy/appIcon';
import { createCapturePrivacyManager } from '../privacy/capturePrivacy';
import { resolveInstalledAppBundleId } from '../privacy/installedApps';
import { createExternalUrlOpener } from '../security/openExternalUrl';
import {
  createScreenshotSyncManager,
  type RecordingStartResult,
} from '../screenshot/screenshotSync';
import {
  askForCapturePermission,
  holdsScreenRecording,
  openCapturePermissionSettings,
  readCapturePermissions,
} from '../windows/macosPermissions';
import { createConversationOverlayOwner } from '../windows/conversationOverlay';
import { presentRecordingIntro } from '../windows/recordingIntroWindow';
import type { OnboardingState } from '../ipc/schemas/onboarding';
import { createOnboardingStateStore } from '../settings/onboardingState';
import { createOverlayPlacementStore } from '../settings/overlayPlacement';
import { createAgentsMdFile } from '../settings/agentsMd';
import { openRegisteredWorkspaceFolder } from '../settings/workspaceFolderOpen';
import { createWorkspaceSettingsFetcher } from '../settings/workspaceSettingsFetch';
import { createIntegrationSettingsFetcher } from '../settings/integrationSettingsFetch';
import { createHooksFetcher } from '../settings/hooksFetch';
import { broadcastUiLanguage, loadUiLanguage } from '../ui/uiLanguage';
import { getWelcomeSuggestionText } from '../ui/mainProcessCopy';
import type { DesktopRuntime } from './desktopRuntime';
import { postWelcomeSuggestion } from './welcomeSuggestion';
import {
  createGlobalShortcutController,
  createGlobalShortcutStore,
} from './globalShortcutController';
import type { createUpdateUiManager } from './updateUi';
type LoggerLike = NonNullable<Parameters<typeof createExternalUrlOpener>[0]['logger']> & {
  event?: (name: string, payload: unknown, level?: string) => void;
  error?: (name: string, payload?: unknown) => void;
};

const MACOS_INITIAL_GLOBAL_SHORTCUT = 'Option+Space';
type FeatureRuntimeParams = {
  aiConnection: MainContext['aiConnection'];
  frontendDistIndex: string;
  localArtifactRoot: string;
  isDevRuntime: () => boolean;
  desktopRuntime: DesktopRuntime;
  notificationWindow: NotificationWindowApi;
  createOrchestrationWS: CreateOrchestrationWS;
  authCoordinator: ReturnType<typeof createAuthCoordinator>;
  localBackendAuthContextController: ReturnType<typeof createLocalBackendAuthContextController>;
  supabaseWiring: ReturnType<typeof createSupabaseWiring>;
  /** Bearer credential of the running local helper. Never reaches a renderer. */
  getLocalApiToken: () => string | null;
  updateUi: ReturnType<typeof createUpdateUiManager>;
  getMainWindow: () => BrowserWindow | null;
  /** Creates the main window, on `hashRoute` when given. */
  createMainWindow: (hashRoute?: string) => void;
  resolveUiSettingsPath: (userId: string | null) => string;
  getUiLanguage: () => UiLanguage;
  setUiLanguage: (language: UiLanguage) => void;
  logger: LoggerLike | null;
};
const ACTION_CONVERSATION_LATEST_PAGE_LIMIT = 25;
const execFileAsync = promisify(execFile);

function safely<T>(operation: () => T, fallback: T): T {
  try {
    return operation();
  } catch {
    return fallback;
  }
}

export function createDesktopFeatureRuntime(params: FeatureRuntimeParams) {
  let settingsScopeUserId: string | null = null;
  params.notificationWindow.setLocalOwnerIdGetter(params.supabaseWiring.getLocalOwnerId);
  const overlayPlacement = createOverlayPlacementStore({
    userDataDir: app.getPath('userData'),
    reportInvalid: (reason) => params.logger?.warn?.('OVERLAY_PLACEMENT_INVALID', { reason }),
  });
  params.notificationWindow.setOverlayPlacementGetter(overlayPlacement.get);
  const onboarding = createOnboardingStateStore({
    userDataDir: app.getPath('userData'),
    report: (reason) => params.logger?.warn?.('ONBOARDING_STATE_INVALID', { reason }),
  });
  // Suggestion panels that would open over first-run setup wait for it to finish; History
  // and the main window still receive them. They belong to the owner they arrived for.
  const heldPanels: string[] = [];
  const showNotification = (suggestionId: string): void => {
    if (onboarding.get().status === 'in_progress') heldPanels.push(suggestionId);
    else params.notificationWindow.showNotification(suggestionId);
  };
  const setOnboardingState = (state: OnboardingState): OnboardingState => {
    const saved = onboarding.set(state);
    if (saved.status !== 'completed') return saved;
    for (const suggestionId of heldPanels.splice(0)) {
      try {
        params.notificationWindow.showNotification(suggestionId);
      } catch (error) {
        // Setup is already saved as finished; the Suggestion stays in History.
        params.logger?.error?.('HELD_SUGGESTION_PANEL_ERR', { err: error });
      }
    }
    return saved;
  };
  const conversationOverlay = createConversationOverlayOwner({
    getRuntimeState: params.supabaseWiring.getRuntimeState,
    openOverlay: params.notificationWindow.openStandaloneConversationOverlay,
    destroyOverlay: params.notificationWindow.destroyOverlayWindow,
    bindActionToOverlay: params.notificationWindow.registerActionAssociation,
    resolveOverlayIdForAction: (actionId) =>
      params.notificationWindow.resolveOverlayId({ actionId }),
    hasOverlayWindow: params.notificationWindow.hasOverlayWindow,
    refreshAndResumeConversation: (actionId) =>
      orchestration.refreshAndResumeActionConversation(actionId),
    revealOverlay: params.notificationWindow.revealOverlayWindow,
    readCapturePermissions,
    // The main window is where the recording screen lives, and it reads the pending
    // request set just above — so a window the user closed is created rather than
    // sent to, and one already in front is told to re-read it.
    presentRecordingIntro: () =>
      presentRecordingIntro({
        getMainWindow: params.getMainWindow,
        createMainWindow: params.createMainWindow,
      }),
  });
  const shortcutController = createGlobalShortcutController({
    registry: globalShortcut,
    store: createGlobalShortcutStore(app.getPath('userData')),
    initialAccelerator: process.platform === 'darwin' ? MACOS_INITIAL_GLOBAL_SHORTCUT : null,
    onShortcut: () => {
      try {
        conversationOverlay.openNewConversationOverlay();
      } catch (error) {
        params.logger?.error?.('NEW_CONVERSATION_SHORTCUT_ERR', { err: error });
      }
    },
  });
  const resolveOverlayBootstrap = async (suggestionId: string) => {
    const normalizedSuggestionId = String(suggestionId || '').trim();
    return normalizedSuggestionId ? overlayBootstrapFetch(normalizedSuggestionId) : null;
  };
  const latestActionPageReader = createActionLatestPageReader((actionId) =>
    actions.readConversationPage({
      actionId,
      cursor: null,
      limit: ACTION_CONVERSATION_LATEST_PAGE_LIMIT,
    })
  );
  const getBackendPort = () => {
    const backendUrl = params.desktopRuntime.getBackendUrl();
    if (backendUrl === null) throw new Error('The local backend has no address yet.');
    return Number(new URL(backendUrl).port);
  };
  const browsers = createDesktopBrowsers({
    getBackendPort,
    applicationSupportDir: app.getPath('appData'),
    userDataDir: app.getPath('userData'),
    localArtifactRoot: params.localArtifactRoot,
    // `requestJson` is defined below; the responder calls it only once an operation arrives.
    postAnswer: (body) => requestJson({ method: 'POST', path: '/local/action-browser', body }),
    showUserBrowserWait: (wait) => orchestration.beginUserBrowserWait(wait),
    beginAppBrowserPage: (actionId) => orchestration.beginAppBrowserPage(actionId),
    logger: params.logger,
  });
  const orchestration = createOrchestrationManager({
    getRuntimeBackendUrl: params.desktopRuntime.getBackendUrl,
    notificationWindow: { ...params.notificationWindow, showNotification },
    createOrchestrationWS: params.createOrchestrationWS,
    getMainWindow: params.getMainWindow,
    getLocalApiToken: params.getLocalApiToken,
    getOwnerId: params.supabaseWiring.getLocalOwnerId,
    getRuntimeState: params.supabaseWiring.getRuntimeState,
    getUiLanguage: params.getUiLanguage,
    latestActionPages: latestActionPageReader,
    // `requestJson` is defined just below; the responder only calls it once a
    // capture request actually arrives, long after this module finished loading.
    respondToScreenCapture: createScreenCaptureResponder({
      getCaptureSettings: () => capturePrivacy.getCaptureSettings(),
      isCaptureEditing: () => screenshotSync.getCaptureEditing(),
      getCurrentSubjectId: () => getUserId(),
      localArtifactRoot: params.localArtifactRoot,
      postAnswer: (body) =>
        requestJson({ method: 'POST', path: '/local/action-screen-capture', body }),
      logger: params.logger,
    }),
    respondToBrowserOperation: browsers.respond,
    closeBrowserSession: browsers.close,
    showBrowserPageCheck: browsers.pageViewer.checked,
    logger: params.logger,
  });
  const localBackendClient = createLocalBackendClient({
    getRuntimeBackendUrl: params.desktopRuntime.getBackendUrl,
    getLocalApiToken: params.getLocalApiToken,
    getRuntimeState: params.supabaseWiring.getRuntimeState,
  });
  const requestJson = localBackendClient.requestJson;
  const actionReadState = createActionReadState({ userDataDir: app.getPath('userData') });
  const historyFetch = createHistoryFetcher({
    requestJson,
    getRuntimeState: params.supabaseWiring.getRuntimeState,
    getCompletionUnreadSnapshot: actionReadState.snapshotCompletionUnread,
  });
  const historyReadItem = createHistoryItemReader({ requestJson });
  const historyDeleteItem = createHistoryItemDeleter({
    requestJson,
    closeConversationWindow: ({ kind, id }) => {
      const overlayId = params.notificationWindow.resolveOverlayId(
        kind === 'conversation' ? { actionId: id } : { suggestionId: id }
      );
      if (overlayId) params.notificationWindow.destroyOverlayWindow(overlayId);
    },
  });
  const overlayBootstrapFetch = createOverlayBootstrapFetcher({ requestJson });
  const getUserId = () => params.supabaseWiring.getLocalOwnerId();
  const actionApprovalDecisionFetch = createActionApprovalDecisionFetcher({
    requestJson,
    getUserId,
  });
  const actions = createActionFetcher({ requestJson, getUserId });
  const workspaceSettingsFetch = createWorkspaceSettingsFetcher({ requestJson, getUserId });
  // Since Electron 43 a dialog without defaultPath always opens in Downloads and the OS no
  // longer restores the last-visited folder, so the picker reopens where the last pick was.
  let lastWorkspaceFolderParent: string | undefined;
  const selectWorkspaceFolder = async (): Promise<{ canceled: boolean; path: string | null }> => {
    // getAllWindows() lists the newest window first, which can be a hidden overlay;
    // a dialog parented to it would show that overlay.
    const mainWindow = params.getMainWindow();
    const options: Electron.OpenDialogOptions = {
      properties: ['openDirectory'],
      defaultPath: lastWorkspaceFolderParent,
    };
    const result = mainWindow
      ? await dialog.showOpenDialog(mainWindow, options)
      : await dialog.showOpenDialog(options);
    if (result.canceled || result.filePaths.length === 0) return { canceled: true, path: null };
    lastWorkspaceFolderParent = path.dirname(result.filePaths[0]);
    // Resolved as the local backend resolves a folder's canonical_real_path, so the renderer can
    // tell a folder that is already registered: registering it again replaces its links.
    return { canceled: false, path: await realpath(result.filePaths[0]) };
  };
  const chooseApp = async (): Promise<string | null> => {
    const mainWindow = params.getMainWindow();
    // An app is a bundle macOS shows as one file; the filter lists nothing else.
    const options: Electron.OpenDialogOptions = {
      properties: ['openFile'],
      defaultPath: '/Applications',
      filters: [{ name: 'Applications', extensions: ['app'] }],
    };
    const result = mainWindow
      ? await dialog.showOpenDialog(mainWindow, options)
      : await dialog.showOpenDialog(options);
    return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0];
  };
  const openExternalUrl = createExternalUrlOpener({
    isDevRuntime: params.isDevRuntime,
    webAppOrigin: params.desktopRuntime.config?.web_app_origin ?? null,
    logger: params.logger,
  });
  const capturePrivacy = createCapturePrivacyManager({
    userDataDir: app.getPath('userData'),
    initialUserId: null,
    resolveAppBundleId: resolveInstalledAppBundleId,
  });
  const screenshotSync = createScreenshotSyncManager({
    isMac: process.platform === 'darwin',
    userDataDir: app.getPath('userData'),
    getMainWindow: params.getMainWindow,
    isBackendRuntimeReady: () => params.supabaseWiring.getLocalOwnerId() !== null,
    getManifestPath: params.desktopRuntime.getAppRuntimeManifestPath,
    // A start asks for the first permission it is missing, as the setup checklist does.
    requestPermissions: (missing) => askForCapturePermission(missing[0]),
    holdsScreenRecording,
    readSource: (userId) =>
      requestJson({
        path: `/v1/agents/users/${encodeURIComponent(userId)}/context-source`,
        method: 'GET',
        timeoutMs: 10_000,
      }),
    transitionSource: (userId, body) =>
      requestJson({
        path: `/v1/agents/users/${encodeURIComponent(userId)}/context-source/transitions`,
        method: 'POST',
        body,
        timeoutMs: 10_000,
      }),
    containSource: async () => {
      const result = await params.localBackendAuthContextController.containRuntime();
      if (!result.contained) throw new Error(result.reason);
    },
    capturePrivacy,
    onCaptureStatusChanged: () => void params.updateUi.refreshCaptureStatus(),
    onMeetingCallChanged: (call) => {
      const mainWindow = params.getMainWindow();
      if (mainWindow && !mainWindow.isDestroyed())
        mainWindow.webContents.send('meeting:callChanged', call);
      params.updateUi.setMeetingCall(call);
      try {
        params.notificationWindow.setMeetingConsent(call);
      } catch (error) {
        // The tray and the main window still offer the call.
        params.logger?.error?.('MEETING_CONSENT_CHIP_ERR', { err: error });
      }
    },
    // The runtime greets only an owner who has no data yet, so every start may ask — during
    // setup too, so the runtime decides before anything is recorded.
    onRecordingStarted: (userId) => {
      const { accelerator, failure } = shortcutController.getState();
      // A failure means the accelerator is configured but not registered: it would not work.
      const answer = getWelcomeSuggestionText(params.getUiLanguage(), failure ? null : accelerator);
      postWelcomeSuggestion({ requestJson, userId, answer }).catch((error: unknown) => {
        params.logger?.error?.('WELCOME_SUGGESTION_ERR', { err: error });
      });
    },
  });
  const rebuildMenus = () =>
    safely(() => {
      params.updateUi.rebuildTrayMenu();
      params.updateUi.rebuildAppMenu();
    }, undefined);
  /**
   * Recording that actually started proves macOS granted the permissions the gate
   * reads, so a conversation the gate deferred reaches its window here too: a start
   * made from the tray is preceded by no gate read, and the one the recording screen
   * makes is followed by the "later" that drops the request. A failure to open it
   * must not fail the start the user asked for.
   */
  const startScreenshots = async (): Promise<RecordingStartResult> => {
    const result = await screenshotSync.start();
    if (result === 'started') safely(conversationOverlay.openPendingRequest, undefined);
    return result;
  };

  const applyLocalOwner = (owner: LocalOwner): void => {
    const userId = owner.kind === 'account' ? owner.id : null;
    conversationOverlay.onOwnerChanged(owner.id);
    settingsScopeUserId = userId;
    const scopedCaptureSettings = capturePrivacy.setSettingsScope(userId);
    screenshotSync.setOwner(owner);
    const language = loadUiLanguage(params.resolveUiSettingsPath(userId), app.getLocale());
    params.setUiLanguage(language);
    broadcastUiLanguage(BrowserWindow.getAllWindows(), language);
    try {
      const win = params.getMainWindow();
      if (win && !win.isDestroyed()) {
        win.webContents.send('privacy:captureSettingsUpdated', scopedCaptureSettings);
      }
    } catch (error) {
      console.error('Failed to broadcast scoped capture settings:', error);
    }
    rebuildMenus();
    actionReadState.setSubject(owner.id);
  };

  const registerMainIpc = (): MainIpcRuntime =>
    startMainIpcRuntime({
      notificationWindow: params.notificationWindow,
      context: {
        ipcMain,
        aiConnection: params.aiConnection,
        getMainWindow: params.getMainWindow,
        createMainWindow: params.createMainWindow,
        openNewConversationOverlay: conversationOverlay.openNewConversationOverlay,
        openActionConversationOverlay: conversationOverlay.openActionConversationOverlay,
        getAllWindows: () => BrowserWindow.getAllWindows(),
        isDevRuntime: params.isDevRuntime,
        frontendDistIndex: params.frontendDistIndex,
        recordSecurityEvent: (name, metadata, level) =>
          params.logger?.event?.(name, metadata, level),
        saveLoginState: (isLoggedIn) => saveUserState(app.getPath('userData'), Boolean(isLoggedIn)),
        getSupabaseSessionManager: params.supabaseWiring.getSessionManager,
        getSupabaseSessionInitializationStatus: params.supabaseWiring.getInitializationStatus,
        getRuntimeState: params.supabaseWiring.getRuntimeState,
        signOut: params.supabaseWiring.signOut,
        startBrowserLogin: params.authCoordinator.startBrowserLogin,
        historyFetch,
        historyDeleteItem,
        historyReadItem,
        markCompletionViewed: (request) => {
          actionReadState.markCompletionViewed(request);
          broadcastHistoryChanged(params.getMainWindow(), { source: 'read_state' });
        },
        actionFiles: {
          open: ({ path }) => shell.showItemInFolder(path),
          openInApp: (realPath) => shell.openPath(realPath),
          runFile: async (file, args, options) =>
            (await execFileAsync(file, [...args], { ...options, encoding: 'utf8' })).stdout,
          chooseApp,
          renderHtml: browsers.htmlPreviewPdfs.render,
          readCommentary: createActionCommentaryPreview({
            client: localBackendClient,
            getUserId,
            pdfs: browsers.htmlPreviewPdfs,
          }),
        },
        clipboard: { writeText: (text) => clipboard.writeText(text) },
        browserView: browsers.pageViewer,
        update: {
          getReadyNotice: params.updateUi.getReadyNotice,
          restartToUpdate: params.updateUi.restartToUpdate,
        },
        actions: {
          ...actions,
          ...createActionFeedbackFetcher({ client: localBackendClient, getUserId }),
          readConversationPage: (request) =>
            request.cursor === null && request.limit === ACTION_CONVERSATION_LATEST_PAGE_LIMIT
              ? latestActionPageReader.read(request.actionId).then(({ page }) => page)
              : actions.readConversationPage(request),
          getCurrentSubjectId: getUserId,
          resolveOverlayIdForSender: params.notificationWindow.resolveOverlayIdForSender,
          registerActionAssociation: params.notificationWindow.registerActionAssociation,
          refreshActionConversation: orchestration.refreshActionConversation,
          refreshAndResumeActionConversation: orchestration.refreshAndResumeActionConversation,
          whenRunEnds: orchestration.whenRunEnds,
          openUserBrowser: (browser, kind) => openUserBrowser(browser, kind, runCommand),
        },
        chat: {
          ...createChatFetcher({ requestJson, getUserId }),
          getTurnState: orchestration.getChatTurnState,
        },
        todos: createTodoFetcher({ requestJson, getUserId, readState: actionReadState }),
        suggestionRatings: createSuggestionRatingFetcher({ requestJson, getUserId }),
        todoImports: createTodoImportFetcher({ requestJson, getUserId }),
        integrations: createIntegrationSettingsFetcher({ requestJson, getUserId }),
        hooks: createHooksFetcher({ requestJson, getUserId }),
        actionImages: {
          localArtifactRoot: params.localArtifactRoot,
          decodeImageDimensions: (bytes) => {
            const decoded = nativeImage.createFromBuffer(bytes);
            if (decoded.isEmpty()) return null;
            const { width, height } = decoded.getSize();
            return { widthPx: width, heightPx: height };
          },
          revealInFolder: (absolutePath) => shell.showItemInFolder(absolutePath),
        },
        getUiSettingsPath: () => params.resolveUiSettingsPath(settingsScopeUserId),
        getUiLanguage: params.getUiLanguage,
        setUiLanguage: (language) => {
          params.setUiLanguage(language);
          rebuildMenus();
        },
        getGlobalShortcutState: shortcutController.getState,
        setGlobalShortcutAccelerator: (accelerator) => {
          const result = shortcutController.changeShortcut(accelerator);
          // The tray menu displays the accelerator, so it must not keep showing the old keys.
          if (result.ok) rebuildMenus();
          return result;
        },
        overlayPlacement,
        agentsMd: createAgentsMdFile(app.getPath('home')),
        workspaceSettingsGet: workspaceSettingsFetch.get,
        workspaceSettingsGetReadAccessScope: workspaceSettingsFetch.getReadAccessScope,
        workspaceSettingsGetCommandNetwork: workspaceSettingsFetch.getCommandNetwork,
        workspaceSettingsUpdateCommandNetwork: workspaceSettingsFetch.updateCommandNetwork,
        workspaceSettingsCreateOrganization: workspaceSettingsFetch.createOrganization,
        workspaceSettingsUpdateOrganization: workspaceSettingsFetch.updateOrganization,
        workspaceSettingsCreateProject: workspaceSettingsFetch.createProject,
        workspaceSettingsRenameProject: workspaceSettingsFetch.renameProject,
        workspaceSettingsCreateFolder: workspaceSettingsFetch.createFolder,
        workspaceSettingsReorderProjects: workspaceSettingsFetch.reorderProjects,
        workspaceSettingsDeleteOrganization: workspaceSettingsFetch.deleteOrganization,
        workspaceSettingsDeleteProject: workspaceSettingsFetch.deleteProject,
        workspaceSettingsDeleteFolder: workspaceSettingsFetch.deleteFolder,
        workspaceSettingsUpdateProjectLinks: workspaceSettingsFetch.updateProjectLinks,
        workspaceSettingsUpdateFolderLinks: workspaceSettingsFetch.updateFolderLinks,
        workspaceSettingsUpdateReadAccessScope: workspaceSettingsFetch.updateReadAccessScope,
        workspaceSettingsSelectFolder: selectWorkspaceFolder,
        workspaceSettingsOpenFolder: (folderId) =>
          openRegisteredWorkspaceFolder(folderId, {
            getSettings: workspaceSettingsFetch.get,
            openPath: (realPath) => shell.openPath(realPath),
          }),
        screenshotSync,
        startScreenshots,
        readCaptureGateState: conversationOverlay.readGateState,
        dismissRecordingIntro: conversationOverlay.dismissIntro,
        askForCapturePermission,
        openCapturePermissionSettings,
        readCapturePermissionRequired: params.updateUi.readPermissionRequired,
        isMeetingConsentChip: params.notificationWindow.isMeetingConsentChip,
        onboarding: { getState: onboarding.get, setState: setOnboardingState },
        capturePrivacy,
        readAppIcon: readAppIconDataUrl,
        onCaptureSettingsChanged: () => void params.updateUi.refreshCaptureStatus(),
        openExternalUrl,
        wsSend: orchestration.sendFromRenderer,
        wsAcceptAction: orchestration.acceptAction,
        wsGetStatus: () => ({ status: orchestration.isConnected() ? 'connected' : 'disconnected' }),
        enqueueResumeRequest: (payload) => orchestration.enqueueResumeRequest(payload),
        resolveOverlayBootstrap,
        adoptSuggestionSnapshot: orchestration.adoptSuggestionSnapshot,
        recordSuggestionReply: orchestration.recordSuggestionReply,
        submitApprovalDecision: async (payload) => {
          const subjectId = getUserId();
          if (subjectId === null) throw new Error('Missing authenticated user id.');
          return await submitActionApprovalDecision(payload, {
            submitDecision: actionApprovalDecisionFetch,
            enqueueResumeRequest: orchestration.enqueueResumeRequest,
            isResultCurrent: () => getUserId() === subjectId,
            onDecisionSettled: (identity) => orchestration.handleApprovalDecisionSettled(identity),
          });
        },
        createNotificationIpcHandlers: params.notificationWindow.createNotificationIpcHandlers,
      },
    });

  return {
    applyLocalOwner,
    /** When the backend generation ends: everything the browser holds for it goes. */
    closeBrowserSessions: () => {
      browsers.closeAll();
      clearBrowserArtifacts(params.localArtifactRoot);
    },
    prepareOwnerChange: () => {
      // The helper keeps running, so no close for the old owner's sessions will arrive. Their
      // artifacts stay: the same backend may still be reading one.
      browsers.closeAll();
      params.notificationWindow.clearForOwnerChange();
      heldPanels.length = 0;
      conversationOverlay.onOwnerChanged(null);
      latestActionPageReader.clear();
      orchestration.resetActionLive();
      actionReadState.setSubject(null);
      return screenshotSync.pause('signed_out');
    },
    pauseCapture: screenshotSync.pause,
    restoreCaptureRecorder: async () => {
      try {
        await screenshotSync.restoreRecorder();
      } finally {
        // Conversation entry requires OS permission, not a running recorder.
        conversationOverlay.readGateState();
      }
    },
    disconnectOrchestration: orchestration.disconnect,
    ensureOrchestrationConnected: orchestration.ensureConnected,
    getCaptureStatusSnapshot: screenshotSync.getCaptureStatusSnapshot,
    getCurrentSubjectId: getUserId,
    getGlobalShortcutState: shortcutController.getState,
    initializeGlobalShortcut: shortcutController.initialize,
    openNewConversationOverlay: conversationOverlay.openNewConversationOverlay,
    readActionConversationPage: actions.readConversationPage,
    readRenderedPdf: browsers.htmlPreviewPdfs.readRendered,
    resolveOverlayBootstrap,
    reconnectOrchestration: orchestration.reconnect,
    registerMainIpc,
    startScreenshots,
    stopScreenshots: screenshotSync.stop,
    recordCall: (callId: string) => screenshotSync.meeting.record(callId),
    stopCall: (callId: string) => screenshotSync.meeting.stop(callId),
  };
}
