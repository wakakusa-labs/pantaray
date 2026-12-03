const { BrowserWindow, screen } = require('electron');
const { createOverlayActivationTracker } = require('./overlay_activation_tracker');
const { createOverlayDragController } = require('./overlay_drag_controller');
const { createAuxiliaryWindowIpcSecurity } = require('./auxiliary_window_ipc_security');
const {
  createNotificationIpcHandlerFactory,
  resizeOverlayWindow,
} = require('./notification_window_ipc');
const {
  createOverlayWindowFactory,
  applyOverlayShellMode,
  moveOverlayWindowToCell,
  showInteractiveOverlayWindow,
} = require('./overlay_window_factory');
const { normalizeId, createOverlayAssociations } = require('./overlay_associations');

const overlayWindows = new Map(); // key: suggestionId, value: BrowserWindow
let lastOverlayId = null;
const overlayState = new Map(); // id -> { ready, queue, shellMode }
const overlaySnapshotPayloads = new Map(); // id -> latest overlay:snapshot payload
// Overlay ids whose window this app opened for one conversation. Their close
// control destroys the window instead of hiding it, so a session cannot
// accumulate invisible conversation renderers.
const conversationOverlayIds = new Set();
let getUiLanguage = null;
let getOverlayPlacements = null;
let getActionLiveSnapshot = null;
let getLocalOwnerId = null;
let ownerGeneration = 0;

const PASSIVE_SHELL_MODE = 'passive';
const INTERACTIVE_SHELL_MODE = 'interactive';
const overlayActivationTracker = createOverlayActivationTracker();
const overlayDragController = createOverlayDragController({
  BrowserWindow,
  screen,
  activationTracker: overlayActivationTracker,
});
const auxiliaryWindowIpcSecurity = createAuxiliaryWindowIpcSecurity();
const {
  registerProcessAssociation,
  registerActionAssociation,
  adoptActionAssociation,
  cleanupMappingsForSuggestion,
  cleanupMappingsForProcess,
  cleanupMappingsForAction,
  clearActionAssociations,
  clearAllAssociations,
  resolveOverlayId,
  dispatchEventToOverlay,
} = createOverlayAssociations({ overlayWindows, hasOverlayWindow, sendToOverlay });
const overlayWindowFactory = createOverlayWindowFactory({
  getUiLanguage: currentUiLanguage,
  registerWindow: (win) => auxiliaryWindowIpcSecurity.registerWindow('overlay', win),
});

function setUiLanguageGetter(getter) {
  if (typeof getter !== 'function') {
    throw new Error('setUiLanguageGetter requires a function.');
  }
  getUiLanguage = getter;
}

function setOverlayPlacementGetter(getter) {
  if (typeof getter !== 'function') {
    throw new Error('setOverlayPlacementGetter requires a function.');
  }
  getOverlayPlacements = getter;
}

function overlayCellFor(placementKind) {
  if (!getOverlayPlacements) {
    throw new Error('Overlay placement getter is required before creating overlay windows.');
  }
  return getOverlayPlacements()[placementKind];
}

// A conversation with an Action is one reopened from History (its list or its chat); a new
// one is started by the user.
function standalonePlacementKind(actionId) {
  return actionId ? 'history' : 'started';
}

// The cell and stack slot each window was last placed in.
const overlayWindowSlots = new WeakMap();

// Suggestions and History windows take the lowest free slot of their cell's stack, so the two
// never open exactly on top of each other when they share a cell (by default, the top-right).
// A slot is held by a window in that cell that is shown or still waiting to be shown; a closed
// (hidden) one frees it. A task the user starts always opens in its cell itself.
function stackPlacement(placementKind) {
  const cell = overlayCellFor(placementKind);
  if (placementKind === 'started') return { cell, stackIndex: 0 };
  const heldSlots = new Set();
  for (const [id, win] of overlayWindows) {
    const placed = overlayWindowSlots.get(win);
    if (
      placed &&
      placed.cell.row === cell.row &&
      placed.cell.column === cell.column &&
      !win.isDestroyed() &&
      (win.isVisible() || awaitsFirstShow(overlayState.get(id)))
    ) {
      heldSlots.add(placed.stackIndex);
    }
  }
  let stackIndex = 0;
  while (heldSlots.has(stackIndex)) stackIndex += 1;
  return { cell, stackIndex };
}

