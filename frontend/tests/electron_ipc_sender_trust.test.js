const assert = require('assert');
const { test } = require('node:test');

const {
  createIpcSenderSecurity,
  IpcSenderRejectedError,
} = require('../electron/dist/ipc/senderTrust.js');
const { createIpcRegistrar } = require('../electron/dist/ipc/registrar.js');
const { runAuditedMutation } = require('../electron/dist/ipc/handlers/auditedMutation.js');

function createSender(url, id) {
  const mainFrame = { url };
  return { sender: { id, mainFrame }, senderFrame: mainFrame };
}

function createSecurityHarness({ isDev = true } = {}) {
  const events = [];
  const mainEvent = createSender(
    isDev ? 'http://127.0.0.1:3001/#/settings' : 'file:///app/dist/index.html#/settings',
    1
  );
  const security = createIpcSenderSecurity({
    getMainWindow: () => ({ isDestroyed: () => false, webContents: mainEvent.sender }),
    isDevRuntime: () => isDev,
    frontendDevOrigin: 'http://127.0.0.1:3001',
    frontendDistIndex: '/app/dist/index.html',
    recordSecurityEvent: (name, metadata, level) => events.push({ name, metadata, level }),
  });
  return { events, mainEvent, security };
}

test('IPC sender guard allows main-only privacy operations from the main top frame', () => {
  const { mainEvent, security } = createSecurityHarness();
  assert.equal(security.authorize('privacy:updateCaptureSettings', mainEvent), 'main');
});

test('IPC sender guard allows overlay capabilities but rejects privacy operations', () => {
  const { security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html?item=1', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  assert.equal(security.authorize('actionFile:open', overlayEvent), 'overlay');
  assert.equal(security.authorize('clipboard:writeText', overlayEvent), 'overlay');
  assert.throws(
    () => security.authorize('privacy:updateCaptureSettings', overlayEvent),
    (error) =>
      error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
  );
});

test('Only the main window reads or changes first-run setup', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  for (const channel of ['onboarding:getState', 'onboarding:setState']) {
    assert.equal(security.authorize(channel, mainEvent), 'main');
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
});

test('Overlay reads workspace projects but cannot change them', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  assert.equal(security.authorize('workspaceSettings:get', overlayEvent), 'overlay');
  assert.equal(security.authorize('workspaceSettings:get', mainEvent), 'main');
  for (const channel of [
    'workspaceSettings:createProject',
    'workspaceSettings:deleteProject',
    'workspaceSettings:createFolder',
    'workspaceSettings:updateReadAccessScope',
  ]) {
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
});

// The main window acts on an Action in its task pane; Overlay panels keep the same access.
test('Both windows act on an Action; History opens and suggestion reads belong to main', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  for (const channel of [
    'action:submitMessage',
    'action:resume',
    'action:withdrawMessage',
    'action:stop',
    'action:sendNow',
    'action:openUserBrowser',
    'overlay:submitApprovalDecision',
    'clipboard:writeText',
    'history:markCompletionViewed',
    'history:readItem',
    'action:readConversationPage',
    // The main window's chat attaches and shows attached images too.
    'action:attachImage',
    'action:attachFile',
    'action:discardAttachment',
    'actionImage:reveal',
    'actionFile:openInApp',
    // The rating sits under a suggestion's text in either window.
    'suggestion:readRating',
    'suggestion:rate',
  ]) {
    assert.equal(security.authorize(channel, mainEvent), 'main', channel);
    assert.equal(security.authorize(channel, overlayEvent), 'overlay', channel);
  }
  for (const channel of [
    'action:openConversation',
    'suggestion:read',
    // Reads and opens workspace files: the main window's preview only.
    'actionFile:read',
    'actionFile:openWithApp',
    'actionFile:reveal',
    'actionFile:quickLook',
    'history:openNewConversation',
    'history:deleteItem',
  ]) {
    assert.equal(security.authorize(channel, mainEvent), 'main', channel);
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
  assert.equal(security.authorize('auth:getState', overlayEvent), 'overlay');
  // Another WebContents on the main document is not the main window.
  const foreignMainDocument = createSender('http://127.0.0.1:3001/#/history', 3);
  for (const channel of ['action:submitMessage', 'action:openConversation', 'suggestion:read']) {
    assert.throws(
      () => security.authorize(channel, foreignMainDocument),
      (error) => error instanceof IpcSenderRejectedError && error.code === 'window_role_mismatch'
    );
  }
});

// A send-channel rejection is dropped silently, so a missing grant would leave the
// approval panel's settings link doing nothing.
test('Only the Overlay asks main to open the workspace settings page', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  assert.equal(security.authorize('overlay:openWorkspaceSettings', overlayEvent), 'overlay');
  assert.throws(
    () => security.authorize('overlay:openWorkspaceSettings', mainEvent),
    (error) =>
      error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
  );
});

