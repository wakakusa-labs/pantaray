/**
 * IPC チャンネルの許可リスト（Single Source of Truth）
 *
 * 目的:
 * - preload / main の双方で「許可するIPCチャンネル」を単一定義し、ズレを防ぐ。
 * - 変更時は必ずテストで差分検知できるようにする。
 */

export const validSendChannels = [
  'resize-notification-window',
  'notification-action-accept',
  'notification-hide',
  'overlay:recordInteraction',
  'overlay:dragStart',
  'overlay:dragMove',
  'overlay:dragEnd',
  'overlay:openWorkspaceSettings',
  'open-external-url',
  // WebSocket bridge (connect/disconnect は main に統一のため未公開)
  'ws:send',
] as const;

export const validReceiveChannels = [
  'aiConnection:changed',
  // Auth state (main SSOT)
  'auth:stateChanged',
  // History realtime hint (main SSOT)
  'history:changed',
  // WebSocket bridge
  'ws:event',
  'ws:status',
  'overlay:snapshot',
  'overlay:focusComposer',
  'action:conversationUpdated',
  // Main window only: a suggestion record main holds changed, or is about to be cleared
  'suggestion:snapshot',
  // Main window only: an item appended to the user's chat, and whether a turn is answering
  'chat:itemAppended',
  'chat:turnState',
  // The user's TODOs changed; the main window's screen, and an Overlay's deletion request, read again
  'todos:changed',
  // Main window only: select this work in History (a task a panel started)
  'history:showItem',
  // A task's shared draft as another window changed it
  'action:draftChanged',
  // Screenshot status change notification
  'screenshot:statusChanged',
  // Capture allowlist settings update
  'privacy:captureSettingsUpdated',
  // Capture gate: re-read it now (main brought this window forward)
  'recording:gateStateChanged',
  // Main window only: whether the recorder waits on a macOS permission
  'recording:permissionRequiredChanged',
  // Main window only: the call the recorder offers or transcribes changed
  'meeting:callChanged',
  // UI language change
  'ui:languageChanged',
  // A downloaded update became ready: re-read the notice
  'update:readyNoticeChanged',
  // Main window only: the app's page an Action works on, to the window that watches it
  'browserView:update',
] as const;