// A closed Suggestion is hidden, not destroyed, so reopening it from History reuses its window;
// a hidden window opens where its new kind opens, and a visible one stays where the user sees it.
function placeHiddenOverlayWindow(win, placementKind) {
  if (win.isVisible()) return;
  const placement = stackPlacement(placementKind);
  moveOverlayWindowToCell(win, placement.cell, placement.stackIndex);
  overlayWindowSlots.set(win, placement);
  resizeOverlayWindow(screen, win, win.getBounds().height);
}

function setActionLiveSnapshotGetter(getter) {
  if (typeof getter !== 'function') {
    throw new Error('setActionLiveSnapshotGetter requires a function.');
  }
  getActionLiveSnapshot = getter;
}

function currentUiLanguage() {
  if (!getUiLanguage) {
    throw new Error('UI language getter is required before creating overlay windows.');
  }
  const language = getUiLanguage();
  if (language !== 'en' && language !== 'ja') {
    throw new Error('UI language getter returned an invalid value.');
  }
  return language;
}

function getOverlayRuntimeState(id) {
  const normalizedId = normalizeId(id);
  if (!normalizedId) return null;
  const existing = overlayState.get(normalizedId);
  if (existing) {
    return existing;
  }
  const created = {
    ready: false,
    readyToShow: false,
    // An Action's conversation window stays hidden until its conversation is laid out.
    awaitsLayout: false,
    queue: [],
    shellMode: PASSIVE_SHELL_MODE,
    // The main window opened this panel for its suggestion; every snapshot it is sent says so.
    openedFromMainWindow: false,
  };
  overlayState.set(normalizedId, created);
  return created;
}

// Not shown yet: still loading, or waiting for its conversation to be laid out.
function awaitsFirstShow(runtime) {
  return Boolean(runtime) && (!runtime.readyToShow || runtime.awaitsLayout);
}

function setLocalOwnerIdGetter(getter) {
  if (typeof getter !== 'function') throw new TypeError('Local owner getter is required.');
  getLocalOwnerId = getter;
}

function readOwnerScope() {
  const ownerId = getLocalOwnerId?.();
  if (!ownerId) throw new Error('Local owner is unavailable.');
  return { ownerId, generation: ownerGeneration };
}

function isOwnerScopeCurrent(scope) {
  return scope.generation === ownerGeneration && scope.ownerId === getLocalOwnerId();
}

function clearForOwnerChange() {
  ownerGeneration += 1;
  for (const win of overlayWindows.values()) {
    if (!win.isDestroyed()) win.destroy();
  }
  overlayWindows.clear();
  overlayState.clear();
  overlaySnapshotPayloads.clear();
  clearAllAssociations();
  conversationOverlayIds.clear();
  lastOverlayId = null;
}

function findOverlayIdByWindow(targetWin) {
  if (!targetWin) return null;
  for (const [id, win] of overlayWindows.entries()) {
    if (win === targetWin) {
      return id;
    }
  }
  return null;
}

function resolveOverlayIdForSender(sender) {
  if (!sender) return null;
  for (const [id, win] of overlayWindows.entries()) {
    if (!win.isDestroyed() && win.webContents === sender) return id;
  }
  return null;
}

function flushOverlayQueue(id) {
  const normalizedId = normalizeId(id);
  if (!normalizedId) return;
  const win = overlayWindows.get(normalizedId);
  const runtime = overlayState.get(normalizedId);
  if (!win || !runtime || !runtime.ready || win.isDestroyed()) return;
  const pending = runtime.queue.slice();
  runtime.queue = [];
  for (const message of pending) {
    try {
      win.webContents.send(message.channel, message.payload);
    } catch {}
  }
}

// The panel's snapshot as sent: main's latest one, marked when the main window opened the panel.
function overlaySnapshotFor(runtime, payload) {
  return runtime.openedFromMainWindow ? { ...payload, openedFromMainWindow: true } : payload;
}