// Design 8: the chat belongs to the main window; the Overlay keeps its own Action path. The
// Option+Space panel adds a TODO, but the list stays the main window's; an Action's panel reads and
// answers only its TODO's deletion request.
test('Only the main window uses the chat and the TODO list; a panel adds or deletes a TODO', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  for (const channel of [
    'chat:sendMessage',
    'chat:listItems',
    'chat:retryTurn',
    'chat:getTurnState',
    // The TODO list is the main window's too.
    'todos:list',
    'todos:setCheck',
    'todos:setDue',
    'todos:setStart',
    'todos:setPlace',
    'todos:reply',
    'todos:restore',
    'todos:listDeleted',
    'todos:progress',
    'todos:setGoal',
    'todos:clearGoal',
    'todos:addProgressRecord',
    'todos:deleteProgressRecord',
    'todoImports:start',
    'todoImports:listOpen',
    'todoImports:read',
    'todoImports:write',
    'todoImports:register',
    'todoImports:cancel',
  ]) {
    assert.equal(security.authorize(channel, mainEvent), 'main');
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
  assert.equal(security.authorize('todos:create', mainEvent), 'main');
  assert.equal(security.authorize('todos:create', overlayEvent), 'overlay');
  // A suggestion's panel deletes the TODO the suggestion became.
  assert.equal(security.authorize('todos:delete', mainEvent), 'main');
  assert.equal(security.authorize('todos:delete', overlayEvent), 'overlay');
  assert.equal(security.authorize('todos:answerDeletion', mainEvent), 'main');
  assert.equal(security.authorize('todos:answerDeletion', overlayEvent), 'overlay');
  assert.equal(security.authorize('todos:readDeletionRequest', overlayEvent), 'overlay');
  assert.throws(
    () => security.authorize('todos:readDeletionRequest', mainEvent),
    (error) =>
      error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
  );
});

test('Only the main window asks macOS for recording permissions or opens their panes', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  for (const channel of ['recording:askForPermission', 'recording:openPermissionSettings']) {
    assert.equal(security.authorize(channel, mainEvent), 'main');
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
});

test('Only the main window reads and acts on the update ready notice', () => {
  const { mainEvent, security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  for (const channel of ['update:getReadyNotice', 'update:restartToUpdate']) {
    assert.equal(security.authorize(channel, mainEvent), 'main');
    assert.throws(
      () => security.authorize(channel, overlayEvent),
      (error) =>
        error instanceof IpcSenderRejectedError && error.code === 'channel_not_allowed_for_window'
    );
  }
});

test('IPC sender guard rejects an unregistered WebContents with a trusted overlay URL', () => {
  const { security } = createSecurityHarness();
  const unregistered = createSender('http://127.0.0.1:3001/notification.html', 2);

  assert.throws(
    () => security.authorize('overlay:submitApprovalDecision', unregistered),
    (error) => error instanceof IpcSenderRejectedError && error.code === 'window_role_mismatch'
  );
});

test('IPC sender guard rejects remote documents without logging their URL or query', () => {
  const { events, security } = createSecurityHarness();
  const remoteEvent = createSender('https://attacker.example.test/?token=secret', 3);

  assert.throws(() => security.authorize('auth:getState', remoteEvent), IpcSenderRejectedError);
  assert.equal(events.length, 1);
  assert.ok(!JSON.stringify(events[0]).includes('attacker.example.test'));
  assert.ok(!JSON.stringify(events[0]).includes('secret'));
});

test('IPC sender guard rejects subframes even under the trusted origin', () => {
  const { mainEvent, security } = createSecurityHarness();
  const subframeEvent = {
    sender: mainEvent.sender,
    senderFrame: { url: 'http://127.0.0.1:3001/embedded.html' },
  };

  assert.throws(
    () => security.authorize('auth:getState', subframeEvent),
    (error) => error instanceof IpcSenderRejectedError && error.code === 'top_frame_required'
  );
});

test('IPC sender guard distinguishes packaged main and overlay documents', () => {
  const { mainEvent, security } = createSecurityHarness({ isDev: false });
  const overlayEvent = createSender('file:///app/dist/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);

  assert.equal(security.authorize('auth:getState', mainEvent), 'main');
  assert.equal(security.authorize('overlay:submitApprovalDecision', overlayEvent), 'overlay');
});

test('IPC sender guard revokes auxiliary capabilities when the window is unregistered', () => {
  const { security } = createSecurityHarness();
  const overlayEvent = createSender('http://127.0.0.1:3001/notification.html', 2);
  security.registerWindow('overlay', overlayEvent.sender);
  security.unregisterWindow(overlayEvent.sender);

  assert.throws(
    () => security.authorize('notification-hide', overlayEvent),
    (error) => error instanceof IpcSenderRejectedError && error.code === 'window_role_mismatch'
  );
});

test('privacy/capture audit records only operation and outcome', () => {
  const { events, security } = createSecurityHarness();
  security.auditMutation('screenshot.start', 'succeeded');
  assert.deepEqual(events, [
    {
      name: 'IPC_MUTATION',
      metadata: { operation: 'screenshot.start', outcome: 'succeeded' },
      level: 'info',
    },
  ]);
});

test('IPC send listener drops a rejected sender without throwing into the main process', () => {
  const { security } = createSecurityHarness();
  let registeredListener = null;
  let listenerCalls = 0;
  const registrar = createIpcRegistrar(
    {
      handle: () => {},
      on: (_channel, listener) => {
        registeredListener = listener;
      },
      removeHandler: () => {},
      removeListener: () => {},
    },
    security
  );
  registrar.on('ws:send', () => {
    listenerCalls += 1;
  });

  assert.doesNotThrow(() =>
    registeredListener(createSender('https://attacker.example.test/?token=secret', 3))
  );
  assert.equal(listenerCalls, 0);
});

test('privacy/capture mutation wrapper audits success and failure without swallowing errors', async () => {
  const outcomes = [];
  const context = {
    security: {
      auditMutation: (operation, outcome) => outcomes.push({ operation, outcome }),
    },
  };

  assert.equal(await runAuditedMutation(context, 'screenshot.start', () => true), true);
  assert.equal(await runAuditedMutation(context, 'screenshot.start', () => false), false);
  await assert.rejects(
    () =>
      runAuditedMutation(context, 'privacy.updateCaptureSettings', () => {
        throw new Error('persistence failed');
      }),
    /persistence failed/
  );
  assert.deepEqual(outcomes, [
    { operation: 'screenshot.start', outcome: 'succeeded' },
    { operation: 'screenshot.start', outcome: 'failed' },
    { operation: 'privacy.updateCaptureSettings', outcome: 'failed' },
  ]);
});