export const validInvokeChannels = [
  'aiConnection:getState',
  'aiConnection:update',
  'window:getPosition',
  'window:move',
  'window:close',
  'auth:confirmationComplete',
  'auth:saveLoginState',
  // Auth state (main SSOT)
  'auth:getState',
  'auth:signOut',
  // Browser login start (PKCE attempt)
  'auth:startBrowserLogin',
  // Main window only: connected external apps' permissions
  'integrations:getStatus',
  'integrations:setAccountAccess',
  'integrations:listAccountTools',
  'integrations:setToolBlocked',
  'integrations:connect',
  'integrations:reconnect',
  'integrations:disconnect',
  'integrations:getConnectionState',
  // Main window only: the schedules Actions set up, and their switches
  'hooks:list',
  'hooks:setEnabled',
  'shortcut:getState',
  'shortcut:setAccelerator',
  'overlayPlacement:get',
  'overlayPlacement:set',
  // Main window only: ~/.pantaray/AGENTS.md, whose path main fixes
  'agentsMd:read',
  'agentsMd:write',
  'workspaceSettings:get',
  'workspaceSettings:getReadAccessScope',
  'workspaceSettings:getCommandNetwork',
  'workspaceSettings:updateCommandNetwork',
  'workspaceSettings:createOrganization',
  'workspaceSettings:updateOrganization',
  'workspaceSettings:createProject',
  'workspaceSettings:renameProject',
  'workspaceSettings:createFolder',
  'workspaceSettings:reorderProjects',
  'workspaceSettings:deleteOrganization',
  'workspaceSettings:deleteProject',
  'workspaceSettings:deleteFolder',
  'workspaceSettings:updateProjectLinks',
  'workspaceSettings:updateFolderLinks',
  'workspaceSettings:updateReadAccessScope',
  'workspaceSettings:selectFolder',
  'workspaceSettings:openFolder',
  'actionFile:open',
  // Main window: preview a file an Action names, or open it in its default app or another
  'actionFile:read',
  'actionFile:readCommentary',
  'actionFile:openInApp',
  'actionFile:openWithApp',
  'actionFile:reveal',
  'actionFile:quickLook',
  // Overlay copy buttons: written by main, so a window without focus still copies.
  'clipboard:writeText',
  'action:submitMessage',
  'action:resume',
  // Withdraw a message no run has taken yet
  'action:withdrawMessage',
  // Main window: show an Action in place (refresh and live resume, no window)
  'action:openConversation',
  // Both windows: stop the run they show
  'action:stop',
  // Both windows: bring the browser an Action waits on to the front
  'action:openUserBrowser',
  // Both windows: stop the run and resume it with the messages waiting for it
  'action:sendNow',
  // Main window only: watch, view only, the app's page an Action works on, and stop watching
  'browserView:watch',
  'browserView:unwatch',
  // Composer image attachments (write) and "reveal in Finder" for a stored image
  'action:attachImage',
  'actionImage:reveal',
  // Composer document attachments: stage a file, or discard one the user removed
  'action:attachFile',
  'action:discardAttachment',
  'action:readConversationPage',
  'action:readToolOutputPage',
  'action:readFeedbackResult',
  'action:downloadFeedbackFile',
  'action:discardFeedbackResult',
  // The single chat (main window only)
  'chat:sendMessage',
  'chat:listItems',
  'chat:retryTurn',
  'chat:getTurnState',
  // The TODO list and its progress (main window only, but the panel adds one)
  'todos:list',
  'todos:listReady',
  'todos:readReadyFile',
  'todos:adoptReady',
  'todos:discardReady',
  'todos:readAdoptedFileName',
  'todos:downloadAdoptedFile',
  'todos:create',
  'todos:setCheck',
  'todos:setDue',
  'todos:setStart',
  'todos:setPlace',
  'todos:delete',
  'todos:answerDeletion',
  'todos:readDeletionRequest',
  'todos:reply',
  'todos:restore',
  'todos:listDeleted',
  'todos:progress',
  'todos:setGoal',
  'todos:clearGoal',
  'todos:addProgressRecord',
  'todos:deleteProgressRecord',
  // A TODO import's draft (main window only)
  'todoImports:start',
  'todoImports:listOpen',
  'todoImports:read',
  'todoImports:write',
  'todoImports:register',
  'todoImports:cancel',
  // Main window: read a suggestion into main's record without opening a panel
  'suggestion:read',
  // Both windows: the user's rating of a suggestion they read
  'suggestion:readRating',
  'suggestion:rate',
  // Suggestion history (main SSOT)
  'history:fetch',
  'history:markCompletionViewed',
  'history:deleteItem',
  'history:readItem',
  'history:openNewConversation',
  'history:openConversation',
  'screenshot:getStatus',
  'screenshot:start',
  'screenshot:stop',
  // Capture gate: does macOS grant the recorder its permissions, and is a
  // conversation waiting on them.
  'recording:getGateState',
  'recording:dismissIntro',
  'recording:getPermissions',
  'recording:askForPermission',
  'recording:openPermissionSettings',
  'recording:getPermissionRequired',
  // Call transcription: the offered call, the user's answer, and its settings
  'meeting:getCall',
  'meeting:getAvailability',
  'meeting:getSettings',
  'meeting:record',
  'meeting:stop',
  'meeting:decline',
  'meeting:prepare',
  'meeting:updateSettings',
  // Main window only: first-run setup progress
  'onboarding:getState',
  'onboarding:setState',
  'ws:getStatus',
  // UI language (SSOT)
  'ui:getLanguage',
  'ui:setLanguage',
  // Update ready notice (main window)
  'update:getReadyNotice',
  'update:restartToUpdate',
  // Recording filter (apps / websites, exclude or include-only)
  'privacy:getCaptureSettings',
  'privacy:updateCaptureSettings',
  'privacy:listInstalledApps',
  // IDE file rules
  'privacy:getIdeFileRules',
  'privacy:updateIdeFileRules',
  // 編集モード（全アプリのキャプチャを一時停止）
  'privacy:setCaptureEditing',
  'ws:acceptAction',
  'overlay:submitApprovalDecision',
  // Main window → panel: a suggestion opens small
  'history:openOverlay',
  // Panel → main window: the panel closes and the main window opens its Action or suggestion
  'overlay:openTask',
  // Shared task drafts, for every composer that shows a task
  'action:openDraft',
  'action:updateDraft',
  'action:closeDraft',
] as const;

export type ValidSendChannel = (typeof validSendChannels)[number];
export type ValidReceiveChannel = (typeof validReceiveChannels)[number];
export type ValidInvokeChannel = (typeof validInvokeChannels)[number];