function deliverOverlayState(id, win, runtime) {
  runtime.ready = true;
  const payload = overlaySnapshotPayloads.get(id);
  if (payload) {
    try {
      win.webContents.send('overlay:snapshot', overlaySnapshotFor(runtime, payload));
    } catch {}
  }
  flushOverlayQueue(id);
  const actionId = normalizeId(payload?.snapshot?.actionId);
  const snapshot = actionId && getActionLiveSnapshot?.(actionId);
  if (snapshot)
    enqueueOverlayMessage(id, 'action:conversationUpdated', { kind: 'action_updated', snapshot });
}

function enqueueOverlayMessage(id, channel, payload) {
  const normalizedId = normalizeId(id);
  if (!normalizedId) return;
  const runtime = getOverlayRuntimeState(normalizedId);
  if (!runtime) return;
  if (runtime.ready) {
    const win = overlayWindows.get(normalizedId);
    if (win && !win.isDestroyed()) {
      try {
        win.webContents.send(channel, payload);
        return;
      } catch {}
    }
  }
  runtime.queue.push({ channel, payload });
}

function createMappedOverlayWindow(id, options) {
  const runtime = getOverlayRuntimeState(id);
  if (!runtime) return null;
  if (options.conversation) conversationOverlayIds.add(id);
  const placement = stackPlacement(options.placementKind);
  const win = overlayWindowFactory.createConversationOverlayWindow({
    actionId: options.actionId ?? null,
    cell: placement.cell,
    entryMode: options.entryMode,
    stackIndex: placement.stackIndex,
    interactive: options.interactive,
    onDidFinishLoad: () => {
      if (overlayWindows.get(id) !== win || win.isDestroyed()) return;
      deliverOverlayState(id, win, runtime);
    },
    onReadyToShow: () => {
      if (overlayWindows.get(id) !== win || win.isDestroyed()) return;
      runtime.readyToShow = true;
      options.onReadyToShow(win, runtime);
    },
    onClosed: () => {
      overlayDragController.clearForWindow(win);
      overlayActivationTracker.unregisterOverlayWindow(win);
      if (overlayWindows.get(id) !== win) return;
      overlayWindows.delete(id);
      if (lastOverlayId === id) lastOverlayId = null;
      overlayState.delete(id);
      conversationOverlayIds.delete(id);
      cleanupMappingsForSuggestion(id);
    },
  });
  overlayWindows.set(id, win);
  overlayWindowSlots.set(win, placement);
  overlayActivationTracker.registerOverlayWindow(win);
  lastOverlayId = id;
  return win;
}

function createHistoryOverlayWindow(id) {
  const runtime = getOverlayRuntimeState(id);
  if (!runtime) return null;
  runtime.shellMode = INTERACTIVE_SHELL_MODE;
  return createMappedOverlayWindow(id, {
    interactive: true,
    placementKind: 'history',
    onReadyToShow: (win) => showInteractiveOverlayWindow(win),
  });
}

// A window opened for an existing Action first paints before its conversation is read, as a
// bare header that grows once the conversation arrives. It is shown only when its renderer
// reports the conversation laid out at its final size, or when main gives up on the read.
function createStandaloneConversationOverlayWindow(id, actionId) {
  const runtime = getOverlayRuntimeState(id);
  if (!runtime) return null;
  runtime.shellMode = INTERACTIVE_SHELL_MODE;
  runtime.awaitsLayout = Boolean(actionId);
  return createMappedOverlayWindow(id, {
    actionId,
    conversation: true,
    entryMode: 'standalone',
    interactive: true,
    placementKind: standalonePlacementKind(actionId),
    onReadyToShow: (win, state) => {
      if (!state.awaitsLayout) showInteractiveOverlayWindow(win);
    },
  });
}

/** Shows a conversation window that waited for its layout; any other window is left as it is. */
function revealOverlayWindow(id) {
  const normalizedId = normalizeId(id);
  const runtime = normalizedId ? overlayState.get(normalizedId) : null;
  if (!runtime?.awaitsLayout) return;
  runtime.awaitsLayout = false;
  const win = overlayWindows.get(normalizedId);
  // Before ready-to-show, that event shows it.
  if (runtime.readyToShow && win && !win.isDestroyed()) showInteractiveOverlayWindow(win);
}

function getOrCreateOverlayWindow(id) {
  const win = overlayWindows.get(id);
  const runtime = getOverlayRuntimeState(id);
  if (!runtime) return null;
  if (win && !win.isDestroyed()) {
    applyOverlayShellMode(win, runtime.shellMode);
    return win;
  }
  return createMappedOverlayWindow(id, {
    interactive: false,
    placementKind: 'suggestion',
    onReadyToShow: (overlay, state) => applyOverlayShellMode(overlay, state.shellMode),
  });
}

function getOrCreateHistoryOverlayWindow(id) {
  const runtime = getOverlayRuntimeState(id);
  if (!runtime) return null;
  runtime.shellMode = INTERACTIVE_SHELL_MODE;
  runtime.openedFromMainWindow = true;
  const win = overlayWindows.get(id);
  if (win && !win.isDestroyed()) {
    // A panel Pantaray raised for the suggestion becomes the one the main window opened.
    const payload = overlaySnapshotPayloads.get(id);
    if (runtime.ready && payload) {
      try {
        win.webContents.send('overlay:snapshot', overlaySnapshotFor(runtime, payload));
      } catch {}
    }
    placeHiddenOverlayWindow(win, 'history');
    showInteractiveOverlayWindow(win);
    return win;
  }
  return createHistoryOverlayWindow(id);
}

function openStandaloneConversationOverlay(id, actionId = null) {
  readOwnerScope();
  const normalizedId = normalizeId(id);
  if (!normalizedId) throw new Error('Standalone Overlay ID is required.');
  const runtime = getOverlayRuntimeState(normalizedId);
  if (!runtime) throw new Error('Standalone Overlay state is unavailable.');
  const existing = overlayWindows.get(normalizedId);
  if (existing && !existing.isDestroyed()) {
    if (!runtime.ready || awaitsFirstShow(runtime)) return 'loading';
    placeHiddenOverlayWindow(existing, standalonePlacementKind(actionId));
    showInteractiveOverlayWindow(existing, { explicitFocus: true });
    existing.webContents.send('overlay:focusComposer');
    return 'focused';
  }
  createStandaloneConversationOverlayWindow(normalizedId, normalizeId(actionId));
  return 'created';
}

function hasOverlayWindow(id) {
  const normalizedId = normalizeId(id);
  const win = normalizedId ? overlayWindows.get(normalizedId) : null;
  return Boolean(win && !win.isDestroyed());
}

function destroyOverlayWindow(id) {
  const normalizedId = normalizeId(id);
  const win = normalizedId ? overlayWindows.get(normalizedId) : null;
  if (win && !win.isDestroyed()) win.destroy();
}

function showNotification(id) {
  readOwnerScope();
  const win = getOrCreateOverlayWindow(id);
  if (win && !win.isVisible()) {
    applyOverlayShellMode(win, PASSIVE_SHELL_MODE);
  }
}

// Closing the key panel while another app is frontmost lets AppKit hand key status to another
// visible panel without the WindowServer keyboard focus a click would have taken. That panel then
// looks focused, but keys go to the frontmost app, and clicking it changes nothing because AppKit
// already counts it as key. So the other panels cannot become key while one closes; making a window
// focusable again neither makes it key nor brings it forward.
function closeWithoutHandingOffKey(win, close) {
  const others =
    process.platform === 'darwin'
      ? [...overlayWindows.values()].filter(
          (other) => other !== win && !other.isDestroyed() && other.isVisible()
        )
      : [];
  for (const other of others) other.setFocusable(false);
  close();
  for (const other of others) other.setFocusable(true);
}

function hideNotification(id) {
  const win = overlayWindows.get(id);
  if (win && !win.isDestroyed()) {
    // A conversation window is opened per conversation, so hiding it would leave
    // a renderer alive for the rest of the session; destroying it also releases
    // the Action association through onClosed.
    if (conversationOverlayIds.has(id)) {
      closeWithoutHandingOffKey(win, () => {
        try {
          win.destroy();
        } catch {}
      });
      return;
    }
    closeWithoutHandingOffKey(win, () => {
      try {
        win.hide();
      } catch {}
    });
  }
}

// The consent chip for a call: shown without focus while the call awaits the user's answer,
// gone once it is answered, expires or the call closes. It reads the call itself.
const MEETING_CONSENT_ID = 'meeting-consent';
let meetingConsentCallId = null;

function setMeetingConsent(call) {
  const callId = call.kind === 'awaiting_consent' ? call.call_id : null;
  if (callId === meetingConsentCallId && hasOverlayWindow(MEETING_CONSENT_ID)) return;
  destroyOverlayWindow(MEETING_CONSENT_ID);
  meetingConsentCallId = callId;
  if (!callId) return;
  readOwnerScope();
  createMappedOverlayWindow(MEETING_CONSENT_ID, {
    entryMode: 'meeting_consent',
    interactive: false,
    placementKind: 'suggestion',
    onReadyToShow: (win) => applyOverlayShellMode(win, PASSIVE_SHELL_MODE),
  });
}

// Whether this sender is the open consent chip, and the call it asks about is this one.
function isMeetingConsentChip(sender, callId) {
  const win = overlayWindows.get(MEETING_CONSENT_ID);
  return (
    Boolean(win) &&
    !win.isDestroyed() &&
    win.webContents === sender &&
    callId === meetingConsentCallId
  );
}

function sendToAllOverlays(channel, payload) {
  for (const [, win] of overlayWindows) {
    if (win && !win.isDestroyed()) {
      try {
        win.webContents.send(channel, payload);
      } catch {}
    }
  }
}

function sendResetToAllOverlays(channel, payload) {
  for (const [id, runtime] of overlayState) {
    runtime.queue = runtime.queue.filter((message) => message.channel !== channel);
    enqueueOverlayMessage(id, channel, payload);
  }
}

function sendToOverlay(id, channel, payload) {
  const normalizedId = normalizeId(id);
  if (!normalizedId) return;
  enqueueOverlayMessage(normalizedId, channel, payload);
}

function setOverlaySnapshot(id, payload) {
  const normalizedId = normalizeId(id);
  if (!normalizedId || !payload || typeof payload !== 'object') return;
  overlaySnapshotPayloads.set(normalizedId, payload);
  adoptActionAssociation(payload.snapshot?.actionId, normalizedId);
  const runtime = getOverlayRuntimeState(normalizedId);
  if (!runtime) return;
  const win = overlayWindows.get(normalizedId);
  if (runtime.ready && win && !win.isDestroyed()) {
    try {
      win.webContents.send('overlay:snapshot', overlaySnapshotFor(runtime, payload));
    } catch {}
  }
}

const createNotificationIpcHandlers = createNotificationIpcHandlerFactory({
  BrowserWindow,
  screen,
  windows: {
    findOverlayIdByWindow,
    readOwnerScope,
    isOwnerScopeCurrent,
    getLastOverlayId: () => lastOverlayId,
    getOverlay: (id) => overlayWindows.get(id) || null,
    hide: hideNotification,
    normalizeId,
    reveal: revealOverlayWindow,
    setSnapshot: setOverlaySnapshot,
    showHistory: getOrCreateHistoryOverlayWindow,
  },
  interactions: {
    activationTracker: overlayActivationTracker,
    dragController: overlayDragController,
  },
});

module.exports = {
  setLocalOwnerIdGetter,
  clearForOwnerChange,
  showNotification,
  setMeetingConsent,
  isMeetingConsentChip,
  createNotificationIpcHandlers,
  sendToAllOverlays,
  sendResetToAllOverlays,
  hideOverlay: hideNotification,
  sendToOverlay,
  setOverlaySnapshot,
  registerProcessAssociation,
  registerActionAssociation,
  adoptActionAssociation,
  cleanupMappingsForProcess,
  cleanupMappingsForAction,
  clearActionAssociations,
  resolveOverlayId,
  resolveOverlayIdForSender,
  openStandaloneConversationOverlay,
  revealOverlayWindow,
  hasOverlayWindow,
  destroyOverlayWindow,
  dispatchEventToOverlay,
  setActionLiveSnapshotGetter,
  setOverlayPlacementGetter,
  setUiLanguageGetter,
  configureIpcWindowSecurity: auxiliaryWindowIpcSecurity.configure,
  isVisibleOverlayAtPoint: (point) => overlayActivationTracker.isVisibleOverlayAtPoint(point),
  hasRecentOverlayInteraction: (referenceMs) =>
    overlayActivationTracker.hasRecentInteraction(referenceMs),
};
